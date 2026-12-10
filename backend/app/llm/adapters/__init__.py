"""Wire-protocol adapters. `for_kind` picks the module for an endpoint."""

from __future__ import annotations

from types import ModuleType

from app.llm.adapters import anthropic, openai_compat


def for_kind(kind: str) -> ModuleType:
    if kind == "anthropic":
        return anthropic
    if kind in ("openai", "azure"):
        return openai_compat
    raise ValueError(f"Unknown provider kind: {kind}")
