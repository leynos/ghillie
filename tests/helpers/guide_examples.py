"""Read labelled examples from one migrated section of the published guide.

Tests and scenarios consume the actual fence text. Other sections can adopt
this check as their examples acquire stable identifiers.
"""

from __future__ import annotations

import re
import typing as typ
from pathlib import Path

import pytest

if typ.TYPE_CHECKING:
    import collections.abc as cabc


def examples(section: str) -> dict[str, str]:
    """Require one unique identifier immediately before each fenced example."""
    document = Path("docs/users-guide.md").read_text(encoding="utf-8")
    body = document.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
    lines = iter(body.splitlines())
    result: dict[str, str] = {}
    previous = ""
    for line in lines:
        if line.startswith("```"):
            marker = re.fullmatch(r"<!-- tested-example: ([a-z0-9-]+) -->", previous)
            assert marker, "each fence needs a tested-example marker"
            key = marker[1]
            assert key not in result, f"duplicate example {key}"
            result[key] = _read_fence(lines, key)
        previous = line
    return result


def _read_fence(lines: cabc.Iterator[str], key: str) -> str:
    """Consume exactly one example and reject a missing closing fence."""
    content = []
    for part in lines:
        if part == "```":
            return "\n".join(content)
        content.append(part)
    pytest.fail(f"unclosed example {key}")
