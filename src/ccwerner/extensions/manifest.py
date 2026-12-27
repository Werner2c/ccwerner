from __future__ import annotations

import re
from enum import Enum
from pathlib import PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from jsonschema import Draft202012Validator, SchemaError
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ccwerner import __version__
from ccwerner.extensions.errors import ManifestError

EXTENSION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
SEMVER_RE = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
ENTRYPOINT_RE = re.compile(r"^([A-Za-z0-9_./-]+\.py):([A-Za-z_][A-Za-z0-9_]*)$")

PermissionId = Literal["fs.read", "fs.write", "net.http", "shell.exec", "gpu.comfyui"]
CAPABILITY_IDS: tuple[str, ...] = (
    "fs.read",
    "fs.write",
    "net.http",
    "shell.exec",
    "gpu.comfyui",
)
PERMISSION_RISK: dict[str, str] = {
    "fs.read": "low",
    "fs.write": "medium",
    "net.http": "medium",
    "shell.exec": "high",
    "gpu.comfyui": "medium",
}
WORKSPACE_SCOPES = {"fs.read", "fs.write", "shell.exec", "gpu.comfyui"}


class ExtensionType(str, Enum):
    skill = "skill"
    plugin = "plugin"


def normalize_origin(url: str) -> str:
    """Return the normalized URL origin; raises ValueError for non-origin URLs."""
    try:
        parts = urlsplit(url)
    except ValueError as exc:  # pragma: no cover - urlsplit rarely raises
        raise ValueError(f"Invalid URL: {url!r}") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"URL must use http(s) and include a host: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL credentials are not allowed")
    if parts.path not in ("",) or parts.query or parts.fragment:
        raise ValueError(f"Scope must be a bare origin, for example https://api.example.com: {url!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL: {url!r}") from exc
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    origin = f"{parts.scheme}://{host}"
    if port is not None:
        origin += f":{port}"
    return origin


def validate_relative_path(value: str, *, suffix: str | None = None) -> str:
    if not value or "\\" in value or "\x00" in value:
        raise ValueError(f"Unsafe relative path: {value!r}")
    p = PurePosixPath(value)
    if p.is_absolute() or any(part in ("..", ".") for part in p.parts) or not p.parts:
        raise ValueError(f"Unsafe relative path: {value!r}")
    if ":" in p.parts[0]:
        raise ValueError(f"Unsafe relative path: {value!r}")
    if suffix and p.suffix.lower() != suffix:
        raise ValueError(f"Path must end with {suffix}: {value!r}")
    return p.as_posix()


class PermissionDecl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: PermissionId
    scope: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=3, max_length=300)

    @model_validator(mode="after")
    def _check_scope(self) -> "PermissionDecl":
        if self.id in WORKSPACE_SCOPES:
            if self.scope != "workspace":
                raise ValueError(f"{self.id} scope must be 'workspace'")
        else:
            try:
                normalized = normalize_origin(self.scope)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            if normalized != self.scope:
                raise ValueError(f"net.http scope must be normalized as {normalized}")
        return self

    @property
    def risk(self) -> str:
        return PERMISSION_RISK[self.id]


class ExtensionCompatibility(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ccwerner: str = ">=0.1.0"

    @field_validator("ccwerner")
    @classmethod
    def _check_specifier(cls, value: str) -> str:
        try:
            SpecifierSet(value)
        except InvalidSpecifier as exc:
            raise ValueError(f"Invalid version specifier: {value!r}") from exc
        return value


class ExtensionDependencies(BaseModel):
    model_config = ConfigDict(extra="forbid")

    python: list[str] = Field(default_factory=list)

    @field_validator("python")
    @classmethod
    def _check_requirements(cls, value: list[str]) -> list[str]:
        for item in value:
            try:
                Requirement(item)
            except InvalidRequirement as exc:
                raise ValueError(f"Invalid Python requirement: {item!r}") from exc
        return value


def _default_parameters() -> dict[str, Any]:
    return {"type": "object", "properties": {}, "additionalProperties": False}


class ToolDecl(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = Field(min_length=3, max_length=500)
    entrypoint: str
    parameters: dict[str, Any] = Field(default_factory=_default_parameters)

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not TOOL_NAME_RE.match(value):
            raise ValueError("Tool name must match ^[a-z][a-z0-9_]{1,63}$")
        return value

    @field_validator("entrypoint")
    @classmethod
    def _check_entrypoint(cls, value: str) -> str:
        match = ENTRYPOINT_RE.match(value)
        if not match:
            raise ValueError("Entrypoint must look like tools/example.py:function")
        validate_relative_path(match.group(1), suffix=".py")
        return value

    @field_validator("parameters")
    @classmethod
    def _check_parameters(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(value, dict) or value.get("type") != "object":
            raise ValueError("Tool parameters must be a JSON Schema object with type: object")
        try:
            Draft202012Validator.check_schema(value)
        except SchemaError as exc:
            raise ValueError(f"Invalid JSON Schema: {exc.message}") from exc
        return value


class ExtensionManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    id: str
    name: str = Field(min_length=1, max_length=80)
    version: str
    description: str = Field(default="", max_length=500)
    type: ExtensionType
    compat: ExtensionCompatibility = Field(default_factory=ExtensionCompatibility)
    permissions: list[PermissionDecl] = Field(default_factory=list)
    dependencies: ExtensionDependencies = Field(default_factory=ExtensionDependencies)
    tools: list[ToolDecl] = Field(default_factory=list)
    skill: str | None = None
    tests: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not EXTENSION_ID_RE.match(value):
            raise ValueError("Extension id must be 2-64 lowercase letters, digits or hyphens")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        if not SEMVER_RE.match(value):
            raise ValueError("Version must be semantic version MAJOR.MINOR.PATCH")
        try:
            Version(value)
        except InvalidVersion as exc:
            raise ValueError(f"Invalid semantic version: {value!r}") from exc
        return value

    @field_validator("skill")
    @classmethod
    def _check_skill_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_relative_path(value, suffix=".md")

    @field_validator("tests")
    @classmethod
    def _check_test_paths(cls, value: list[str]) -> list[str]:
        return [validate_relative_path(item, suffix=".json") for item in value]

    @model_validator(mode="after")
    def _check_shape(self) -> "ExtensionManifest":
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("Tool names must be unique")
        for tool in self.tools:
            if len(f"{self.id}__{tool.name}") > 64:
                raise ValueError(
                    "Tool name is too long once namespaced by the extension id; "
                    "the combined '<id>__<tool>' name must be at most 64 characters"
                )
        perms = [(p.id, p.scope) for p in self.permissions]
        if len(perms) != len(set(perms)):
            raise ValueError("Permission declarations must be unique by (id, scope)")
        if self.type is ExtensionType.skill:
            if not self.skill:
                raise ValueError("A skill extension requires 'skill'")
            if self.tools:
                raise ValueError("A skill extension must not declare tools")
            if self.permissions:
                raise ValueError("A skill extension must not declare permissions")
            if self.dependencies.python:
                raise ValueError("A skill extension must not declare Python dependencies")
        else:
            if not self.tools:
                raise ValueError("A plugin extension requires at least one tool")
        return self

    @property
    def risk_by_permission(self) -> dict[str, str]:
        return {p.id: p.risk for p in self.permissions}

    def compatible_with_current(self) -> bool:
        return Version(__version__) in SpecifierSet(self.compat.ccwerner)


def parse_manifest(data: Any) -> ExtensionManifest:
    try:
        return ExtensionManifest.model_validate(data)
    except ValidationError as exc:
        raise ManifestError(_format_validation_error(exc)) from exc


def load_manifest_text(text: str) -> ExtensionManifest:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestError(f"manifest.yaml is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("manifest.yaml must contain a mapping at the top level")
    return parse_manifest(data)


def _format_validation_error(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "Invalid manifest: " + "; ".join(parts)
