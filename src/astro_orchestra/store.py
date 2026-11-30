"""Whitelisted, SHA-256 etag-guarded atomic YAML persistence for paper_spec/*.yaml."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from .schemas import SPEC_KEYS, SPEC_MODELS


class StoreError(Exception):
    """Base error for paper_spec storage operations."""


class UnknownSpecError(StoreError):
    """Raised when requesting a spec key outside the canonical whitelist."""


class EtagConflictError(StoreError):
    """Raised when disk file etag does not match expected_etag."""

    def __init__(self, key: str, expected: str, actual: str) -> None:
        super().__init__(
            f"Conflict saving '{key}.yaml': expected etag {expected[:12]}, found {actual[:12]} on disk."
        )
        self.key = key
        self.expected = expected
        self.actual = actual


class SpecValidationError(StoreError):
    """Raised when YAML syntax or Pydantic validation fails."""


def compute_etag(raw_bytes: bytes) -> str:
    """Return SHA-256 hex digest of raw file bytes."""
    return hashlib.sha256(raw_bytes).hexdigest()


def resolve_spec_path(repo_path: str | Path, key: str) -> Path:
    """Resolve whitelisted paper_spec/<key>.yaml path with traversal protection."""
    if key not in SPEC_MODELS:
        raise UnknownSpecError(f"Unknown spec key '{key}'. Allowed: {', '.join(SPEC_KEYS)}")
    root = Path(repo_path).expanduser().resolve()
    spec_dir = root / "paper_spec"
    target = (spec_dir / f"{key}.yaml").resolve()
    if target.parent != spec_dir:
        raise UnknownSpecError(f"Invalid spec path for key '{key}'")
    return target


def _extract_leading_comments(raw_text: str) -> str:
    """Capture leading # comment lines (and trailing blank line if present) for preservation."""
    lines = raw_text.splitlines(keepends=True)
    header: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            header.append(line)
        elif stripped == "" and header:
            header.append(line)
            break
        else:
            break
    return "".join(header)


def validate_spec_dict(key: str, data: dict[str, Any]) -> BaseModel:
    """Validate dictionary against the Pydantic v2 model for `key`."""
    if key not in SPEC_MODELS:
        raise UnknownSpecError(f"Unknown spec key '{key}'")
    model_cls = SPEC_MODELS[key]
    try:
        return model_cls.model_validate(data)
    except ValidationError as exc:
        raise SpecValidationError(f"Validation failed for '{key}.yaml':\n{exc}") from exc


def validate_raw_yaml(key: str, raw_yaml: str) -> tuple[BaseModel, dict[str, Any]]:
    """Parse raw YAML text and validate against Pydantic v2 schema."""
    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise SpecValidationError(f"YAML syntax error in '{key}.yaml': {exc}") from exc
    if not isinstance(loaded, dict):
        raise SpecValidationError(f"'{key}.yaml' must deserialize to a YAML mapping/object.")
    model = validate_spec_dict(key, loaded)
    return model, loaded


def load_spec(repo_path: str | Path, key: str) -> tuple[BaseModel, str, str]:
    """Load and validate paper_spec/<key>.yaml, returning (model, raw_text, etag)."""
    path = resolve_spec_path(repo_path, key)
    if not path.is_file():
        raise FileNotFoundError(f"Missing spec file: {path}")
    raw_bytes = path.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    model, _ = validate_raw_yaml(key, raw_text)
    return model, raw_text, compute_etag(raw_bytes)


def load_all_specs(
    repo_path: str | Path,
) -> tuple[dict[str, BaseModel], dict[str, str], dict[str, str]]:
    """Load all 6 canonical paper_spec/*.yaml files."""
    models: dict[str, BaseModel] = {}
    raws: dict[str, str] = {}
    etags: dict[str, str] = {}
    for key in SPEC_KEYS:
        model, raw_text, etag = load_spec(repo_path, key)
        models[key] = model
        raws[key] = raw_text
        etags[key] = etag
    return models, raws, etags


def atomic_write_text(target: Path, content: str) -> None:
    """Write content atomically via <target>.tmp.<pid> -> os.replace()."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.tmp.{os.getpid()}"
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def save_spec(
    repo_path: str | Path,
    key: str,
    payload: str | dict[str, Any] | BaseModel,
    expected_etag: str | None = None,
) -> tuple[BaseModel, str, str]:
    """Validate and atomically persist paper_spec/<key>.yaml with optional etag check."""
    path = resolve_spec_path(repo_path, key)

    if expected_etag is not None:
        if path.is_file():
            current_etag = compute_etag(path.read_bytes())
        else:
            current_etag = compute_etag(b"")
        if current_etag != expected_etag:
            raise EtagConflictError(key, expected_etag, current_etag)

    existing_header = ""
    if path.is_file():
        existing_header = _extract_leading_comments(path.read_text(encoding="utf-8"))

    if isinstance(payload, str):
        model, _ = validate_raw_yaml(key, payload)
        out_text = payload if payload.endswith("\n") else payload + "\n"
    else:
        if isinstance(payload, BaseModel):
            raw_dict = payload.model_dump(mode="python")
            model = validate_spec_dict(key, raw_dict)
        elif isinstance(payload, dict):
            model = validate_spec_dict(key, payload)
            raw_dict = payload
        else:
            raise SpecValidationError(f"Unsupported payload type: {type(payload).__name__}")
        dumped = yaml.safe_dump(
            raw_dict,
            sort_keys=False,
            allow_unicode=True,
            width=110,
            default_flow_style=False,
        )
        out_text = f"{existing_header}{dumped}" if existing_header else dumped

    atomic_write_text(path, out_text)
    new_bytes = path.read_bytes()
    return model, out_text, compute_etag(new_bytes)
