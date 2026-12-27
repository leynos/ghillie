"""Protect Ghillie's locked build and clean image boundary.

These recipe checks complement the rootless build and installed package
probe documented in the developer guide.
"""

import re
import shlex
from pathlib import Path

import pytest

_RECIPE = (Path(__file__).parents[1] / "Dockerfile").read_text(encoding="utf-8")


def _check_stages(recipe: str) -> None:
    """Check the ordered dependency inputs and runtime hand-off."""
    lines = recipe.replace("\\\n", " ").splitlines()
    steps = [shlex.split(line) for line in lines if line and not line.startswith("#")]
    bases = [step[1] for step in steps if step[0] == "FROM"]
    assert re.fullmatch(r"python:3\.14-slim@sha256:[a-f0-9]{64}", bases[0]), (
        "Pin the Python image"
    )
    assert bases[-1] == bases[0], "Keep the same Python ABI across stages"
    boundary = max(i for i, step in enumerate(steps) if step[0] == "FROM")
    _check_builder(steps[:boundary])
    _check_runtime(steps[boundary:])


def _check_builder(builder: list[list[str]]) -> None:
    """Require the lock and Git before the sole production install."""
    syncs = [step for step in builder if step[:3] == ["RUN", "uv", "sync"]]
    assert len(syncs) == 1, "Install dependencies once in the builder"
    assert set(syncs[0][3:]) == {"--locked", "--no-editable", "--no-dev"}, (
        "Install the locked production environment"
    )
    inputs = builder[: builder.index(syncs[0])]
    assert any(step[0] == "COPY" and "uv.lock" in step for step in inputs), (
        "Copy the lock before installation"
    )
    assert any(step[0] == "RUN" and "git" in step for step in inputs), (
        "Git must be available before resolving the locked revision"
    )


def _check_runtime(runtime: list[list[str]]) -> None:
    """Keep the installed environment intact and the runtime free of installers."""
    copies = [step for step in runtime if step[:2] == ["COPY", "--from=build"]]
    assert copies == [["COPY", "--from=build", "/app/.venv", "/app/.venv"]], (
        "Transfer only the installed virtual environment without relocation"
    )
    assert all(step[1] == "useradd" for step in runtime if step[0] == "RUN"), (
        "The runtime must not install dependencies"
    )


def test_runtime_image_installation() -> None:
    """The VCS requirement must be resolved before crossing the stage boundary."""
    _check_stages(_RECIPE)


@pytest.mark.parametrize(
    ("before", "after", "diagnostic"),
    [
        ("python:3.14-slim@", "python:3.14-slim-", "Pin the Python image"),
        ("RUN uv sync", "RUN uv sync\nRUN uv sync", "Install dependencies once"),
        ("--locked", "", "locked production"),
        ("uv.lock", "", "Copy the lock"),
        (" git ", " ", "Git must"),
        ("/app/.venv /app/.venv", "/app/.venv /other", "without relocation"),
        ("USER ghillie", "RUN pip install ghillie\nUSER ghillie", "must not install"),
    ],
)
def test_runtime_image_regression(before: str, after: str, diagnostic: str) -> None:
    """Each regression must trip its own guard."""
    with pytest.raises(AssertionError, match=diagnostic):
        _check_stages(_RECIPE.replace(before, after))
