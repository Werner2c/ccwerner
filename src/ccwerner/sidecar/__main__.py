from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from platformdirs import user_data_dir

from ccwerner.sidecar.server import SidecarServer


def _configure_stdio() -> None:
    """Use UTF-8 for the stdio protocol regardless of the Windows code page."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    _configure_stdio()
    if raw_argv and raw_argv[0] == "--python-exec":
        if len(raw_argv) != 2:
            print("usage: ccwerner-sidecar --python-exec <code>", file=sys.stderr)
            return 2
        # run_python_code re-enters the frozen sidecar with this internal mode.
        # It behaves like `python -c`: a fresh process, same bundled runtime,
        # workspace cwd and the caller-provided stdout/stderr pipes.
        sys.argv = ["-c"]
        exec(compile(raw_argv[1], "<python_execute>", "exec"), {"__name__": "__main__"})
        return 0
    if raw_argv and raw_argv[0] == "--plugin-worker":
        if len(raw_argv) != 2:
            print("usage: ccwerner-sidecar --plugin-worker <package-dir>", file=sys.stderr)
            return 2
        from ccwerner.extensions.worker import main as worker_main

        return worker_main(["ccwerner-sidecar", raw_argv[1]])
    parser = argparse.ArgumentParser(description="CCWerner stdio JSON-RPC sidecar")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args(raw_argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    data_dir = Path(args.data_dir) if args.data_dir else Path(user_data_dir("CCWerner", "CCWerner"))
    workspace = Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()
    server = SidecarServer(data_dir=data_dir, workspace=workspace)
    try:
        asyncio.run(server.serve())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
