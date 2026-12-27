from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.messages import HumanMessage

from ccwerner.core.settings import SettingsError, SettingsManager, compute_token_budget
from ccwerner.core.storage import Store


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values: dict[str, str] = {}

    def get(_service: str, account: str) -> str | None:
        return values.get(account)

    def set_(_service: str, account: str, value: str) -> None:
        values[account] = value

    def delete(_service: str, account: str) -> None:
        values.pop(account, None)

    monkeypatch.setattr("ccwerner.core.settings.keyring.get_password", get)
    monkeypatch.setattr("ccwerner.core.settings.keyring.set_password", set_)
    monkeypatch.setattr("ccwerner.core.settings.keyring.delete_password", delete)
    for key in ("CCWERNER_BASE_URL", "CCWERNER_MODEL", "CCWERNER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return values


def test_migrates_legacy_single_provider(tmp_path: Path, fake_keyring: dict[str, str]) -> None:
    store = Store(tmp_path / "data")
    store.set_setting("base_url", "http://127.0.0.1:18200/v1")
    store.set_setting("model", "qwen4")
    store.set_setting("temperature", "0.35")
    fake_keyring["openai-compatible-api-key"] = "legacy-secret"

    settings = SettingsManager(store)
    providers = settings.list_providers()
    assert {p["id"] for p in providers} == {"deepseek", "custom"}
    custom = next(p for p in providers if p["id"] == "custom")
    assert custom["base_url"] == "http://127.0.0.1:18200/v1"
    assert custom["model"] == "qwen4"
    assert custom["is_default"] is True
    assert custom["api_key_present"] is True
    assert custom["temperature"] == 0.35

    view = settings.public_view()
    assert view["provider_id"] == "custom"
    assert view["model"] == "qwen4"
    assert view["show_reasoning"] is True
    assert view["default_workspace"] is None
    assert "xhigh" in view["reasoning_effort_options"]

    settings.ensure_defaults(tmp_path / "workspace")
    assert Path(settings.public_view()["default_workspace"]) == (tmp_path / "workspace").resolve()


async def test_provider_crud_and_keyring(tmp_path: Path, fake_keyring: dict[str, str]) -> None:
    store = Store(tmp_path / "data")
    settings = SettingsManager(store)
    created = settings.create_provider(
        name="Local Qwen",
        base_url="http://localhost:11434/v1",
        model="qwen3",
        api_key="local-key",
        temperature=0.1,
        models=["qwen3", "qwen3-vl"],
        supports_vision=False,
    )
    provider_id = created["id"]
    assert created["is_default"] is False
    assert created["api_key_present"] is True
    assert created["models"] == ["qwen3", "qwen3-vl"]
    assert fake_keyring[f"provider:{provider_id}"] == "local-key"

    updated = settings.update_provider(
        provider_id,
        name="Local Model",
        base_url="http://localhost:9999/v1",
        model="qwen3-vl",
        temperature=0.4,
        supports_vision=True,
    )
    assert updated["name"] == "Local Model"
    assert updated["base_url"] == "http://localhost:9999/v1"
    assert updated["model"] == "qwen3-vl"
    assert updated["supports_vision"] is True

    settings.set_default_provider(provider_id)
    assert settings.get_provider()["id"] == provider_id
    with pytest.raises(SettingsError):
        settings.update_provider(provider_id, name="   ")

    result = settings.delete_provider(provider_id)
    assert result["deleted"] is True
    assert provider_id not in {p["id"] for p in settings.list_providers()}
    assert result["default_provider_id"] in {p["id"] for p in settings.list_providers()}
    assert f"provider:{provider_id}" not in fake_keyring

    only = settings.list_providers()[0]
    for other in settings.list_providers()[1:]:
        settings.delete_provider(other["id"])
    with pytest.raises(SettingsError):
        settings.delete_provider(only["id"])


async def test_provider_connection_and_model_discovery(
    tmp_path: Path, fake_keyring: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store(tmp_path / "data")
    settings = SettingsManager(store)
    provider = settings.create_provider(
        name="Remote",
        base_url="http://models.local/v1",
        model="custom-model",
        api_key="remote-key",
        supports_vision=False,
    )
    calls: list[tuple[str, dict[str, Any]]] = []

    class MockClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> MockClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            calls.append((url, headers or {}))
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "vision-model",
                            "architecture": {"input_modalities": ["text", "image"]},
                        },
                        {"id": "text-model"},
                    ]
                },
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr("ccwerner.core.settings.httpx.AsyncClient", MockClient)
    result = await settings.test_provider(provider["id"])
    assert result["ok"] is True
    assert result["models"] == ["custom-model", "vision-model", "text-model"]
    assert result["provider"]["supports_vision"] is True
    assert result["provider"]["models"] == ["custom-model", "vision-model", "text-model"]
    assert calls[0][0] == "http://models.local/v1/models"
    assert calls[0][1]["Authorization"] == "Bearer remote-key"

    class FailingClient(MockClient):
        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            return httpx.Response(401, request=httpx.Request("GET", url))

    monkeypatch.setattr("ccwerner.core.settings.httpx.AsyncClient", FailingClient)
    failed = await settings.test_provider(provider["id"])
    assert failed["ok"] is False
    assert "401" in failed["message"]


def test_settings_update_default_workspace_and_reasoning(
    tmp_path: Path, fake_keyring: dict[str, str]
) -> None:
    store = Store(tmp_path / "data")
    settings = SettingsManager(store)
    workspace = tmp_path / "new-workspace"
    view = settings.update(default_workspace=str(workspace), show_reasoning=False, temperature=0.5)
    assert Path(view["default_workspace"]) == workspace.resolve()
    assert view["show_reasoning"] is False
    assert view["temperature"] == 0.5
    assert workspace.is_dir()


def test_chat_openai_subclass_captures_reasoning_content() -> None:
    from langchain_core.messages import AIMessageChunk

    from ccwerner.core.settings import CCWernerChatOpenAI

    model = CCWernerChatOpenAI(
        model="mock",
        api_key="test",
        base_url="http://127.0.0.1:1/v1",
        reasoning_effort="high",
    )
    chunk = {
        "choices": [
            {
                "delta": {"reasoning_content": "think"},
                "finish_reason": None,
            }
        ]
    }
    generation = model._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, None)
    assert generation is not None
    assert generation.message.additional_kwargs["reasoning_content"] == "think"


def test_provider_token_limits_validation_and_model_payload(
    tmp_path: Path, fake_keyring: dict[str, str]
) -> None:
    store = Store(tmp_path / "data")
    settings = SettingsManager(store)
    created = settings.create_provider(
        name="Token Limits",
        base_url="http://localhost:11434/v1",
        model="qwen3",
        api_key="local-key",
        max_output_tokens=4096,
        max_context_tokens=32000,
    )
    assert created["max_output_tokens"] == 4096
    assert created["max_context_tokens"] == 32000

    updated = settings.update_provider(
        created["id"], max_output_tokens=2048, max_context_tokens=16000
    )
    assert updated["max_output_tokens"] == 2048
    assert updated["max_context_tokens"] == 16000

    with pytest.raises(SettingsError):
        settings.create_provider(
            name="Invalid",
            base_url="http://localhost:11434/v1",
            model="qwen3",
            max_output_tokens=4096,
            max_context_tokens=4096,
        )
    with pytest.raises(SettingsError):
        settings.update_provider(created["id"], max_output_tokens=20000)
    with pytest.raises(SettingsError):
        settings.create_provider(
            name="Invalid",
            base_url="http://localhost:11434/v1",
            model="qwen3",
            max_output_tokens=1,
        )

    budget = compute_token_budget(2048, 16000)
    model = settings.build_chat_model(provider_id=created["id"])
    assert model.profile is not None
    assert model.profile.get("max_input_tokens") == budget.input_token_budget
    assert model.profile.get("max_output_tokens") == 2048
    payload = model._get_request_payload([HumanMessage(content="hi")])
    assert payload["max_tokens"] == 2048
    assert "max_completion_tokens" not in payload


def test_global_langchain_settings_precedence_validation_and_model_kwargs(
    tmp_path: Path, fake_keyring: dict[str, str], monkeypatch
) -> None:
    env_names = (
        "LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S",
        "CCWERNER_LANGCHAIN_TIMEOUT_S",
        "CCWERNER_LANGCHAIN_MAX_RETRIES",
        "CCWERNER_LANGCHAIN_STREAM_USAGE",
    )
    for name in env_names:
        monkeypatch.delenv(name, raising=False)
    settings = SettingsManager(Store(tmp_path / "data"))
    provider = settings.create_provider(
        name="LangChain Test",
        base_url="http://localhost:11434/v1",
        model="qwen4",
        api_key="local-key",
    )
    assert settings.public_view()["langchain"] == {
        "stream_chunk_timeout": None,
        "timeout": None,
        "max_retries": None,
        "stream_usage": None,
    }

    model = settings.build_chat_model(provider_id=provider["id"])
    assert model.stream_chunk_timeout == 300.0
    assert model.request_timeout == 120.0
    assert model.max_retries == 2
    assert model.stream_usage is False

    # Blank/unspecified saved values fall back to environment, then defaults.
    monkeypatch.setenv("LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S", "77")
    monkeypatch.setenv("CCWERNER_LANGCHAIN_TIMEOUT_S", "88")
    monkeypatch.setenv("CCWERNER_LANGCHAIN_MAX_RETRIES", "4")
    monkeypatch.setenv("CCWERNER_LANGCHAIN_STREAM_USAGE", "true")
    model = settings.build_chat_model(provider_id=provider["id"])
    assert model.stream_chunk_timeout == 77.0
    assert model.request_timeout == 88.0
    assert model.max_retries == 4
    assert model.stream_usage is True

    # Explicit settings win over environment values. Zero disables the chunk timeout.
    view = settings.update(
        langchain={
            "stream_chunk_timeout": 0,
            "timeout": 240,
            "max_retries": 0,
            "stream_usage": False,
        }
    )
    assert view["langchain"] == {
        "stream_chunk_timeout": 0.0,
        "timeout": 240.0,
        "max_retries": 0,
        "stream_usage": False,
    }
    model = settings.build_chat_model(provider_id=provider["id"])
    assert model.stream_chunk_timeout == 0.0
    assert model.request_timeout == 240.0
    assert model.max_retries == 0
    assert model.stream_usage is False

    # Clearing saved values returns to environment/default resolution.
    settings.update(
        langchain={
            "stream_chunk_timeout": None,
            "timeout": None,
            "max_retries": None,
            "stream_usage": None,
        }
    )
    model = settings.build_chat_model(provider_id=provider["id"])
    assert model.stream_chunk_timeout == 77.0
    assert model.request_timeout == 88.0
    assert model.max_retries == 4
    assert model.stream_usage is True

    for bad in (
        {"stream_chunk_timeout": -1},
        {"stream_chunk_timeout": 3601},
        {"timeout": 0},
        {"max_retries": 11},
        {"max_retries": 1.5},
        {"stream_usage": "yes"},
        {"unknown": 1},
    ):
        with pytest.raises(SettingsError):
            settings.set_langchain_settings(bad)
