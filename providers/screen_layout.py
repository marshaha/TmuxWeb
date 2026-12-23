"""Evidence that a terminal adapter can observe before any input is permitted."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Layout:
    title: str
    labels: list[str]
    selected: int
    checked: list[bool] | None
    locked: list[int]
    context: object
    guard_row: int
    pattern: str
    anchor_rows: list[int]
    descriptions: list[str]
    summary: str = ""
    caret_bound: bool = False
    blocking_reason: str = ""
    # Enter on the focused row answers the prompt, so Chat may offer to submit it.
    confirmable: bool = False
    # Index of a trailing Submit/Next row that a multi-select answer is confirmed on.
    submit: int | None = None
    command_revision: str = ""
