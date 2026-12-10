"""Organization settings (README.md, "Configure your organization").

Atlas reads deployment-specific values (the organization's name, support email, public URL, Google Cloud
project and the workspaces allowed to use the Meta system-user token) from a JSON file: ATLAS_ORGANIZATION_FILE
if it is set, else organization.json at the repository root. organization.example.json documents every key.
Without a file every value is neutral: no organization name, no support email and no system-user workspaces.
Environment variables that already configure a value (PUBLIC_APP_ORIGIN, META_SYSTEM_USER_WORKSPACE_IDS,
ATLAS_WORKSPACE_NAME) still take precedence where the code reads them.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent


@lru_cache(maxsize=4)
def _load(source: str | None) -> dict:
    if not source:
        return {}
    data = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{source} must contain a JSON object")
    return data


def source() -> Path | None:
    named = os.environ.get("ATLAS_ORGANIZATION_FILE")
    if named is not None:
        return Path(named) if named else None
    candidate = ROOT / "organization.json"
    return candidate if candidate.is_file() else None


def load() -> dict:
    path = source()
    return _load(str(path) if path else None)


def lookup(key: str, default=None):
    """The value at a dotted key, or default when it is missing or empty."""
    node = load()
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return default if node in (None, "", []) else node


def text(key: str, default: str = "") -> str:
    value = lookup(key)
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    return default if value is None else str(value)


def organization_name() -> str:
    return text("organizationName")


def support_email() -> str:
    return text("supportEmail")


def brand() -> str:
    """The product name shown in page titles: "Atlas by <organization>", or "Atlas"."""
    name = organization_name()
    return f"Atlas by {name}" if name else "Atlas"
