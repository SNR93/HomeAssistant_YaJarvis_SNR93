"""Проверки общего JSON WebSocket контракта."""

from __future__ import annotations

import json
from typing import Any

from .const import MAX_MESSAGE_BYTES, MAX_TEXT_CHARS, PROTOCOL_VERSION


def decode_frame(raw: str) -> dict[str, Any]:
    if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise ValueError("frame exceeds size limit")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("v") != PROTOCOL_VERSION:
        raise ValueError("unsupported protocol envelope")
    if value.get("type") not in {"request", "response"}:
        raise ValueError("invalid frame type")
    if not isinstance(value.get("id"), str) or not value["id"] or len(value["id"]) > 128:
        raise ValueError("invalid request id")
    return value


def validate_text(text: Any) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")
    if len(text) > MAX_TEXT_CHARS or len(text.encode("utf-8")) > 8192:
        raise ValueError("text exceeds size limit")
    return text
