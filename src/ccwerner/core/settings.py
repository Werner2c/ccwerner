from __future__ import annotations

import json
import math
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import keyring
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from ccwerner.core.storage import Store, utcnow

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
KEYRING_SERVICE = "CCWerner"
KEYRING_ACCOUNT = "openai-compatible-api-key"
DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_MODEL = "deepseek-chat"
REASONING_EFFORTS = ("default", "none", "low", "medium", "high", "xhigh")
DEFAULT_WORKSPACE_KEY = "default_workspace"
DEFAULT_PROVIDER_KEY = "default_provider_id"
SHOW_REASONING_KEY = "show_reasoning"
LANGCHAIN_SETTING_KEYS = {
    "stream_chunk_timeout": "langchain_stream_chunk_timeout",
    "timeout": "langchain_timeout",
    "max_retries": "langchain_max_retries",
    "stream_usage": "langchain_stream_usage",
}
DEFAULT_LANGCHAIN_STREAM_CHUNK_TIMEOUT = 300.0
DEFAULT_LANGCHAIN_TIMEOUT = 120.0
DEFAULT_LANGCHAIN_MAX_RETRIES = 2
DEFAULT_LANGCHAIN_STREAM_USAGE = False
MAX_LANGCHAIN_TIMEOUT = 3600.0
MAX_LANGCHAIN_RETRIES = 10
LANGCHAIN_STREAM_CHUNK_TIMEOUT_ENV = "LANGCHAIN_OPENAI_STREAM_CHUNK_TIMEOUT_S"
LANGCHAIN_TIMEOUT_ENV = "CCWERNER_LANGCHAIN_TIMEOUT_S"
LANGCHAIN_MAX_RETRIES_ENV = "CCWERNER_LANGCHAIN_MAX_RETRIES"
LANGCHAIN_STREAM_USAGE_ENV = "CCWERNER_LANGCHAIN_STREAM_USAGE"
DEFAULT_MAX_OUTPUT_TOKENS = 8192
DEFAULT_MAX_CONTEXT_TOKENS = 128000
MIN_MAX_OUTPUT_TOKENS = 64
MAX_MAX_OUTPUT_TOKENS = 262144
MIN_MAX_CONTEXT_TOKENS = 2048
MAX_MAX_CONTEXT_TOKENS = 4_000_000
MIN_INPUT_TOKEN_RESERVE = 1024
COMPRESSION_TRIGGER_RATIO = 0.82
COMPRESSION_KEEP_RATIO = 0.15


class SettingsError(Exception):
    pass


class CCWernerChatOpenAI(ChatOpenAI):
    """ChatOpenAI plus capture of third-party ``reasoning_content`` fields.

    The OpenAI-compatible servers used by CCWerner (local qwen, DeepSeek and
    similar gateways) stream reasoning in ``delta.reasoning_content``. The
    upstream ChatOpenAI class explicitly ignores that non-standard field, so
    this thin subclass copies it into ``additional_kwargs`` while leaving all
    request/response handling to LangChain.
    """

    def _get_request_payload(
        self,
        input_: Any,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        # CCWerner targets OpenAI-compatible Chat Completions gateways, most of
        # which accept the established ``max_tokens`` field.
        if "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
        return payload

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: dict | None,
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if generation is None:
            return None
        choices = chunk.get("choices") or (chunk.get("chunk") or {}).get("choices") or []
        if choices and isinstance(choices[0], dict):
            delta = choices[0].get("delta") or {}
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                generation.message.additional_kwargs["reasoning_content"] = reasoning
        return generation

    def _create_chat_result(self, response, generation_info=None):
        result = super()._create_chat_result(response, generation_info)
        try:
            data = response if isinstance(response, dict) else response.model_dump()
            choices = data.get("choices") or []
            for choice, generation in zip(choices, result.generations, strict=False):
                message = choice.get("message") or {}
                reasoning = message.get("reasoning_content") or message.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    generation.message.additional_kwargs["reasoning_content"] = reasoning
        except Exception:  # noqa: BLE001 - reasoning capture must not break chat
            pass
        return result


@dataclass
class ModelConfig:
    base_url: str
    model: str
    api_key: str | None
    api_key_source: str
    temperature: float = 0.2
    supports_vision: bool = True
    provider_id: str = ""
    reasoning_effort: str | None = None
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS

    @property
    def token_budget(self) -> TokenBudget:
        return compute_token_budget(self.max_output_tokens, self.max_context_tokens)


@dataclass(frozen=True)
class TokenBudget:
    max_output_tokens: int
    max_context_tokens: int
    input_token_budget: int
    compression_trigger_tokens: int
    compression_keep_tokens: int
    summary_input_tokens: int


def compute_token_budget(max_output_tokens: int, max_context_tokens: int) -> TokenBudget:
    reserve = min(2048, max(256, max_context_tokens // 16))
    input_budget = max(512, max_context_tokens - max_output_tokens - reserve)
    return TokenBudget(
        max_output_tokens=max_output_tokens,
        max_context_tokens=max_context_tokens,
        input_token_budget=input_budget,
        compression_trigger_tokens=max(256, int(input_budget * COMPRESSION_TRIGGER_RATIO)),
        compression_keep_tokens=max(128, int(input_budget * COMPRESSION_KEEP_RATIO)),
        summary_input_tokens=max(512, min(16_000, input_budget // 2)),
    )


def _validate_base_url(value: str) -> str:
    value = value.strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SettingsError("Base URL must be an http(s) URL with a host")
    if parts.username or parts.password:
        raise SettingsError("Base URL must not contain credentials")
    return value


def _validate_temperature(value: Any) -> float:
    try:
        temperature = float(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError("Temperature must be a number between 0 and 2") from exc
    if not 0 <= temperature <= 2:
        raise SettingsError("Temperature must be between 0 and 2")
    return temperature


def _clean_models(raw: Any) -> list[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = []
    if not isinstance(raw, list):
        return []
    models: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        value = item.strip()
        if value and value not in models:
            models.append(value)
    return models[:200]


def _validate_int_limit(
    value: Any,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> int:
    if isinstance(value, bool):
        raise SettingsError(f"{field} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{field} must be an integer") from exc
    if isinstance(value, float) and not value.is_integer():
        raise SettingsError(f"{field} must be an integer")
    if number < minimum or number > maximum:
        raise SettingsError(f"{field} must be between {minimum} and {maximum}")
    return number


def _validate_langchain_seconds(
    value: Any,
    *,
    field: str,
    allow_zero: bool = False,
) -> float:
    if isinstance(value, bool):
        raise SettingsError(f"{field} must be a number of seconds")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{field} must be a number of seconds") from exc
    if not math.isfinite(number):
        raise SettingsError(f"{field} must be a finite number of seconds")
    if allow_zero and number == 0:
        return 0.0
    if number < 1 or number > MAX_LANGCHAIN_TIMEOUT:
        suffix = "0 (disabled) or " if allow_zero else ""
        raise SettingsError(f"{field} must be {suffix}between 1 and {MAX_LANGCHAIN_TIMEOUT:g} seconds")
    return number


def _parse_env_bool(value: str) -> bool | None:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return None


def _validated_token_limits(
    max_output_tokens: Any,
    max_context_tokens: Any,
) -> tuple[int, int]:
    output = _validate_int_limit(
        max_output_tokens,
        field="Max output tokens",
        minimum=MIN_MAX_OUTPUT_TOKENS,
        maximum=MAX_MAX_OUTPUT_TOKENS,
    )
    context = _validate_int_limit(
        max_context_tokens,
        field="Context window",
        minimum=MIN_MAX_CONTEXT_TOKENS,
        maximum=MAX_MAX_CONTEXT_TOKENS,
    )
    if context - output < MIN_INPUT_TOKEN_RESERVE:
        raise SettingsError(
            "Context window must leave at least 1024 tokens for input beyond the max output limit"
        )
    return output, context


class SettingsManager:
    def __init__(self, store: Store):
        self.store = store
        self._ensure_providers()

    # ---- keyring helpers --------------------------------------------------

    @staticmethod
    def _keyring_get(account: str) -> str | None:
        try:
            return keyring.get_password(KEYRING_SERVICE, account)
        except Exception:  # noqa: BLE001 - a missing backend should not crash settings reads
            return None

    @staticmethod
    def _keyring_set(account: str, api_key: str) -> None:
        try:
            keyring.set_password(KEYRING_SERVICE, account, api_key)
        except Exception as exc:  # noqa: BLE001
            raise SettingsError(
                f"Could not store the API key in Windows Credential Manager: {exc}"
            ) from exc

    @staticmethod
    def _keyring_delete(account: str) -> None:
        try:
            keyring.delete_password(KEYRING_SERVICE, account)
        except Exception:  # noqa: BLE001 - clearing a missing key is fine
            pass

    # ---- provider bootstrap / migration -----------------------------------

    def _provider_rows(self) -> list[dict[str, Any]]:
        return self.store.fetchall("SELECT * FROM providers ORDER BY created_at, id")

    def _ensure_providers(self) -> None:
        rows = self._provider_rows()
        if not rows:
            now = utcnow()
            legacy_base = self.store.get_setting("base_url") or DEFAULT_BASE_URL
            legacy_model = self.store.get_setting("model") or DEFAULT_MODEL
            legacy_temperature_raw = self.store.get_setting("temperature") or "0.2"
            try:
                legacy_temperature = _validate_temperature(legacy_temperature_raw)
            except SettingsError:
                legacy_temperature = 0.2
            self.store.execute(
                "INSERT INTO providers(id, name, base_url, default_model, api_key_ref, temperature, "
                "max_output_tokens, max_context_tokens, models_json, supports_vision, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "deepseek",
                    "DeepSeek API",
                    DEEPSEEK_BASE_URL,
                    DEEPSEEK_MODEL,
                    "provider:deepseek",
                    0.2,
                    DEFAULT_MAX_OUTPUT_TOKENS,
                    DEFAULT_MAX_CONTEXT_TOKENS,
                    Store.dumps([DEEPSEEK_MODEL, "deepseek-reasoner"]),
                    0,
                    now,
                    now,
                ),
            )
            self.store.execute(
                "INSERT INTO providers(id, name, base_url, default_model, api_key_ref, temperature, "
                "max_output_tokens, max_context_tokens, models_json, supports_vision, "
                "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "custom",
                    "自定义提供商",
                    legacy_base,
                    legacy_model,
                    KEYRING_ACCOUNT,
                    legacy_temperature,
                    DEFAULT_MAX_OUTPUT_TOKENS,
                    DEFAULT_MAX_CONTEXT_TOKENS,
                    Store.dumps([legacy_model]),
                    1,
                    now,
                    now,
                ),
            )
            self.store.set_setting(DEFAULT_PROVIDER_KEY, "custom")
            rows = self._provider_rows()
        default_id = self.store.get_setting(DEFAULT_PROVIDER_KEY)
        ids = {row["id"] for row in rows}
        if not default_id or default_id not in ids:
            self.store.set_setting(DEFAULT_PROVIDER_KEY, rows[0]["id"])

    def ensure_defaults(self, workspace: Path | None = None) -> None:
        """Set the global default workspace and backfill legacy sessions."""
        if workspace is not None:
            resolved = Path(workspace).expanduser().resolve()
            if not self.store.get_setting(DEFAULT_WORKSPACE_KEY):
                self.store.set_setting(DEFAULT_WORKSPACE_KEY, str(resolved))
            self.store.execute(
                "UPDATE sessions SET workspace=? WHERE workspace IS NULL", (str(resolved),)
            )

    def get_default_workspace(self) -> str | None:
        value = self.store.get_setting(DEFAULT_WORKSPACE_KEY)
        return value or None

    def set_default_workspace(self, value: str) -> str:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            raise SettingsError("Workspace path must be absolute")
        resolved = path.resolve()
        if resolved.exists() and not resolved.is_dir():
            raise SettingsError("Workspace path is not a directory")
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SettingsError(f"Could not create workspace directory: {exc}") from exc
        self.store.set_setting(DEFAULT_WORKSPACE_KEY, str(resolved))
        return str(resolved)

    # ---- providers --------------------------------------------------------

    def _provider_row(self, provider_id: str | None = None) -> dict[str, Any]:
        default_id = self.store.get_setting(DEFAULT_PROVIDER_KEY)
        if provider_id:
            row = self.store.fetchone("SELECT * FROM providers WHERE id=?", (provider_id,))
            if row is not None:
                return row
        if default_id:
            row = self.store.fetchone("SELECT * FROM providers WHERE id=?", (default_id,))
            if row is not None:
                return row
        row = self.store.fetchone("SELECT * FROM providers ORDER BY created_at, id LIMIT 1")
        if row is None:
            raise SettingsError("No model provider configured")
        return row

    def _provider_public(self, row: dict[str, Any]) -> dict[str, Any]:
        default_id = self.store.get_setting(DEFAULT_PROVIDER_KEY)
        api_key = self._keyring_get(str(row["api_key_ref"]))
        models = _clean_models(row.get("models_json"))
        model = str(row["default_model"])
        if model and model not in models:
            models.insert(0, model)
        return {
            "id": row["id"],
            "name": row["name"],
            "base_url": row["base_url"],
            "model": model,
            "models": models,
            "temperature": float(row["temperature"]),
            "max_output_tokens": int(row["max_output_tokens"]),
            "max_context_tokens": int(row["max_context_tokens"]),
            "supports_vision": bool(row["supports_vision"]),
            "api_key_present": bool(api_key),
            "api_key_source": "keyring" if api_key else "none",
            "is_default": row["id"] == default_id,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_providers(self) -> list[dict[str, Any]]:
        return [self._provider_public(row) for row in self._provider_rows()]

    def get_provider(self, provider_id: str | None = None) -> dict[str, Any]:
        return self._provider_public(self._provider_row(provider_id))

    def create_provider(
        self,
        *,
        name: str,
        base_url: str,
        model: str,
        api_key: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
        models: list[str] | None = None,
        supports_vision: bool = True,
    ) -> dict[str, Any]:
        clean_name = str(name or "").strip()
        clean_model = str(model or "").strip()
        if not clean_name:
            raise SettingsError("Provider name must not be empty")
        if not clean_model:
            raise SettingsError("Model name must not be empty")
        url = _validate_base_url(str(base_url or ""))
        temp = _validate_temperature(temperature)
        output_tokens, context_tokens = _validated_token_limits(
            max_output_tokens, max_context_tokens
        )
        provider_id = f"p_{uuid.uuid4().hex[:12]}"
        key_ref = f"provider:{provider_id}"
        now = utcnow()
        model_list = _clean_models(models or [])
        if clean_model not in model_list:
            model_list.insert(0, clean_model)
        self.store.execute(
            "INSERT INTO providers(id, name, base_url, default_model, api_key_ref, temperature, "
            "max_output_tokens, max_context_tokens, models_json, supports_vision, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                provider_id,
                clean_name[:80],
                url,
                clean_model,
                key_ref,
                temp,
                output_tokens,
                context_tokens,
                Store.dumps(model_list),
                1 if supports_vision else 0,
                now,
                now,
            ),
        )
        if api_key:
            self._keyring_set(key_ref, api_key)
        return self.get_provider(provider_id)

    def update_provider(
        self,
        provider_id: str,
        *,
        name: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        max_context_tokens: int | None = None,
        models: list[str] | None = None,
        supports_vision: bool | None = None,
    ) -> dict[str, Any]:
        row = self._provider_row(provider_id)
        if row["id"] != provider_id:
            raise SettingsError(f"Provider not found: {provider_id}")
        updates: dict[str, Any] = {}
        if name is not None:
            clean = str(name).strip()
            if not clean:
                raise SettingsError("Provider name must not be empty")
            updates["name"] = clean[:80]
        if base_url is not None:
            updates["base_url"] = _validate_base_url(str(base_url))
        if model is not None:
            clean = str(model).strip()
            if not clean:
                raise SettingsError("Model name must not be empty")
            updates["default_model"] = clean
        if temperature is not None:
            updates["temperature"] = _validate_temperature(temperature)
        if max_output_tokens is not None or max_context_tokens is not None:
            output_tokens, context_tokens = _validated_token_limits(
                max_output_tokens
                if max_output_tokens is not None
                else int(row["max_output_tokens"]),
                max_context_tokens
                if max_context_tokens is not None
                else int(row["max_context_tokens"]),
            )
            if max_output_tokens is not None:
                updates["max_output_tokens"] = output_tokens
            if max_context_tokens is not None:
                updates["max_context_tokens"] = context_tokens
        if models is not None:
            model_list = _clean_models(models)
            if model and model.strip() and model.strip() not in model_list:
                model_list.insert(0, model.strip())
            if row["default_model"] not in model_list:
                model_list.insert(0, row["default_model"])
            updates["models_json"] = Store.dumps(model_list)
        if supports_vision is not None:
            updates["supports_vision"] = 1 if supports_vision else 0
        if api_key is not None:
            if api_key == "":
                self._keyring_delete(str(row["api_key_ref"]))
            else:
                self._keyring_set(str(row["api_key_ref"]), api_key)
        if updates:
            assignments = ", ".join(f"{key}=?" for key in updates)
            self.store.execute(
                f"UPDATE providers SET {assignments}, updated_at=? WHERE id=?",
                (*updates.values(), utcnow(), provider_id),
            )
        return self.get_provider(provider_id)

    def delete_provider(self, provider_id: str) -> dict[str, Any]:
        rows = self._provider_rows()
        if len(rows) <= 1:
            raise SettingsError("At least one model provider must remain")
        row = next((item for item in rows if item["id"] == provider_id), None)
        if row is None:
            raise SettingsError(f"Provider not found: {provider_id}")
        was_default = self.store.get_setting(DEFAULT_PROVIDER_KEY) == provider_id
        remaining = [item["id"] for item in rows if item["id"] != provider_id]
        self.store.execute(
            "UPDATE sessions SET provider_id=NULL, model=NULL WHERE provider_id=?", (provider_id,)
        )
        self.store.execute("DELETE FROM providers WHERE id=?", (provider_id,))
        self._keyring_delete(str(row["api_key_ref"]))
        if was_default:
            self.store.set_setting(DEFAULT_PROVIDER_KEY, remaining[0])
        return {"deleted": True, "default_provider_id": remaining[0] if was_default else self.store.get_setting(DEFAULT_PROVIDER_KEY)}

    def set_default_provider(self, provider_id: str) -> dict[str, Any]:
        row = self.store.fetchone("SELECT id FROM providers WHERE id=?", (provider_id,))
        if row is None:
            raise SettingsError(f"Provider not found: {provider_id}")
        self.store.set_setting(DEFAULT_PROVIDER_KEY, provider_id)
        return self.get_provider(provider_id)

    async def test_provider(self, provider_id: str) -> dict[str, Any]:
        row = self._provider_row(provider_id)
        if row["id"] != provider_id:
            raise SettingsError(f"Provider not found: {provider_id}")
        api_key = os.environ.get("CCWERNER_API_KEY") or self._keyring_get(str(row["api_key_ref"]))
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        url = f"{str(row['base_url']).rstrip('/')}/models"
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            return {"ok": False, "message": f"无法连接提供商：{exc}", "models": []}
        if response.status_code >= 400:
            message = f"提供商返回 HTTP {response.status_code}"
            if response.status_code in (401, 403):
                message += "，请检查 API Key"
            return {"ok": False, "message": message, "models": []}
        try:
            payload = response.json()
        except ValueError:
            return {"ok": False, "message": "提供商没有返回有效的 JSON", "models": []}
        raw_models = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_models, list):
            raw_models = payload if isinstance(payload, list) else []
        models: list[str] = []
        vision_models: list[str] = []
        for item in raw_models[:200]:
            if isinstance(item, str):
                models.append(item)
                continue
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id:
                continue
            models.append(model_id)
            architecture = item.get("architecture")
            if isinstance(architecture, dict):
                inputs = architecture.get("input_modalities")
                if isinstance(inputs, list) and "image" in inputs:
                    vision_models.append(model_id)
        if models:
            default_model = str(row["default_model"])
            if default_model not in models:
                models.insert(0, default_model)
            supports_vision = bool(vision_models) if vision_models else bool(row["supports_vision"])
            self.store.execute(
                "UPDATE providers SET models_json=?, supports_vision=?, updated_at=? WHERE id=?",
                (Store.dumps(models), 1 if supports_vision else 0, utcnow(), provider_id),
            )
        return {
            "ok": True,
            "message": f"连接成功，发现 {len(models)} 个模型",
            "models": models,
            "provider": self.get_provider(provider_id),
        }

    # ---- model resolution -------------------------------------------------

    def _default_env_override(self) -> bool:
        return any(
            os.environ.get(key)
            for key in ("CCWERNER_BASE_URL", "CCWERNER_MODEL", "CCWERNER_API_KEY")
        )

    def get_langchain_settings(self) -> dict[str, Any]:
        """Return explicitly saved global LangChain options; unset values are None."""

        def read_float(key: str) -> float | None:
            raw = self.store.get_setting(key)
            if raw in (None, ""):
                return None
            try:
                return float(raw)
            except (TypeError, ValueError):
                return None

        def read_int(key: str) -> int | None:
            raw = self.store.get_setting(key)
            if raw in (None, ""):
                return None
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None

        raw_usage = self.store.get_setting(LANGCHAIN_SETTING_KEYS["stream_usage"])
        stream_usage = None if raw_usage is None else raw_usage == "1"
        return {
            "stream_chunk_timeout": read_float(LANGCHAIN_SETTING_KEYS["stream_chunk_timeout"]),
            "timeout": read_float(LANGCHAIN_SETTING_KEYS["timeout"]),
            "max_retries": read_int(LANGCHAIN_SETTING_KEYS["max_retries"]),
            "stream_usage": stream_usage,
        }

    def set_langchain_settings(self, values: Any) -> dict[str, Any]:
        """Validate and save global LangChain options. None or blank clears a value."""
        if not isinstance(values, dict):
            raise SettingsError("LangChain settings must be an object")
        unknown = sorted(set(values) - set(LANGCHAIN_SETTING_KEYS))
        if unknown:
            raise SettingsError(f"Unknown LangChain settings: {', '.join(unknown)}")
        prepared: dict[str, str | None] = {}
        for name in LANGCHAIN_SETTING_KEYS:
            if name not in values:
                continue
            value = values[name]
            if value is None or (isinstance(value, str) and not value.strip()):
                prepared[name] = None
                continue
            if name == "stream_chunk_timeout":
                parsed = _validate_langchain_seconds(
                    value, field="Stream chunk timeout", allow_zero=True
                )
                prepared[name] = f"{parsed:g}"
            elif name == "timeout":
                parsed = _validate_langchain_seconds(value, field="Request timeout")
                prepared[name] = f"{parsed:g}"
            elif name == "max_retries":
                parsed_int = _validate_int_limit(
                    value,
                    field="LangChain max retries",
                    minimum=0,
                    maximum=MAX_LANGCHAIN_RETRIES,
                )
                prepared[name] = str(parsed_int)
            else:
                if not isinstance(value, bool):
                    raise SettingsError("LangChain stream usage must be a boolean")
                prepared[name] = "1" if value else "0"
        for name, serialized in prepared.items():
            key = LANGCHAIN_SETTING_KEYS[name]
            if serialized is None:
                self.store.execute("DELETE FROM settings WHERE key=?", (key,))
            else:
                self.store.set_setting(key, serialized)
        return self.get_langchain_settings()

    def resolve_langchain_settings(self) -> dict[str, Any]:
        """Resolve settings > environment > CCWerner defaults for model calls."""
        saved = self.get_langchain_settings()

        def seconds(name: str, field: str, default: float, env_key: str, allow_zero: bool = False) -> float:
            value = saved.get(name)
            if value is None:
                env_raw = os.environ.get(env_key)
                if env_raw is not None and env_raw.strip():
                    try:
                        value = _validate_langchain_seconds(
                            env_raw, field=field, allow_zero=allow_zero
                        )
                    except SettingsError:
                        value = None
            return float(default if value is None else value)

        stream_chunk_timeout = seconds(
            "stream_chunk_timeout",
            "Stream chunk timeout",
            DEFAULT_LANGCHAIN_STREAM_CHUNK_TIMEOUT,
            LANGCHAIN_STREAM_CHUNK_TIMEOUT_ENV,
            allow_zero=True,
        )
        timeout = seconds(
            "timeout",
            "Request timeout",
            DEFAULT_LANGCHAIN_TIMEOUT,
            LANGCHAIN_TIMEOUT_ENV,
        )

        max_retries = saved.get("max_retries")
        if max_retries is None:
            env_raw = os.environ.get(LANGCHAIN_MAX_RETRIES_ENV)
            if env_raw is not None and env_raw.strip():
                try:
                    max_retries = _validate_int_limit(
                        env_raw,
                        field="LangChain max retries",
                        minimum=0,
                        maximum=MAX_LANGCHAIN_RETRIES,
                    )
                except SettingsError:
                    max_retries = None
        if max_retries is None:
            max_retries = DEFAULT_LANGCHAIN_MAX_RETRIES

        stream_usage = saved.get("stream_usage")
        if stream_usage is None:
            env_raw = os.environ.get(LANGCHAIN_STREAM_USAGE_ENV)
            parsed_usage = _parse_env_bool(env_raw) if env_raw else None
            stream_usage = DEFAULT_LANGCHAIN_STREAM_USAGE if parsed_usage is None else parsed_usage
        return {
            "stream_chunk_timeout": stream_chunk_timeout,
            "timeout": timeout,
            "max_retries": int(max_retries),
            "stream_usage": bool(stream_usage),
        }

    def resolve_model_config(
        self,
        *,
        provider_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ModelConfig:
        row = self._provider_row(provider_id)
        base_url = os.environ.get("CCWERNER_BASE_URL") or str(row["base_url"])
        model_value = os.environ.get("CCWERNER_MODEL") or (
            str(model).strip() if model else str(row["default_model"])
        )
        env_key = os.environ.get("CCWERNER_API_KEY")
        if env_key:
            api_key, source = env_key, "env"
        else:
            api_key = self._keyring_get(str(row["api_key_ref"]))
            source = "keyring" if api_key else "none"
        effort = str(reasoning_effort or "").strip().lower()
        if effort not in REASONING_EFFORTS or effort == "default":
            effort = None
        return ModelConfig(
            base_url=base_url,
            model=model_value,
            api_key=api_key,
            api_key_source=source,
            temperature=float(row["temperature"]),
            supports_vision=bool(row["supports_vision"]),
            provider_id=str(row["id"]),
            reasoning_effort=effort,
            max_output_tokens=int(row["max_output_tokens"]),
            max_context_tokens=int(row["max_context_tokens"]),
        )

    def resolve_model_limits(
        self,
        *,
        provider_id: str | None = None,
    ) -> tuple[int, int]:
        row = self._provider_row(provider_id)
        return int(row["max_output_tokens"]), int(row["max_context_tokens"])

    def get_model_config(self) -> ModelConfig:
        return self.resolve_model_config()

    def public_view(self) -> dict[str, Any]:
        config = self.get_model_config()
        providers = self.list_providers()
        return {
            "base_url": config.base_url,
            "model": config.model,
            "temperature": config.temperature,
            "api_key_present": bool(config.api_key),
            "api_key_source": config.api_key_source,
            "env_override": self._default_env_override(),
            "provider_id": config.provider_id,
            "supports_vision": config.supports_vision,
            "max_output_tokens": config.max_output_tokens,
            "max_context_tokens": config.max_context_tokens,
            "providers": providers,
            "default_provider_id": self.store.get_setting(DEFAULT_PROVIDER_KEY),
            "default_workspace": self.get_default_workspace(),
            "show_reasoning": self.store.get_setting(SHOW_REASONING_KEY, "1") != "0",
            "langchain": self.get_langchain_settings(),
            "reasoning_effort_options": list(REASONING_EFFORTS),
        }

    def update(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
        max_context_tokens: int | None = None,
        api_key: str | None = None,
        default_workspace: str | None = None,
        show_reasoning: bool | None = None,
        langchain: Any = None,
    ) -> dict[str, Any]:
        default = self._provider_row()
        if (
            base_url is not None
            or model is not None
            or temperature is not None
            or max_output_tokens is not None
            or max_context_tokens is not None
            or api_key is not None
        ):
            self.update_provider(
                str(default["id"]),
                base_url=base_url,
                model=model,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                max_context_tokens=max_context_tokens,
                api_key=api_key,
            )
        if default_workspace is not None:
            self.set_default_workspace(default_workspace)
        if show_reasoning is not None:
            self.store.set_setting(SHOW_REASONING_KEY, "1" if show_reasoning else "0")
        if langchain is not None:
            self.set_langchain_settings(langchain)
        return self.public_view()

    def build_chat_model(
        self,
        *,
        streaming: bool = True,
        provider_id: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ChatOpenAI:
        config = self.resolve_model_config(
            provider_id=provider_id, model=model, reasoning_effort=reasoning_effort
        )
        if not config.api_key:
            raise SettingsError(
                "No API key configured. Add one to a model provider or set CCWERNER_API_KEY."
            )
        budget = config.token_budget
        langchain = self.resolve_langchain_settings()
        return CCWernerChatOpenAI(
            model=config.model,
            base_url=config.base_url,
            api_key=SecretStr(config.api_key),
            temperature=config.temperature,
            max_completion_tokens=config.max_output_tokens,
            profile={
                "max_input_tokens": budget.input_token_budget,
                "max_output_tokens": config.max_output_tokens,
            },
            streaming=streaming,
            use_responses_api=False,
            max_retries=langchain["max_retries"],
            timeout=langchain["timeout"],
            stream_chunk_timeout=langchain["stream_chunk_timeout"],
            stream_usage=langchain["stream_usage"],
            reasoning_effort=config.reasoning_effort,
        )
