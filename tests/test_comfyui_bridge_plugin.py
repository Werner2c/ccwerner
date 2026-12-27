from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


def _load_plugin() -> ModuleType:
    path = (
        Path(__file__).resolve().parents[1]
        / "examples"
        / "sources"
        / "comfyui-bridge"
        / "tools"
        / "comfyui_bridge.py"
    )
    spec = importlib.util.spec_from_file_location("comfyui_bridge_plugin_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeComfyContext:
    def __init__(self, files: dict[str, Any]) -> None:
        self.files = files
        self.read_calls: list[str] = []
        self.http_calls: list[tuple[str, str]] = []
        self.calls: list[dict[str, Any]] = []

    def read_text(self, path: str) -> str:
        self.read_calls.append(path)
        if path not in self.files:
            raise FileNotFoundError(path)
        value = self.files[path]
        return value if isinstance(value, str) else json.dumps(value)

    def http_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: str | None = None,
    ) -> dict[str, Any]:
        del headers, body
        self.http_calls.append((method, url))
        if url == "http://127.0.0.1:8188/object_info/ResolutionSelector":
            return {
                "status": 200,
                "headers": {},
                "body": json.dumps(
                    {
                        "ResolutionSelector": {
                            "input": {
                                "required": {
                                    "aspect_ratio": [
                                        "COMBO",
                                        {
                                            "options": [
                                                "1:1 (Square)",
                                                "2:3 (Portrait Photo)",
                                                "3:2 (Photo)",
                                                "3:4 (Portrait Standard)",
                                                "4:3 (Standard)",
                                                "9:16 (Portrait Widescreen)",
                                                "16:9 (Widescreen)",
                                                "21:9 (Ultrawide)",
                                            ]
                                        },
                                    ],
                                    "megapixels": ["FLOAT", {"default": 1.0}],
                                }
                            }
                        }
                    }
                ),
            }
        return {"status": 404, "headers": {}, "body": "{}"}

    def comfyui_generate_jobs(
        self,
        workflows: list[dict[str, Any]],
        config_id: str,
        *,
        label: str = "",
        timeout_s: int = 600,
    ) -> dict[str, Any]:
        self.calls.append(
            {
                "workflows": workflows,
                "config_id": config_id,
                "label": label,
                "timeout_s": timeout_s,
            }
        )
        return {
            "config_id": config_id,
            "requested_count": len(workflows),
            "completed_count": len(workflows),
            "jobs": [
                {
                    "index": index,
                    "prompt_id": f"prompt-{index}",
                    "images": [
                        {
                            "path": f"outputs/comfyui/image-{index}.png",
                            "width": 1024,
                            "height": 1024,
                        }
                    ],
                }
                for index in range(len(workflows))
            ],
            "errors": [],
            "cancelled_indices": [],
            "elapsed_s": 1.0,
        }


def _krea_text() -> str:
    path = (
        Path(__file__).resolve().parents[1]
        / "examples"
        / "comfyui-workflows"
        / "krea2-turbo-fast.api.json"
    )
    return path.read_text(encoding="utf-8")


def test_generate_loads_workspace_krea_workflow_and_auto_patches_all_supported_fields() -> None:
    plugin = _load_plugin()
    ctx = FakeComfyContext(
        {"comfyui-workflows/krea2-turbo-fast.api.json": _krea_text()}
    )
    result = plugin.generate(
        {
            "workflow": "krea2-turbo-fast.api.json",
            "jobs": [
                {
                    "prompt": "First prompt",
                    "negative_prompt": "Should not overwrite shared positive node",
                    "seed": 123,
                    "aspect_ratio": "9:16",
                    "megapixels": 0.8,
                    "prefix": "my-prefix",
                }
            ],
            "timeout_s": 60,
        },
        ctx,
    )

    assert ctx.read_calls[0] == "comfyui-workflows/krea2-turbo-fast.api.json"
    assert ctx.http_calls == [
        ("GET", "http://127.0.0.1:8188/object_info/ResolutionSelector")
    ]
    assert len(ctx.calls) == 1
    call = ctx.calls[0]
    assert call["config_id"] == "krea2-turbo-fast"
    assert call["label"] == "comfyui-workflows/krea2-turbo-fast.api.json"
    assert call["timeout_s"] == 60
    workflow = call["workflows"][0]
    assert workflow["353"]["inputs"]["text"] == "First prompt"
    assert workflow["357"]["inputs"]["aspect_ratio"] == "9:16 (Portrait Widescreen)"
    assert workflow["357"]["inputs"]["megapixels"] == 0.8
    assert workflow["362"]["inputs"]["noise_seed"] == 123
    assert workflow["365"]["inputs"]["filename_prefix"] == "my-prefix"
    assert "Should not overwrite" not in json.dumps(workflow, ensure_ascii=False)

    assert result["workflow"] == "comfyui-workflows/krea2-turbo-fast.api.json"
    assert result["completed_count"] == 1
    assert result["errors"] == []
    assert result["jobs"][0]["seed"] == 123
    assert result["jobs"][0]["aspect_ratio"] == "9:16 (Portrait Widescreen)"
    assert result["jobs"][0]["megapixels"] == 0.8
    assert result["jobs"][0]["prefix"] == "my-prefix"
    assert result["jobs"][0]["images"][0]["path"] == "outputs/comfyui/image-0.png"


def test_placeholders_take_priority_for_prompt_negative_seed_size_and_prefix() -> None:
    plugin = _load_plugin()
    workflow = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "__NEGATIVE_PROMPT__"}},
        "3": {
            "class_type": "KSampler",
            "inputs": {"positive": ["1", 0], "negative": ["2", 0], "seed": "__SEED__"},
        },
        "4": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": "__WIDTH__", "height": "__HEIGHT__"},
        },
        "5": {
            "class_type": "ResolutionSelector",
            "inputs": {"aspect_ratio": "__ASPECT_RATIO__", "megapixels": "__MEGAPIXELS__"},
        },
        "6": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "__PREFIX__"},
        },
    }
    ctx = FakeComfyContext({"comfyui-workflows/synthetic.api.json": workflow})
    result = plugin.generate(
        {
            "workflow": "comfyui-workflows/synthetic.api.json",
            "jobs": [
                {
                    "prompt": "A placeholder prompt",
                    "negative_prompt": "A placeholder negative",
                    "seed": 444,
                    "aspect_ratio": "4:3",
                    "megapixels": 1.0,
                    "prefix": "from-argument",
                }
            ],
        },
        ctx,
    )

    patched = ctx.calls[0]["workflows"][0]
    width = patched["4"]["inputs"]["width"]
    height = patched["4"]["inputs"]["height"]
    assert isinstance(width, int) and isinstance(height, int)
    assert width % 8 == 0 and height % 8 == 0
    assert abs(width / height - 4 / 3) < 0.02
    assert patched["1"]["inputs"]["text"] == "A placeholder prompt"
    assert patched["2"]["inputs"]["text"] == "A placeholder negative"
    assert patched["3"]["inputs"]["seed"] == 444
    assert patched["5"]["inputs"]["aspect_ratio"] == "4:3 (Standard)"
    assert patched["5"]["inputs"]["megapixels"] == 1.0
    assert patched["6"]["inputs"]["filename_prefix"] == "from-argument"
    assert result["jobs"][0]["seed"] == 444
    assert result["jobs"][0]["aspect_ratio"] == "4:3 (Standard)"


def test_auto_detection_without_placeholders_keeps_non_prompt_text_fields_untouched() -> None:
    plugin = _load_plugin()
    workflow = {
        "10": {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "text": "original positive",
                "token_normalization": "none",
            },
        },
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "original negative"}},
        "12": {
            "class_type": "KSampler",
            "inputs": {
                "positive": ["10", 0],
                "negative": ["11", 0],
                "seed": 7,
                "steps": 8,
            },
        },
        "13": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": 640, "height": 480},
        },
        "14": {"class_type": "SaveImage", "inputs": {"filename_prefix": "old-prefix"}},
    }
    ctx = FakeComfyContext({"plain.api.json": workflow})
    result = plugin.generate(
        {
            "workflow": "plain.api.json",
            "jobs": [
                {
                    "prompt": "new positive",
                    "negative_prompt": "new negative",
                    "aspect_ratio": "16:9",
                    "megapixels": 0.5,
                }
            ],
        },
        ctx,
    )

    patched = ctx.calls[0]["workflows"][0]
    assert patched["10"]["inputs"]["text"] == "new positive"
    assert patched["10"]["inputs"]["token_normalization"] == "none"
    assert patched["11"]["inputs"]["text"] == "new negative"
    assert patched["12"]["inputs"]["steps"] == 8
    assert patched["12"]["inputs"]["seed"] != 7
    width, height = patched["13"]["inputs"]["width"], patched["13"]["inputs"]["height"]
    assert abs(width / height - 16 / 9) < 0.02
    assert patched["14"]["inputs"]["filename_prefix"].startswith("ccwerner-plain-")
    assert result["jobs"][0]["seed"] == patched["12"]["inputs"]["seed"]
    assert result["jobs"][0]["prefix"].startswith("ccwerner-plain-")


def test_unknown_workflow_and_unusual_values_are_passed_through_without_prevalidation() -> None:
    plugin = _load_plugin()
    original = {
        "abc": {"class_type": "SomeUnknownNode", "inputs": {"foo": "bar"}},
    }
    ctx = FakeComfyContext({"comfyui-workflows/unknown.api.json": original})
    result = plugin.generate(
        {
            "workflow": "unknown.api.json",
            "jobs": [
                {
                    "prompt": "hello",
                    "aspect_ratio": "not-a-normal-ratio",
                    "megapixels": 99.9,
                }
            ],
        },
        ctx,
    )

    assert ctx.calls[0]["workflows"][0] == original
    assert ctx.calls[0]["workflows"][0] is not original
    assert result["completed_count"] == 1
    assert result["jobs"][0]["aspect_ratio"] == "not-a-normal-ratio"
    assert result["jobs"][0]["megapixels"] == 99.9


def test_generate_batches_many_jobs_and_uses_workspace_candidate_order() -> None:
    plugin = _load_plugin()
    tiny = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__"}},
        "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
    }
    ctx = FakeComfyContext({"comfyui-workflows/many.api.json": tiny})
    result = plugin.generate(
        {"workflow": "many", "jobs": [{"prompt": f"Prompt {index}"} for index in range(25)]},
        ctx,
    )
    assert ctx.read_calls[0] == "comfyui-workflows/many.json"
    assert ctx.read_calls[1] == "comfyui-workflows/many.api.json"
    assert len(ctx.calls) == 1
    assert len(ctx.calls[0]["workflows"]) == 25
    assert ctx.calls[0]["workflows"][0]["1"]["inputs"]["text"] == "Prompt 0"
    assert ctx.calls[0]["workflows"][24]["1"]["inputs"]["text"] == "Prompt 24"
    assert result["requested_count"] == 25
    assert result["completed_count"] == 25
    assert len({item["seed"] for item in result["jobs"]}) > 1


def test_generate_reports_missing_or_invalid_workflow_files() -> None:
    plugin = _load_plugin()
    ctx = FakeComfyContext({})
    with pytest.raises(ValueError, match="workflow must be a workspace"):
        plugin.generate({"jobs": [{"prompt": "x"}]}, ctx)
    with pytest.raises(ValueError, match="Cannot read workflow"):
        plugin.generate({"workflow": "missing", "jobs": [{"prompt": "x"}]}, ctx)
    assert ctx.read_calls[:4] == [
        "comfyui-workflows/missing.json",
        "comfyui-workflows/missing.api.json",
        "comfyui-workflows/missing",
        "missing.json",
    ]

    bad = FakeComfyContext({"bad.json": "{not json"})
    with pytest.raises(ValueError, match="is not valid JSON"):
        plugin.generate({"workflow": "bad.json", "jobs": [{"prompt": "x"}]}, bad)
    empty_graph = FakeComfyContext({"empty.api.json": {}})
    with pytest.raises(ValueError, match="jobs must be a non-empty array"):
        plugin.generate({"workflow": "empty.api.json", "jobs": []}, empty_graph)


def test_jobs_are_deep_copied_per_job() -> None:
    plugin = _load_plugin()
    template = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__"}},
        "2": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512}},
        "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "seed": 0}},
        "4": {"class_type": "SaveImage", "inputs": {"filename_prefix": "orig"}},
    }
    ctx = FakeComfyContext({"a.api.json": template})
    before = copy.deepcopy(template)
    plugin.generate(
        {
            "workflow": "a.api.json",
            "jobs": [{"prompt": "first", "seed": 1}, {"prompt": "second", "seed": 2}],
        },
        ctx,
    )
    first, second = ctx.calls[0]["workflows"]
    assert first["1"]["inputs"]["text"] == "first"
    assert second["1"]["inputs"]["text"] == "second"
    assert first["3"]["inputs"]["seed"] == 1 and second["3"]["inputs"]["seed"] == 2
    assert template == before


def test_missing_optional_negative_prompt_leaves_existing_negative_untouched() -> None:
    plugin = _load_plugin()
    workflow = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__"}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "existing negative"}},
        "3": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "negative": ["2", 0]}},
    }
    ctx = FakeComfyContext({"a.api.json": workflow})
    plugin.generate({"workflow": "a.api.json", "jobs": [{"prompt": "new positive"}]}, ctx)
    patched = ctx.calls[0]["workflows"][0]
    assert patched["1"]["inputs"]["text"] == "new positive"
    assert patched["2"]["inputs"]["text"] == "existing negative"


def test_aspect_option_lookup_failure_is_non_fatal_and_leaves_value_unchanged() -> None:
    class NoMetadataContext(FakeComfyContext):
        def http_request(
            self,
            method: str,
            url: str,
            headers: dict[str, str] | None = None,
            body: str | None = None,
        ) -> dict[str, Any]:
            del method, url, headers, body
            raise RuntimeError("ComfyUI metadata endpoint unavailable")

    plugin = _load_plugin()
    ctx = NoMetadataContext({"krea.api.json": _krea_text()})
    result = plugin.generate(
        {
            "workflow": "krea.api.json",
            "jobs": [{"prompt": "A test", "aspect_ratio": "9:16", "megapixels": 0.5}],
        },
        ctx,
    )
    assert ctx.calls[0]["workflows"][0]["357"]["inputs"]["aspect_ratio"] == "9:16"
    assert result["jobs"][0]["aspect_ratio"] == "9:16"


def test_aspect_only_combo_is_normalized_and_written_without_megapixels() -> None:
    class AspectOnlyContext(FakeComfyContext):
        def http_request(
            self,
            method: str,
            url: str,
            headers: dict[str, str] | None = None,
            body: str | None = None,
        ) -> dict[str, Any]:
            if url.endswith("/object_info/AspectRatioNode"):
                self.http_calls.append((method, url))
                return {
                    "status": 200,
                    "headers": {},
                    "body": json.dumps(
                        {
                            "AspectRatioNode": {
                                "input": {
                                    "required": {
                                        "aspect_ratio": [
                                            "COMBO",
                                            {
                                                "options": [
                                                    "16:9 (Widescreen)",
                                                    "9:16 (Portrait Widescreen)",
                                                ]
                                            },
                                        ]
                                    }
                                }
                            }
                        }
                    ),
                }
            return super().http_request(method, url, headers, body)

    plugin = _load_plugin()
    workflow = {
        "1": {
            "class_type": "AspectRatioNode",
            "inputs": {"aspect_ratio": "16:9 (Widescreen)"},
        },
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "__PROMPT__"}},
    }
    ctx = AspectOnlyContext({"aspect.api.json": workflow})
    result = plugin.generate(
        {
            "workflow": "aspect.api.json",
            "jobs": [{"prompt": "Portrait", "aspect_ratio": "9:16"}],
        },
        ctx,
    )
    patched = ctx.calls[0]["workflows"][0]
    assert patched["1"]["inputs"]["aspect_ratio"] == "9:16 (Portrait Widescreen)"
    assert "megapixels" not in patched["1"]["inputs"]
    assert result["jobs"][0]["aspect_ratio"] == "9:16 (Portrait Widescreen)"


def test_prompt_token_literals_are_not_expanded_a_second_time() -> None:
    plugin = _load_plugin()
    workflow = {
        "1": {
            "class_type": "CustomTextNode",
            "inputs": {"text": "style __PROMPT__"},
        }
    }
    ctx = FakeComfyContext({"literal.api.json": workflow})
    plugin.generate(
        {
            "workflow": "literal.api.json",
            "jobs": [{"prompt": "literal __SEED__ and __PREFIX__", "seed": 42, "prefix": "pp"}],
        },
        ctx,
    )
    patched = ctx.calls[0]["workflows"][0]
    assert patched["1"]["inputs"]["text"] == "style literal __SEED__ and __PREFIX__"
