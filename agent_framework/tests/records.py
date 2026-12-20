"""Test helper: store records (``core/records.py``) as the documents they stand for."""

from typing import Any

from pydantic import BaseModel

from agent_framework.core.records import dump


def plain(value: Any) -> Any:
    """``value`` with every record model (also in a list) dumped to its document."""
    if isinstance(value, BaseModel):
        return dump(value)
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value
