from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex}"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        return default


_MESSAGE_SPLIT = re.compile(r"\n{1,2}(?=\[\[)")
_MESSAGE_HEAD = re.compile(r"^\[\[([^\]\n]+)\]\]\s*:\s*(.*)$", re.DOTALL)


def parse_generated_messages(text: str, fallback_speaker: str) -> list[tuple[str, str]]:
    """Turn raw Perchance output into ``(speaker, content)`` pairs."""
    if not text:
        return []
    cleaned = text.replace("\r\n", "\n").strip()
    result: list[tuple[str, str]] = []
    for block in _MESSAGE_SPLIT.split(cleaned):
        block = block.strip()
        if not block:
            continue
        match = _MESSAGE_HEAD.match(block)
        if match:
            speaker, content = match.group(1).strip(), match.group(2)
        else:
            speaker, content = fallback_speaker, block
        content = content.strip()
        if content:
            result.append((speaker, content))
    return result


def keyword_hit(keys: list[str], haystack: str) -> bool:
    """Case-insensitive substring match for lorebook triggers."""
    lowered = haystack.lower()
    return any(key and key.lower() in lowered for key in keys)


def parse_generate_stream(raw: str) -> tuple[str, dict[str, Any]]:
    """Decode Perchance's line-based generation stream into text and final data.

    The browser client parses the same ``t:`` and ``data:`` lines while the
    response is streaming; this helper is useful for tests and callers that
    captured a raw stream.
    """
    parts: list[str] = []
    final: dict[str, Any] = {}
    for line in raw.replace("\r\n", "\n").split("\n"):
        if line.startswith("t:"):
            try:
                chunk = json.loads(line[2:])
            except (ValueError, TypeError):
                continue
            if isinstance(chunk, dict):
                chunk = chunk.get("text", "")
            if isinstance(chunk, str) and chunk:
                parts.append(chunk)
        elif line.startswith("data:"):
            try:
                parsed = json.loads(line[5:])
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict):
                final = parsed
    return "".join(parts), final


def approx_tokens(text: str) -> int:
    return max(1, round(len(text) / 3.9))
