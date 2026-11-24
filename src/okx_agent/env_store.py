"""Safe .env file persistence and secret masking utilities."""

from __future__ import annotations

import os
import re
from pathlib import Path

ENV_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=")


def mask_secret(value: str) -> str:
    """Return a masked preview of a secret without exposing raw credentials."""
    clean = (value or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "•" * len(clean)
    return f"{clean[:4]}••••{clean[-4:]}"


def _format_env_value(value: str) -> str:
    if value == "":
        return ""
    if any(ch in value for ch in (" ", "#", '"', "'", "\n", "\r")):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "")
        return f'"{escaped}"'
    return value


def write_env_updates(env_path: Path, updates: dict[str, str]) -> None:
    """Update or append key=value entries in .env while preserving comments and order."""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    remaining = dict(updates)
    new_lines: list[str] = []
    for line in lines:
        m = ENV_KEY_RE.match(line.strip())
        if m and m.group(1) in remaining:
            key = m.group(1)
            new_lines.append(f"{key}={_format_env_value(remaining.pop(key))}")
        else:
            new_lines.append(line)

    if remaining:
        if new_lines and new_lines[-1].strip() != "":
            new_lines.append("")
        for key, val in remaining.items():
            new_lines.append(f"{key}={_format_env_value(val)}")

    content = "\n".join(new_lines) + "\n"
    env_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass
