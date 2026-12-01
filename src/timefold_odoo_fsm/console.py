"""Terminal output helpers. Color is used only on a terminal."""

from __future__ import annotations

import os
import sys

_COLOR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

_CODES = {"green": 32, "yellow": 33, "red": 31, "gray": 90, "bold": 1, "cyan": 36}

_MARKS = {"ok": ("green", "ok  "), "warn": ("yellow", "warn"), "fail": ("red", "FAIL")}


def paint(text: str, style: str) -> str:
    if not _COLOR or style not in _CODES:
        return text
    return f"\033[{_CODES[style]}m{text}\033[0m"


def heading(text: str) -> None:
    print()
    print(paint(text, "bold"))


def mark(status: str) -> str:
    style, label = _MARKS.get(status, ("gray", status))
    return paint(f"[{label}]", style)


def check_line(status: str, name: str, detail: str) -> None:
    print(f"  {mark(status)} {name:<22} {detail}")


def advice(text: str) -> None:
    for line in text.splitlines():
        print(paint(f"         {line}", "gray"))


def error(text: str) -> None:
    print(paint("Error: ", "red") + text, file=sys.stderr)
