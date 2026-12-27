---
name: workspace-notes
description: Use the notes tools when the user wants a quick Markdown note or an outline of one.
---

# Workspace Notes

When to use: the user asks to create a Markdown note or inspect the heading structure of a note in the workspace.

## Tools

- `workspace-notes__outline_note` reads a note through the capability broker and returns its Markdown headings. It needs `fs.read`.
- `workspace-notes__create_note` writes a note through the capability broker. It needs `fs.write`.

The first write in a session may ask for approval. If approval is denied, do not try to write the file another way; report the denial to the user.

Prefer short notes with clear `##` headings. After creating a note, tell the user the workspace-relative path.
