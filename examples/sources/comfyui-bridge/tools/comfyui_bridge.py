"""ComfyUI bridge plugin tools (generic workspace workflow edition).

The plugin reads an API-format workflow from the workspace and only applies
prompt/size/seed/prefix edits before handing the batch to the host GPU
coordinator. It deliberately does not validate node classes, supported
parameters, model files, or numeric ranges; ComfyUI remains the authority on
whether a patched graph can run.
"""

from __future__ import annotations

import copy
import json
import math
import re
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

_COMFYUI_BASE = "http://127.0.0.1:8188"
_PROMPT_KEYS = {"text", "text_g", "text_l", "clip_l", "t5xxl", "prompt", "positive_prompt"}
_TOKEN_PROMPT = "__PROMPT__"
_TOKEN_NEGATIVE = "__NEGATIVE_PROMPT__"
_TOKEN_SEED = "__SEED__"
_TOKEN_ASPECT = "__ASPECT_RATIO__"
_TOKEN_MEGAPIXELS = "__MEGAPIXELS__"
_TOKEN_WIDTH = "__WIDTH__"
_TOKEN_HEIGHT = "__HEIGHT__"
_TOKEN_PREFIX = "__PREFIX__"
_SIZE_TOKENS = {_TOKEN_ASPECT, _TOKEN_MEGAPIXELS, _TOKEN_WIDTH, _TOKEN_HEIGHT}


def _random_seed() -> int:
    return secrets.randbelow(2**31 - 1)


def _seed_value(value: Any) -> int:
    if value is None:
        return _random_seed()
    try:
        seed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("seed must be an integer") from exc
    return _random_seed() if seed < 0 else seed


def _is_link(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], (str, int))
        and not isinstance(value[0], bool)
        and isinstance(value[1], (int, float))
        and not isinstance(value[1], bool)
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _workflow_candidates(name: str) -> list[str]:
    raw = name.strip().replace("\\", "/")
    if raw.lower().endswith(".json"):
        variants = [raw]
    else:
        variants = [f"{raw}.json", f"{raw}.api.json", raw]
    has_path = "/" in raw or raw.startswith(".") or ":" in raw
    if has_path:
        candidates = variants
    else:
        candidates = [f"comfyui-workflows/{variant}" for variant in variants] + variants
    return list(dict.fromkeys(candidates))


def _load_workflow(ctx: Any, name: Any) -> tuple[dict[str, Any], str]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("workflow must be a workspace API-format JSON file name or relative path")
    candidates = _workflow_candidates(name)
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            text = ctx.read_text(candidate)
        except Exception as exc:  # noqa: BLE001 - try the next workspace candidate
            last_error = exc
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Workflow {candidate!r} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Workflow {candidate!r} must be a JSON object")
        return data, candidate
    raise ValueError(
        f"Cannot read workflow {name!r} from the workspace (tried {', '.join(candidates)}): {last_error}"
    )


def _replace_tokens(value: Any, replacements: dict[str, Any], used: set[str]) -> Any:
    if isinstance(value, str):
        if value in replacements:
            used.add(value)
            return replacements[value]
        pattern = re.compile(
            "|".join(
                re.escape(token)
                for token in sorted(replacements, key=len, reverse=True)
            )
        )

        def replace_one(match: re.Match[str]) -> str:
            token = match.group(0)
            used.add(token)
            return str(replacements[token])

        # One regex pass keeps user text literal: a prompt containing
        # "__SEED__" or "__PREFIX__" is not expanded a second time.
        return pattern.sub(replace_one, value)
    if isinstance(value, list):
        return [_replace_tokens(item, replacements, used) for item in value]
    if isinstance(value, dict):
        return {
            key: _replace_tokens(item, replacements, used) for key, item in value.items()
        }
    return value


def _upstream_ids(workflow: dict[str, Any], roots: set[str]) -> set[str]:
    seen: set[str] = set()
    stack = [node_id for node_id in roots if node_id in workflow]
    while stack:
        node_id = stack.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        node = workflow.get(node_id)
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for value in inputs.values():
            if _is_link(value):
                linked = str(value[0])
                if linked in workflow and linked not in seen:
                    stack.append(linked)
    return seen


def _conditioning_ids(workflow: dict[str, Any], kind: str) -> set[str]:
    roots: set[str] = set()
    for node in workflow.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if kind in str(key).lower() and _is_link(value):
                roots.add(str(value[0]))
    return _upstream_ids(workflow, roots)


def _text_encoder_ids(workflow: dict[str, Any], ids: set[str]) -> set[str]:
    result: set[str] = set()
    for node_id in ids:
        node = workflow.get(node_id)
        if not isinstance(node, dict):
            continue
        if "textencode" in str(node.get("class_type") or "").lower():
            result.add(node_id)
    return result


def _set_prompt(workflow: dict[str, Any], node_ids: set[str], text: str) -> None:
    for node_id in node_ids:
        node = workflow.get(node_id)
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key, value in list(inputs.items()):
            if key.lower() not in _PROMPT_KEYS:
                continue
            if isinstance(value, str):
                inputs[key] = text
            elif _is_link(value):
                linked = workflow.get(str(value[0]))
                if not isinstance(linked, dict):
                    continue
                linked_inputs = linked.get("inputs")
                linked_class = str(linked.get("class_type") or "").lower()
                if not isinstance(linked_inputs, dict) or not (
                    "primitive" in linked_class or "string" in linked_class
                ):
                    continue
                for linked_key in ("value", "text", "string", "prompt"):
                    if isinstance(linked_inputs.get(linked_key), str):
                        linked_inputs[linked_key] = text


def _find_size_nodes(
    workflow: dict[str, Any],
) -> tuple[list[str], list[str], list[str]]:
    aspect: list[str] = []
    megapixels: list[str] = []
    latent: list[str] = []
    for node_id, node in workflow.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if "aspect_ratio" in inputs:
            aspect.append(node_id)
        if "megapixels" in inputs:
            megapixels.append(node_id)
        cls = str(node.get("class_type") or "").lower()
        width = inputs.get("width")
        height = inputs.get("height")
        width_ok = isinstance(width, str) or isinstance(width, (int, float)) and not isinstance(width, bool)
        height_ok = isinstance(height, str) or isinstance(height, (int, float)) and not isinstance(height, bool)
        if (
            "latent" in cls
            and "upscale" not in cls
            and "scale" not in cls
            and width_ok
            and height_ok
            and not _is_link(width)
            and not _is_link(height)
        ):
            latent.append(node_id)
    return aspect, megapixels, latent


def _baseline_size(
    workflow: dict[str, Any],
    aspect_nodes: list[str],
    megapixel_nodes: list[str],
    latent: list[str],
) -> tuple[str | None, float | None, int | None, int | None]:
    aspect: str | None = None
    megapixels: float | None = None
    width: int | None = None
    height: int | None = None
    for node_id in aspect_nodes:
        inputs = workflow[node_id].get("inputs") or {}
        raw_aspect = inputs.get("aspect_ratio")
        if aspect is None and isinstance(raw_aspect, str) and "__" not in raw_aspect:
            aspect = raw_aspect
    for node_id in megapixel_nodes:
        inputs = workflow[node_id].get("inputs") or {}
        raw_megapixels = _number(inputs.get("megapixels"))
        if megapixels is None and raw_megapixels is not None:
            megapixels = raw_megapixels
    for node_id in latent:
        inputs = workflow[node_id].get("inputs") or {}
        raw_width = _number(inputs.get("width"))
        raw_height = _number(inputs.get("height"))
        if width is None and raw_width is not None and raw_width > 0:
            width = int(raw_width)
        if height is None and raw_height is not None and raw_height > 0:
            height = int(raw_height)
        if aspect is None and width and height:
            aspect = f"{width}:{height}"
        if megapixels is None and width and height:
            megapixels = width * height / 1_000_000
        break
    return aspect, megapixels, width, height


def _parse_ratio(aspect_ratio: Any) -> tuple[float, float] | None:
    text = str(aspect_ratio).replace("：", ":")
    match = re.search(r"(\d+(?:\.\d+)?)\s*[:/]\s*(\d+(?:\.\d+)?)", text)
    if not match:
        return None
    ratio_w = float(match.group(1))
    ratio_h = float(match.group(2))
    if ratio_w <= 0 or ratio_h <= 0:
        return None
    return ratio_w, ratio_h


def _aspect_options(ctx: Any, class_type: str) -> list[str] | None:
    """Ask ComfyUI for the exact combo labels accepted by an aspect_ratio input."""
    try:
        response = ctx.http_request(
            "GET", f"{_COMFYUI_BASE}/object_info/{quote(class_type, safe='')}"
        )
        if not isinstance(response, dict) or response.get("status") not in (None, 200):
            return None
        body = response.get("body")
        data = json.loads(body) if isinstance(body, str) else body
        if not isinstance(data, dict):
            return None
        info = data.get(class_type)
        if not isinstance(info, dict):
            info = data
        node_inputs = info.get("input")
        if not isinstance(node_inputs, dict):
            return None
        for section in ("required", "optional"):
            spec = (node_inputs.get(section) or {}).get("aspect_ratio")
            if not isinstance(spec, list) or not spec:
                continue
            options = None
            if (
                len(spec) >= 2
                and isinstance(spec[1], dict)
                and isinstance(spec[1].get("options"), list)
            ):
                options = spec[1]["options"]
            elif isinstance(spec[0], list):
                options = spec[0]
            if options is not None:
                return [str(option) for option in options]
    except Exception:  # noqa: BLE001 - best-effort; an unchanged value lets ComfyUI report errors
        return None
    return None


def _normalize_aspect_ratio(
    ctx: Any,
    workflow: dict[str, Any],
    aspect_nodes: list[str],
    aspect_ratio: str,
) -> str:
    """Map a short ratio like 9:16 to this node's exact ComfyUI combo option."""
    if ctx is None or not aspect_nodes:
        return aspect_ratio
    target_ratio = _parse_ratio(aspect_ratio)
    checked: set[str] = set()
    for node_id in aspect_nodes:
        node = workflow.get(node_id)
        if not isinstance(node, dict):
            continue
        class_type = str(node.get("class_type") or "")
        if not class_type or class_type in checked:
            continue
        checked.add(class_type)
        options = _aspect_options(ctx, class_type)
        if not options:
            continue
        if aspect_ratio in options:
            return aspect_ratio
        if target_ratio is None:
            continue
        for option in options:
            option_ratio = _parse_ratio(option)
            if (
                option_ratio is not None
                and abs(
                    option_ratio[0] / option_ratio[1]
                    - target_ratio[0] / target_ratio[1]
                )
                < 1e-6
            ):
                return option
    return aspect_ratio


def _pixel_size(aspect_ratio: Any, megapixels: float) -> tuple[int, int] | None:
    if not math.isfinite(megapixels) or megapixels <= 0:
        return None
    total = megapixels * 1_000_000
    ratio = _parse_ratio(aspect_ratio)
    if ratio is None:
        width = height = math.sqrt(total)
    else:
        width = math.sqrt(total * ratio[0] / ratio[1])
        height = total / width

    def align(value: float) -> int:
        return max(8, int(round(value / 8.0)) * 8)

    return align(width), align(height)


def _workflow_label(found: str) -> str:
    stem = Path(found).stem
    if stem.lower().endswith(".api"):
        stem = stem[:-4]
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", stem).strip("-")
    return cleaned or "workflow"


def _apply_job(
    workflow: dict[str, Any],
    job: dict[str, Any],
    *,
    index: int,
    workflow_label: str,
    ctx: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    prompt = str(job.get("prompt") or "").strip()
    if not prompt:
        raise ValueError(f"jobs[{index}].prompt must not be empty")
    negative_present = job.get("negative_prompt") is not None
    negative_prompt = str(job.get("negative_prompt") or "")
    seed = _seed_value(job.get("seed"))
    prefix = job.get("prefix") or job.get("filename_prefix")
    if not isinstance(prefix, str) or not prefix.strip():
        prefix = (
            f"ccwerner-{workflow_label}-{time.strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(2)}-{index + 1:02d}"
        )

    patched = copy.deepcopy(workflow)
    aspect_nodes, megapixel_nodes, latent_nodes = _find_size_nodes(patched)
    baseline_aspect, baseline_mp, baseline_w, baseline_h = _baseline_size(
        patched, aspect_nodes, megapixel_nodes, latent_nodes
    )
    aspect_provided = job.get("aspect_ratio") not in (None, "")
    megapixels_provided = job.get("megapixels") is not None
    aspect_ratio = (
        str(job["aspect_ratio"]) if aspect_provided else baseline_aspect or "1:1"
    )
    aspect_ratio = _normalize_aspect_ratio(
        ctx, patched, aspect_nodes, aspect_ratio
    )
    if megapixels_provided:
        try:
            megapixels = float(job["megapixels"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"jobs[{index}].megapixels must be a number") from exc
    else:
        megapixels = baseline_mp if baseline_mp is not None else 1.0
    pixels = _pixel_size(aspect_ratio, megapixels)
    width = pixels[0] if pixels is not None else baseline_w
    height = pixels[1] if pixels is not None else baseline_h

    replacements: dict[str, Any] = {
        _TOKEN_PROMPT: prompt,
        _TOKEN_NEGATIVE: negative_prompt,
        _TOKEN_SEED: seed,
        _TOKEN_ASPECT: aspect_ratio,
        _TOKEN_MEGAPIXELS: megapixels,
        _TOKEN_PREFIX: prefix,
    }
    if width is not None and height is not None:
        replacements[_TOKEN_WIDTH] = width
        replacements[_TOKEN_HEIGHT] = height
    used_tokens: set[str] = set()
    patched = _replace_tokens(patched, replacements, used_tokens)

    positive_nodes = _text_encoder_ids(
        patched, _conditioning_ids(patched, "positive")
    )
    negative_nodes = _text_encoder_ids(
        patched, _conditioning_ids(patched, "negative")
    ) - positive_nodes
    all_text_nodes = _text_encoder_ids(patched, set(patched))
    if not positive_nodes and len(all_text_nodes) == 1:
        positive_nodes = set(all_text_nodes)
    _set_prompt(patched, positive_nodes, prompt)
    if negative_present:
        _set_prompt(patched, negative_nodes, negative_prompt)

    for node in patched.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key in ("noise_seed", "seed"):
            value = inputs.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                inputs[key] = seed
        if isinstance(inputs.get("filename_prefix"), str):
            inputs["filename_prefix"] = prefix

    size_was_requested = (
        aspect_provided or megapixels_provided or bool(used_tokens & _SIZE_TOKENS)
    )
    if size_was_requested:
        for node_id in aspect_nodes:
            inputs = patched[node_id]["inputs"]
            inputs["aspect_ratio"] = aspect_ratio
        for node_id in megapixel_nodes:
            inputs = patched[node_id]["inputs"]
            inputs["megapixels"] = megapixels
        if width is not None and height is not None:
            for node_id in latent_nodes:
                inputs = patched[node_id]["inputs"]
                inputs["width"] = width
                inputs["height"] = height

    metadata = {
        "seed": seed,
        "aspect_ratio": aspect_ratio,
        "megapixels": megapixels,
        "prefix": prefix,
    }
    return patched, metadata


def generate(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    workflow, found = _load_workflow(ctx, args.get("workflow"))
    jobs = args.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("jobs must be a non-empty array; put all requested images in this one call")
    timeout_s = int(args.get("timeout_s") or 600)
    label = _workflow_label(found)
    prepared: list[dict[str, Any]] = []
    metadata: list[dict[str, Any]] = []
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise ValueError(f"jobs[{index}] must be an object")
        patched, item_meta = _apply_job(
            workflow, job, index=index, workflow_label=label, ctx=ctx
        )
        prepared.append(patched)
        metadata.append(item_meta)

    result = ctx.comfyui_generate_jobs(
        prepared,
        label,
        label=found,
        timeout_s=timeout_s,
    )
    if not isinstance(result, dict):
        raise RuntimeError("ComfyUI bridge returned an unexpected result")
    host_jobs = result.get("jobs")
    if not isinstance(host_jobs, list):
        raise RuntimeError("ComfyUI bridge returned an unexpected jobs result")
    merged_jobs: list[dict[str, Any]] = []
    for host_job in host_jobs:
        if not isinstance(host_job, dict):
            continue
        try:
            index = int(host_job.get("index", -1))
        except (TypeError, ValueError):
            index = -1
        merged = dict(host_job)
        if 0 <= index < len(metadata):
            merged.update(metadata[index])
        merged_jobs.append(merged)

    return {
        **result,
        "workflow": found,
        "workflow_label": found,
        "config_id": label,
        "requested_count": len(prepared),
        "completed_count": len(merged_jobs),
        "jobs": merged_jobs,
    }
