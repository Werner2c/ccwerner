---
name: comfyui-bridge
description: Generate one or many images locally with the ComfyUI bridge using an API-format workflow JSON from the workspace. Plan the whole request up front, send all jobs in one call, and let the bridge inject prompt/size/seed/prefix and queue everything in ComfyUI's native FIFO queue while the local LLM stays unloaded until the whole batch is finished.
---

# Local ComfyUI Image Generation

Use this skill for image-generation requests. The bridge runs **any API-format ComfyUI workflow** stored in the workspace. It does not expose a config catalog: `workflow` is a workspace file name or relative path. The plugin only injects prompts, aspect ratio, megapixels, seed and filename prefix before submitting. It does not validate node types, allowed ratios, megapixel ranges, negative-prompt capability, model files or whether a field was found; ComfyUI itself decides whether a workflow can run.

## Workflow files

- Workflows must be **ComfyUI API-format**: a JSON object whose keys are node ids and whose values have `class_type` and `inputs`. ComfyUI's regular UI save (`nodes` / `links`) is not API-format; ask the user to export with **Save (API Format)** if only a UI workflow exists.
- Put workflows in the workspace folder `comfyui-workflows/` and pass just the file name (for example `krea2-turbo-fast.api.json`). The plugin tries `comfyui-workflows/<name>` first, then the workspace root. A workspace-relative path such as `comfyui-workflows/my-flow.api.json` also works. `.json` and `.api.json` are tried when no extension is supplied.
- If the user has not named a workflow, look for JSON files in `comfyui-workflows/` in the workspace (or ask which one to use). Do not read a workflow into the LLM and rewrite it; pass its name to `generate` and let the plugin patch it.
- The repository includes one example at `examples/comfyui-workflows/krea2-turbo-fast.api.json`; it can be copied to the workspace for testing.

## Batch rule — one call for the whole request

First plan all requested images, then make **exactly one** `comfyui-bridge__generate` call for this request. All jobs use the same workflow. A single-image request is `jobs` with one item. Do not call `generate` once per image, in parallel or one after another.

If the user asks for six images with different themes, put six job objects in the one `jobs` array. If they want several variations of one idea, put one job per variation in the same array, changing the prompt, seed, aspect ratio or megapixels as needed. Do not make a second `generate` call while a batch is running; wait for its result.

## Tool arguments

Call `comfyui-bridge__generate` like:

```json
{
  "workflow": "krea2-turbo-fast.api.json",
  "jobs": [
    {
      "prompt": "first complete positive prompt",
      "negative_prompt": "optional negative prompt",
      "seed": 123456789,
      "aspect_ratio": "9:16",
      "megapixels": 1.0,
      "prefix": "my-image"
    },
    {"prompt": "second complete positive prompt", "aspect_ratio": "16:9", "megapixels": 1.2}
  ],
  "timeout_s": 600
}
```

Top-level fields are `workflow`, `jobs` and optional `timeout_s` (per-image execution timeout after that image starts; queue waiting is not counted; default 600). There is no hard job-count limit and no config id.

Each job has a required `prompt`; all other fields are optional:

- `negative_prompt`: only injected into distinct negative text nodes. If the negative chain points back to the same positive text node (for example Krea2's `ConditioningZeroOut`), the positive prompt is not overwritten; use `__NEGATIVE_PROMPT__` in a dedicated node if that workflow needs an explicit negative.
- `seed`: integer; omitted or negative gives each job a random seed.
- `aspect_ratio`: always pass the short numeric ratio such as `9:16`, `16:9`, `4:3`, `3:4` or `1:1` (full-width colon is fine). For a combo `aspect_ratio` input such as `ResolutionSelector`, the plugin asks ComfyUI `object_info` for that node's allowed labels and maps the numeric ratio to the exact one (for example `9:16` → `9:16 (Portrait Widescreen)`) before submitting. Do not copy long labels from a previous error; just give the numeric ratio. An exact label already usable is also kept. Unknown strings are passed through without validation.
- `megapixels`: total pixels in millions, for example `1.0`. No range validation. Omitted values keep the workflow's existing size; if only one size field is supplied, the workflow's existing other field is used when available.
- `prefix`: output filename prefix; omitted gives `ccwerner-<workflow>-<timestamp>-<index>` (the legacy input name `filename_prefix` is accepted as an alias).

For every job, write a detailed positive prompt in English unless the user asks for another language. If a prompt-writing skill is installed and applicable, follow it. Infer the aspect ratio from the wording (portrait/vertical, landscape/horizontal, square); leave the workflow's default size if no size was requested or you cannot tell what the workflow's size controls expect.

## How injection works

No mapping file is needed. For each job the plugin deep-copies the workflow and tries these methods, in order:

1. **Placeholders** (explicit and always win): replace `__PROMPT__`, `__NEGATIVE_PROMPT__`, `__SEED__`, `__ASPECT_RATIO__`, `__MEGAPIXELS__`, `__WIDTH__`, `__HEIGHT__`, `__PREFIX__` wherever they appear in the workflow JSON. Width and height are computed from aspect ratio and megapixels (rounded to a multiple of 8 for direct latent controls).
2. **Automatic discovery** (best effort, no error if missing): walk the `positive` and `negative` conditioning links to find text-encoder nodes and set their text inputs; set `aspect_ratio` / `megapixels` fields on size nodes or set numeric latent `width` / `height`; set numeric `noise_seed` / `seed` fields and `filename_prefix` fields. Positive and negative targets are kept distinct. For a node with an `aspect_ratio` combo, its exact option is resolved from ComfyUI `/object_info/<class_type>`; a returned `aspect_ratio` therefore tells you the actual normalized label (for example `9:16 (Portrait Widescreen)`).
3. If nothing matches for an optional field, leave the workflow as-is. Never reject the workflow for an unrecognised node type, missing model, missing target, odd ratio string or out-of-range value; submit it and let ComfyUI return the result/error.

Only the fields above are touched. The plugin never changes model filenames, samplers, steps, LoRA settings, output format, or other workflow values. In particular, do not add extra validation or cleanup logic to the plugin.

## GPU and batch behavior

The bridge submits all jobs to ComfyUI's native FIFO queue. It stops the local LLM once, keeps it unloaded while ComfyUI works through every queued image, then unloads ComfyUI and restarts the LLM once after the whole batch reaches terminal state. The chat status reads `正在生成 N 张图片` while the queue runs, then `正在释放 ComfyUI` → `正在恢复 LLM` → `生成完成`. Do not try to control KVMem, ComfyUI, or model processes with shell or Python tools.

If a job fails or times out, the bridge cancels the remaining running/pending `prompt_id`s immediately, keeps completed images, restores the LLM once, and returns `errors` plus `cancelled_indices`.

## Result handling

A result has `workflow`, `workflow_label`, `requested_count`, `completed_count`, `jobs`, `errors`, `cancelled_indices` and `elapsed_s`. Each completed job is ordered by zero-based `index` and includes its `seed`, `aspect_ratio`, `megapixels`, `prefix`, `prompt_id`, and `images[].path`.

When `errors` is empty, report every successful job's image path(s), workflow name, actual seed, and aspect ratio/megapixels when present.

If `errors` is non-empty, the bridge stopped after the first failure: later indices in `cancelled_indices` were not generated. Report successful jobs first, then the failed index and its message. Do not automatically resubmit failed or cancelled jobs unless the user asks. If the workflow file cannot be read, tell the user to place an API-format JSON under `comfyui-workflows/`; if ComfyUI rejects the workflow, report its message plainly instead of adding pre-checks.
