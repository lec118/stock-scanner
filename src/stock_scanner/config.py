from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 on the VPS
    tomllib = None


def _scalar(value: str) -> Any:
    value = value.strip()
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    try:
        return float(value) if any(char in value for char in ".eE") else int(value)
    except ValueError:
        return value


def _load_simple_toml(text: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    section: dict[str, Any] = result
    for line_number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if not name or "." in name:
                raise ValueError(f"unsupported TOML section at line {line_number}")
            section = result.setdefault(name, {})
            continue
        if "=" not in line:
            raise ValueError(f"invalid TOML line {line_number}")
        key, value = line.split("=", 1)
        section[key.strip()] = _scalar(value)
    return result


def load_settings(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    if tomllib is not None:
        with target.open("rb") as handle:
            return tomllib.load(handle)
    return _load_simple_toml(target.read_text(encoding="utf-8"))


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def load_env_file(path: str | Path = ".env") -> None:
    target = Path(path)
    if not target.exists():
        return
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
