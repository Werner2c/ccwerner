# CCWerner Baseline v1.2 (Frozen)

Frozen on 2026-12-22 after the design alignment rounds.

> Historical record, superseded by v1.3 and the current implementation. Old
> “capability pack” terminology was later renamed to extension/plugin; do not
> implement this frozen text as the current format contract.

## Product

| Item | Decision |
| --- | --- |
| Name | CCWerner |
| Primary scenario | General personal and developer automation |
| Base | LangChain v1 `create_agent` + LangGraph SQLite checkpointer |
| Desktop | Tauri 2 + React + TypeScript + Python sidecar |
| Target | Windows first (x64) |
| Pack format | `.agentpack.zip`: Skill, Plugin, Bundle |
| Model access | OpenAI-compatible first; DeepSeek, Qwen-compatible gateways, Ollama |
| Security boundary | Worker subprocess + host capability broker + trust warnings; not an OS sandbox |
| Visual direction | Grouped cards, local liquid glass, no phone chrome |
| Palette | Black / neutral gray; semantic color only for status |
| Design reference | `emilkowalski/skills` (Apple design + design engineering), adapted not copied |
| Iconography | Open-source Lucide icons; no SF Symbols, SF Pro, or Apple artwork |

## Defining advantage

**Verified capability packs with enforced capability consent.**

1. Installing is a validation pipeline, not "unzip and enable".
2. Declared permissions, scope and reasons are confirmed at install.
3. Bundled tests run in a worker against a fake broker; a pack with no tests stays
   `unverified`, and a pack with failed tests cannot be enabled.
4. Every plugin capability request goes through the broker, which checks the
   manifest declaration, scope and grants, asks when policy requires it, and
   writes an audit row.
5. Installed files, archive digest and content digest are checked again before
   enable and worker start.

The boundary is explicit: code plugins are trusted local code. The broker
enforces calls that use `PluginContext`; it cannot stop plugin code from
calling the operating system directly.

## First-release scope

- Desktop chat, streaming text, tool call cards, permission sheet, question
  sheet, pack manager, run history and settings.
- Core tools: file read/write/edit/list/search, shell, Python, HTTP, web fetch,
  web search, todo plan, ask user, skill load/resource read.
- Pack manager: inspect, consent, test, install, enable, disable, test rerun,
  rollback, uninstall, persistent workspace grants.
- Settings: OpenAI-compatible base URL/model/temperature and OS credential-store
  API key; workspace/data locations; system/light/dark appearance.

## Deliberately out of v1

- OS-level sandboxing for plugin workers
- Publisher signatures and a remote pack marketplace
- Skill self-evolution / auto-distillation
- Multi-agent orchestration
- Mobile clients
- Bundling a Chromium browser runtime

## Related documents

- [Design system](../DESIGN.md)
- [Architecture](architecture.md)
- [Current skills and plugins specification](skills-and-plugins-spec.md) (replaces the old capability-pack spec)
- [Security model](security-model.md)
