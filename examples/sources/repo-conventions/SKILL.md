---
name: repo-conventions
description: Check a repository's own instructions before changing it.
---

# Repo Conventions

When to use: before editing files in a repository, or when a task involves project-specific rules.

## Workflow

1. Look for `AGENTS.md`, `CONTRIBUTING.md`, `README.md`, and formatter/linter configuration at the repository root.
2. Discover filenames with `glob_files`, then read the relevant files with `read_file`; use `grep_files` only for text content.
3. Note the test command and the style rules that apply to the files you will touch.
4. Make the smallest change that satisfies the request.
5. Run the most targeted available test or check, and report exactly what was run and what happened.

Use `read_skill_resource` with skill id `repo-conventions` and path `resources/checklist.md` for the short checklist.

Never invent a test result. If a check cannot run, say why.
