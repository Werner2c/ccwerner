---
name: skill-create
description: Create, revise, and validate CCWerner skills as AstrBot-style SKILL.md bundles. Use when the user asks to create, scaffold, improve, package, or review a skill for CCWerner.
---

# Create CCWerner Skills

Build small, reusable instruction bundles that another agent can discover and follow reliably.

## Core design rules

- Assume the model already knows general facts. Include only task-specific procedures, constraints, and resources.
- Match instruction precision to risk. Use flexible guidance for judgment-heavy work and deterministic scripts for fragile operations.
- Keep `SKILL.md` focused. Put detailed reference material in `references/`, repeatable automation in `scripts/`, and output material in `assets/`.
- Link every optional resource directly from `SKILL.md` and state when to use it. Avoid deep chains of references.
- Do not add process documents such as `README.md`, changelogs, installation guides, or quick-reference duplicates.
- Do not add OpenAI- or Codex-specific metadata, directories, tools, or installation steps unless the user explicitly targets that runtime.

## Establish the intended behavior

Before writing files, identify:

1. Concrete requests that should trigger the skill.
2. Expected outputs or actions.
3. Required tools, permissions, and runtime assumptions.
4. Failure cases that need explicit guardrails.

Ask only for information that materially changes the result. Infer ordinary details from the current task and environment.

## Choose the target

In CCWerner, author a new skill under `skills/<skill-name>` in the current workspace by default. The folder is the source package that can be zipped and uploaded later.

- A CCWerner skill is installed from an AstrBot-style raw zip containing `SKILL.md` at the archive root or in a top-level skill folder.
- Do not edit an installed skill directly under the app data directory. The Skills page editor is the supported way to revise an installed local skill.
- Plugin-provided skills are read-only in the Skills page. Modify one only when the user is working in that plugin's source tree and explicitly requests the change.
- If the requested target is not writable, create the skill under `skills/<skill-name>` in the workspace and explain how to install it.
- Do not enable, install, or change permissions for a skill unless the user asks you to.

## Name the skill

- Use lowercase letters, digits, and hyphens only.
- Keep the name under 64 characters.
- Prefer a short action-oriented name.
- Name the folder exactly the same as the frontmatter `name`.

## Plan only necessary resources

For each repeated operation, decide whether plain instructions are sufficient:

- Add `scripts/` only for deterministic, repeatable operations.
- Add `references/` only for material the agent may need to consult while working.
- Add `assets/` only for files intended to be copied or incorporated into outputs.

Do not create empty resource directories.

## Write SKILL.md

Start with YAML frontmatter containing only `name` and `description`:

```yaml
---
name: example-skill
description: Describe what the skill does and the concrete requests or situations that should trigger it.
---
```

Make the description specific enough for discovery. Put all trigger guidance in the description because CCWerner includes it in the available-skills list and loads the body only after the skill is selected.

Write the body as direct instructions:

- Use imperative language.
- Put the main workflow before edge cases.
- State important safety boundaries close to the affected action.
- Use the CCWerner tool names actually available in the current runtime when a workflow depends on tools, such as `read_file`, `write_file`, `edit_file`, `list_directory`, `glob_files`, `grep_files`, `run_shell`, and `python_execute`. Use `glob_files` for filenames, `grep_files` for text content, and `python_execute` for all Python code; never call `python`/`py` through `run_shell`.
- Remember that `run_shell` and `python_execute` require one-time approval on every call, even in full access, and their child processes are not confined to the workspace. Path restrictions apply to the built-in file tools. Foreground timeouts promote to background jobs; read them with `job_output` and stop them with `job_kill` instead of resubmitting the same command.
- Prefer relative paths inside the skill so it works after installation.
- Keep examples short and representative.

## Initialize or update files

For a new skill, prefer the bundled initializer when Python and shell execution are available:

```text
python <this-skill-directory>/scripts/init_skill.py <skill-name> --path <target-skills-root> --description <description>
```

Use the installed skill directory returned by `load_skill` for `<this-skill-directory>`. Add `--resources scripts,references,assets` with only the directories that are needed. The initializer refuses to overwrite an existing skill.

If shell execution is unavailable, create the directory and UTF-8 `SKILL.md` with `write_file`. Create optional resources only after their content is known.

When updating a skill, read its complete `SKILL.md` and directly referenced resources before editing. Preserve useful behavior and avoid unrelated restructuring.

## Validate

When Python and shell execution are available, run:

```text
python <this-skill-directory>/scripts/validate_skill.py <created-skill-directory>
```

Otherwise verify manually:

- The directory name is valid and matches frontmatter `name`.
- `SKILL.md` is UTF-8 and has valid YAML frontmatter.
- `description` explains both capability and trigger conditions.
- The body is non-empty and operational.
- Every referenced file exists and every bundled file has a clear purpose.
- Instructions do not assume unavailable tools, paths, credentials, or permissions.

Run any bundled scripts on representative safe inputs. Fix validation or execution failures before presenting the skill.

## Finish

When the skill is ready to install, package the skill folder itself so the zip contains `<skill-name>/SKILL.md` and its resources. Tell the user to upload that zip on the Skills page or install it with the CCWerner CLI. Report the created or updated location, included resources, validation performed, and any activation step still required.
