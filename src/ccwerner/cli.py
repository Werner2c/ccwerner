from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

import typer
from platformdirs import user_data_dir
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from ccwerner import __version__
from ccwerner.core.approvals import ApprovalDecision, ApprovalRequest
from ccwerner.core.questions import QuestionRequest
from ccwerner.core.runtime import AgentRuntime
from ccwerner.core.settings import SettingsError, SettingsManager
from ccwerner.core.storage import Store
from ccwerner.extensions.archive import build_extension_archive
from ccwerner.extensions.errors import ExtensionError
from ccwerner.extensions.manager import ExtensionManager
from ccwerner.extensions.manifest import ExtensionType

console = Console()
err_console = Console(stderr=True)
app = typer.Typer(
    name="ccwerner",
    help="CCWerner: a lightweight LangChain desktop agent with verified skills and plugins.",
    no_args_is_help=True,
)
skill_app = typer.Typer(help="Inspect, upload and manage skills.")
plugin_app = typer.Typer(help="Inspect, build, install and manage plugins.")
app.add_typer(skill_app, name="skill")
app.add_typer(plugin_app, name="plugin")


def _data_dir(value: str | None) -> Path:
    return Path(value).expanduser().resolve() if value else Path(user_data_dir("CCWerner", "CCWerner"))


def _workspace(value: str | None) -> Path:
    return Path(value).expanduser().resolve() if value else Path.cwd().resolve()


class ConsoleApprover:
    def __init__(self, console_: Console):
        self.console = console_

    async def request(self, request: ApprovalRequest) -> ApprovalDecision:
        return await asyncio.to_thread(self._ask, request)

    def _ask(self, request: ApprovalRequest) -> ApprovalDecision:
        self.console.print()
        title = "Permission request"
        if request.kind == "plugin":
            lines = [
                f"Plugin: {request.extension_id}@{request.extension_version}",
                f"Permission: [bold]{request.permission}[/bold]  scope: {request.scope}  risk: {request.risk}",
                f"Reason: {request.reason}",
                f"Action: {request.summary}",
            ]
        else:
            lines = [
                f"Tool: {request.permission}  risk: {request.risk}",
                f"Reason: {request.reason}",
                f"Action: {request.summary}",
            ]
        self.console.print(Panel("\n".join(lines), title=title, border_style="yellow"))
        choices: list[tuple[str, ApprovalDecision]] = []
        if request.kind == "plugin":
            choices.append(("a", ApprovalDecision.allow_once))
            if request.risk != "high":
                choices.append(("s", ApprovalDecision.allow_session))
            choices.append(("w", ApprovalDecision.allow_workspace))
            choices.append(("d", ApprovalDecision.deny))
            self.console.print(
                "  [a] allow once   "
                + ("[s] allow this session   " if request.risk != "high" else "")
                + "[w] always allow for this workspace   [d] deny"
            )
        else:
            choices.append(("a", ApprovalDecision.allow_once))
            choices.append(("d", ApprovalDecision.deny))
            self.console.print("  [a] allow once   [d] deny")
        try:
            answer = self.console.input("Decision [a/s/w/d]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return ApprovalDecision.deny
        mapping = dict(choices)
        return mapping.get(answer, ApprovalDecision.deny)


class ConsoleAsker:
    def __init__(self, console_: Console):
        self.console = console_

    async def ask(self, request: QuestionRequest) -> str:
        return await asyncio.to_thread(self._ask, request)

    def _ask(self, request: QuestionRequest) -> str:
        self.console.print(Panel(request.question, title="The agent has a question", border_style="cyan"))
        if request.options:
            for index, option in enumerate(request.options, 1):
                self.console.print(f"  {index}. {option}")
        try:
            return self.console.input("Your answer: ").strip()
        except (EOFError, KeyboardInterrupt):
            return ""


def _make_runtime(
    data_dir: Path, workspace: Path, console_: Console = console
) -> tuple[Store, SettingsManager, ExtensionManager, AgentRuntime]:
    store = Store(data_dir)
    settings = SettingsManager(store)
    manager = ExtensionManager(store, data_dir, workspace)
    runtime = AgentRuntime(
        store=store,
        settings=settings,
        manager=manager,
        workspace=workspace,
        approver=ConsoleApprover(console_),
        asker=ConsoleAsker(console_),
    )
    return store, settings, manager, runtime


@app.command()
def version() -> None:
    """Print the CCWerner version."""
    console.print(f"CCWerner {__version__}")


@app.command()
def doctor(
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    data_dir: str | None = typer.Option(None, "--data-dir", help="Data directory"),
) -> None:
    """Show environment and configuration status."""
    store = Store(_data_dir(data_dir))
    settings = SettingsManager(store)
    manager = ExtensionManager(store, _data_dir(data_dir), _workspace(workspace))
    view = settings.public_view()
    table = Table(title="CCWerner doctor", show_header=False, box=None)
    table.add_row("Version", __version__)
    table.add_row("Python", sys.version.split()[0])
    table.add_row("Workspace", str(_workspace(workspace)))
    table.add_row("Data directory", str(_data_dir(data_dir)))
    table.add_row("Provider", f"{view['provider_id']} ({len(view['providers'])} available)")
    table.add_row("Default workspace", view.get("default_workspace") or "—")
    table.add_row("Model", view["model"])
    table.add_row("Base URL", view["base_url"])
    table.add_row("API key", f"present ({view['api_key_source']})" if view["api_key_present"] else "missing")
    plugin_records = [
        record
        for record in manager.list_extensions()
        if record.type is ExtensionType.plugin
    ]
    table.add_row("Installed skills", str(len(manager.list_skills())))
    table.add_row("Installed plugins", str(len(plugin_records)))
    table.add_row(
        "Enabled plugins", str(len([record for record in plugin_records if record.enabled]))
    )
    console.print(table)


@app.command()
def chat(
    text: str | None = typer.Argument(None, help="Run one prompt and exit; omit for interactive chat"),
    session: str | None = typer.Option(None, "--session", help="Resume an existing session id"),
    workspace: str | None = typer.Option(None, "--workspace", "-w", help="Workspace directory"),
    data_dir: str | None = typer.Option(None, "--data-dir", help="Data directory"),
) -> None:
    """Chat with CCWerner in the terminal."""
    data, ws = _data_dir(data_dir), _workspace(workspace)
    store, settings, manager, runtime = _make_runtime(data, ws)
    try:
        if session:
            meta = store.get_session_meta(session)
            if meta is None:
                raise typer.BadParameter(f"Unknown session: {session}")
        else:
            meta = store.create_session(workspace=str(ws))
        session_id = meta["id"]
        if not settings.public_view()["api_key_present"]:
            err_console.print(
                "[yellow]No API key configured.[/yellow] In the desktop app set an OpenAI-compatible "
                "endpoint and key, or set CCWERNER_API_KEY, CCWERNER_BASE_URL and CCWERNER_MODEL."
            )
            raise typer.Exit(code=2)

        async def one_run(prompt: str) -> None:
            run_id = uuid.uuid4().hex
            state = {"line_open": False}

            async def emit(event_type: str, payload: dict[str, Any]) -> None:
                if event_type == "message.delta":
                    console.print(payload.get("delta", ""), end="", markup=False, highlight=False)
                    state["line_open"] = True
                elif event_type == "tool.started":
                    if state["line_open"]:
                        console.print()
                        state["line_open"] = False
                    console.print(f"[dim]-> {payload.get('name')}[/dim]")
                elif event_type == "tool.finished":
                    mark = "[fail]" if payload.get("is_error") else "[ok]"
                    console.print(f"[dim]{mark} {payload.get('name')}[/dim]")
                elif event_type == "skill.loaded":
                    console.print(f"[dim]loaded skill: {payload.get('name')}[/dim]")
                elif event_type == "run.failed":
                    if state["line_open"]:
                        console.print()
                        state["line_open"] = False
                    err_console.print(f"[red]Run failed:[/red] {payload.get('error')}")
            result = await runtime.run(
                session_id=session_id, run_id=run_id, user_text=prompt, emit=emit
            )
            if state["line_open"]:
                console.print()
            if result["status"] == "completed":
                console.print(f"[dim]run {result['run_id'][:8]} | {result['tool_calls']} tool call(s)[/dim]")

        if text is not None:
            asyncio.run(one_run(text))
            return
        console.print(f"[dim]CCWerner {__version__} | session {session_id[:8]} | /exit to quit[/dim]")
        while True:
            try:
                prompt = console.input("[bold]You[/bold] > ").strip()
            except (EOFError, KeyboardInterrupt):
                console.print()
                break
            if not prompt:
                continue
            if prompt in ("/exit", "/quit"):
                break
            asyncio.run(one_run(prompt))
    except SettingsError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc


# ---- skills & plugins -----------------------------------------------------


def _print_inspection(inspection: dict[str, Any]) -> None:
    manifest = inspection["manifest"]
    console.print(
        Panel(
            f"[bold]{manifest['name']}[/bold]  {manifest['id']}@{manifest['version']}  ({manifest['type']})\n"
            f"{manifest.get('description', '')}",
            title="Plugin",
        )
    )
    table = Table(title="Permissions", show_lines=False)
    table.add_column("Permission")
    table.add_column("Scope")
    table.add_column("Risk")
    table.add_column("Reason")
    for perm in inspection["permissions"]:
        table.add_row(perm["id"], perm["scope"], perm["risk"], perm["reason"])
    if inspection["permissions"]:
        console.print(table)
    else:
        console.print("[dim]No permissions requested.[/dim]")
    if inspection["tools"]:
        console.print("Tools: " + ", ".join(t["name"] for t in inspection["tools"]))
    if inspection["needs_trust"]:
        console.print(
            "[yellow]This plugin contains Python tool code. Installing it requires trusting local code.[/yellow]"
        )
    console.print(
        f"Tests: {'yes' if inspection['has_tests'] else 'no'} | "
        f"checksums: {'verified' if inspection['checksums_verified'] else 'not provided'} | "
        f"dependencies: {'ok' if inspection['dependencies_ok'] else 'issues'}"
    )
    for issue in inspection["dependency_issues"]:
        console.print(f"  [red]{issue}[/red]")


def _print_tests(report: dict[str, Any]) -> None:
    for item in report.get("results", []):
        mark = "[ok]" if item["status"] == "passed" else "[fail]"
        console.print(f"  {mark} {item['name']}" + (f" - {item.get('error')}" if item.get("error") else ""))


def _print_record(record) -> None:
    enabled = "enabled" if record.enabled else "disabled"
    console.print(
        f"[bold]{record.extension_id}@{record.version}[/bold] | {record.status} | {enabled} | "
        f"tests {record.tests.get('passed', 0)} passed, {record.tests.get('failed', 0)} failed"
    )
    _print_tests(record.tests)
    if record.test_status == "unverified" and not record.enabled:
        console.print(
            "[yellow]No tests were provided, so the extension stays disabled unless you explicitly "
            "allow unverified extensions.[/yellow]"
        )


def _extension_action(action, message: str) -> None:
    try:
        result = action()
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"{message}: {result.extension_id}@{result.version} | {result.status} | "
        f"{'enabled' if result.enabled else 'disabled'}"
    )


def _require_kind(
    manager: ExtensionManager,
    extension_id: str,
    version: str | None,
    kind: ExtensionType,
) -> None:
    record = manager.get_extension(extension_id, version)
    if record.type is not kind:
        label = "skill" if kind is ExtensionType.skill else "plugin"
        raise ExtensionError(f"{extension_id} is not a {label}")


def _require_plugin_archive(inspection: dict[str, Any]) -> None:
    if inspection["manifest"]["type"] != "plugin":
        raise ExtensionError(
            "This is not a plugin archive. Use 'ccwerner skill install <raw-skill.zip>' for skills."
        )


# ---- skills ---------------------------------------------------------------


@skill_app.command("list")
def skill_list(data_dir: str | None = typer.Option(None, "--data-dir")) -> None:
    """List local skills and skills provided by plugins."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    table = Table(title="Installed skills")
    table.add_column("ID")
    table.add_column("Name")
    table.add_column("Source")
    table.add_column("Version")
    table.add_column("Enabled")
    for skill in manager.list_skills():
        extension = skill["extension"]
        source = "local" if skill["source"] == "local" else f"plugin:{skill.get('plugin_name')}"
        table.add_row(
            skill["id"],
            skill["name"],
            source,
            extension["version"],
            "yes" if extension["enabled"] else "no",
        )
    console.print(table)


@skill_app.command("install")
def skill_install(
    zip_path: Path = typer.Argument(..., exists=True, dir_okay=False),
    data_dir: str | None = typer.Option(None, "--data-dir"),
    workspace: str | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Validate and install one or more AstrBot-style skills from a zip."""
    data, ws = _data_dir(data_dir), _workspace(workspace)
    manager = ExtensionManager(Store(data), data, ws)
    try:
        preview = manager.inspect_skill(zip_path)
        console.print(f"[bold]{len(preview['skills'])} skill(s) found[/bold]")
        for item in preview["skills"]:
            console.print(f"  {item['name']}  [dim]({item['id']})[/dim]")
        records = asyncio.run(manager.install_skill(zip_path))
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Skill install failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    for record in records:
        _print_record(record)


@skill_app.command("enable")
def skill_enable(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    allow_unverified: bool = typer.Option(False, "--allow-unverified"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Enable an installed local skill version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.skill),
            manager.enable(extension_id, version, allow_unverified=allow_unverified),
        )[1],
        "Enabled",
    )


@skill_app.command("disable")
def skill_disable(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Disable an enabled local skill version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.skill),
            manager.disable(extension_id, version),
        )[1],
        "Disabled",
    )


@skill_app.command("uninstall")
def skill_uninstall(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    yes: bool = typer.Option(False, "--yes", "-y"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Uninstall a local skill version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    if not yes and not typer.confirm(f"Uninstall {extension_id}?", default=False):
        raise typer.Exit(code=1)
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.skill),
            manager.uninstall(extension_id, version),
        )[1],
        "Uninstalled",
    )


# ---- plugins --------------------------------------------------------------


@plugin_app.command("build")
def plugin_build(
    source: Path = typer.Argument(..., help="Plugin source directory containing manifest.yaml"),
    output: Path = typer.Option(..., "--output", "-o", help="Output plugin archive .zip path"),
) -> None:
    """Build a validated plugin archive from a source directory."""
    try:
        result = build_extension_archive(source, output)
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Build failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"Built {result}")


@plugin_app.command("inspect")
def plugin_inspect(
    zip_path: Path = typer.Argument(..., exists=True, dir_okay=False),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Inspect a plugin archive without executing any of its code."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    try:
        inspection = manager.inspect(zip_path)
        _require_plugin_archive(inspection)
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Invalid plugin:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    _print_inspection(inspection)


@plugin_app.command("install")
def plugin_install(
    zip_path: Path = typer.Argument(..., exists=True, dir_okay=False),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm permissions without prompting"),
    allow_unverified: bool = typer.Option(False, "--allow-unverified", help="Allow enabling a plugin with no tests"),
    no_enable: bool = typer.Option(False, "--no-enable", help="Install without enabling"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
    workspace: str | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Inspect, confirm permissions, test and install a plugin."""
    data, ws = _data_dir(data_dir), _workspace(workspace)
    store = Store(data)
    manager = ExtensionManager(store, data, ws)
    try:
        inspection = manager.inspect(zip_path)
        _require_plugin_archive(inspection)
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Invalid plugin:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    _print_inspection(inspection)
    if not yes:
        if inspection["needs_trust"]:
            console.print("[yellow]The plugin will run Python code on your machine.[/yellow]")
        if not typer.confirm("Install and allow the declared permissions?", default=False):
            console.print("Cancelled.")
            raise typer.Exit(code=1)
    grants = [
        {"id": p["id"], "scope": p["scope"]} for p in inspection["permissions"]
    ]
    try:
        record = asyncio.run(
            manager.install(
                zip_path,
                granted_permissions=grants,
                auto_enable=not no_enable,
                allow_unverified=allow_unverified,
            )
        )
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]Install failed:[/red] {exc}")
        raise typer.Exit(code=1) from exc
    _print_record(record)
    if record.test_status == "failed":
        _print_tests(record.tests)
        raise typer.Exit(code=1)


@plugin_app.command("list")
def plugin_list(data_dir: str | None = typer.Option(None, "--data-dir")) -> None:
    """List installed plugins."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    table = Table(title="Installed plugins")
    table.add_column("ID")
    table.add_column("Version")
    table.add_column("Status")
    table.add_column("Enabled")
    table.add_column("Permissions")
    for record in manager.list_extensions():
        if record.type is not ExtensionType.plugin:
            continue
        table.add_row(
            record.extension_id,
            record.version,
            record.status,
            "yes" if record.enabled else "no",
            ", ".join(p.id for p in record.manifest.permissions) or "-",
        )
    console.print(table)


@plugin_app.command("enable")
def plugin_enable(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    allow_unverified: bool = typer.Option(False, "--allow-unverified"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Enable an installed plugin version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.plugin),
            manager.enable(extension_id, version, allow_unverified=allow_unverified),
        )[1],
        "Enabled",
    )


@plugin_app.command("disable")
def plugin_disable(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Disable an enabled plugin version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.plugin),
            manager.disable(extension_id, version),
        )[1],
        "Disabled",
    )


@plugin_app.command("rollback")
def plugin_rollback(
    extension_id: str, data_dir: str | None = typer.Option(None, "--data-dir")
) -> None:
    """Re-enable the most recently enabled previous plugin version."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, None, ExtensionType.plugin),
            manager.rollback(extension_id),
        )[1],
        "Rolled back",
    )


@plugin_app.command("uninstall")
def plugin_uninstall(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    yes: bool = typer.Option(False, "--yes", "-y"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Uninstall a plugin version and revoke its workspace grants."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    if not yes and not typer.confirm(f"Uninstall {extension_id}?", default=False):
        raise typer.Exit(code=1)
    _extension_action(
        lambda: (
            _require_kind(manager, extension_id, version, ExtensionType.plugin),
            manager.uninstall(extension_id, version),
        )[1],
        "Uninstalled",
    )


@plugin_app.command("test")
def plugin_test(
    extension_id: str,
    version: str | None = typer.Option(None, "--version"),
    data_dir: str | None = typer.Option(None, "--data-dir"),
    workspace: str | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Re-run tests for an installed plugin."""
    data, ws = _data_dir(data_dir), _workspace(workspace)
    manager = ExtensionManager(Store(data), data, ws)
    try:
        _require_kind(manager, extension_id, version, ExtensionType.plugin)
        record = asyncio.run(manager.rerun_tests(extension_id, version))
    except Exception as exc:  # noqa: BLE001
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    _print_record(record)
    if record.test_status == "failed":
        raise typer.Exit(code=1)


@plugin_app.command("grants")
def plugin_grants(data_dir: str | None = typer.Option(None, "--data-dir")) -> None:
    """List persistent workspace permission grants."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    table = Table(title="Workspace grants")
    table.add_column("Extension")
    table.add_column("Version")
    table.add_column("Permission")
    table.add_column("Scope")
    table.add_column("Created")
    for grant in manager.list_grants():
        table.add_row(
            grant["extension_id"], grant["version"], grant["permission"], grant["scope"], grant["created_at"]
        )
    console.print(table)


@plugin_app.command("revoke-grant")
def plugin_revoke_grant(
    extension_id: str,
    version: str,
    permission: str,
    scope: str,
    data_dir: str | None = typer.Option(None, "--data-dir"),
) -> None:
    """Revoke one persistent workspace grant."""
    data = _data_dir(data_dir)
    manager = ExtensionManager(Store(data), data, Path.cwd())
    removed = manager.revoke_grant(extension_id, version, permission, scope)
    console.print("Revoked." if removed else "Grant not found.")


@app.command("serve-stdio")
def serve_stdio(
    data_dir: str | None = typer.Option(None, "--data-dir"),
    workspace: str | None = typer.Option(None, "--workspace", "-w"),
) -> None:
    """Run the JSON-RPC sidecar over stdin/stdout (used by the desktop app)."""
    from ccwerner.sidecar.__main__ import main as sidecar_main

    argv: list[str] = []
    if data_dir:
        argv += ["--data-dir", str(_data_dir(data_dir))]
    if workspace:
        argv += ["--workspace", str(_workspace(workspace))]
    raise typer.Exit(code=sidecar_main(argv))


if __name__ == "__main__":
    app()
