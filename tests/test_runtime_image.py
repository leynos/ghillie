"""Protect Ghillie's locked build and clean image boundary.

These recipe checks complement the rootless build and installed package
probe documented in the developer guide.
"""

import re
import shlex
from importlib.metadata import requires
from pathlib import Path

import pytest
from packaging.requirements import Requirement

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
    for stage in (steps[:boundary], steps[boundary:]):
        assert [step for step in stage if step[0] == "WORKDIR"] == [
            ["WORKDIR", "/app"]
        ], "Use /app for build and runtime"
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
    assert ["COPY", "pyproject.toml", "uv.lock", "README.md", "./"] in inputs, (
        "Copy the lock before installation"
    )
    _check_native_tools(inputs)


def _check_rust_image(inputs: list[list[str]]) -> None:
    """Require an immutable builder image for the Rust toolchain."""
    images = [step for step in inputs if step[0] == "FROM"]
    assert images[1][2:] == ["AS", "rust-tools"], "Name the Rust stage"
    assert re.fullmatch(
        r"docker\.io/library/rust:1\.93\.1-slim-trixie@sha256:[a-f0-9]{64}",
        images[1][1],
    ), "Pin the Rust source image"


def _check_native_tools(inputs: list[list[str]]) -> None:
    """Check that the pinned source build has the native tools it needs."""
    _check_rust_image(inputs)
    stages = [i for i, step in enumerate(inputs) if step[0] == "FROM"]
    assert len(stages) == 3, "Inherit Git from build-tools"
    tools = inputs[: stages[1]]
    assert tools[0][2:] == ["AS", "build-tools"], "Name the Git stage"
    build = inputs[stages[2] :]
    assert build[0] == ["FROM", "build-tools", "AS", "build"], "Inherit Git"
    (install,) = [step for step in tools if step[0] == "RUN"]
    assert install[-4:] == ["pip", "install", "--no-cache-dir", "uv==0.13.2"], "Pin uv"
    packages = dict(word.split("=", 1) for word in install if "=" in word)
    for package in ("git", "build-essential", "perl"):
        assert packages.get(package), f"Missing pinned build package {package}"
    _check_install_environment(build)


def _check_install_environment(build: list[list[str]]) -> None:
    """Check compiler selection and immediate pre-install probes."""
    for tool in ("cargo", "rustup"):
        directory = f"/usr/local/{tool}"
        assert ["COPY", "--from=rust-tools", directory, directory] in build, (
            f"Missing builder {tool}"
        )
    (env,) = [step for step in build if step[0] == "ENV"]
    assert "RUSTUP_TOOLCHAIN=1.93.1" in env, "Select pinned Rust"
    probe = build[-1]
    assert probe[:6] == ["RUN", "git", "--version", "&&", "cargo", "--version"], (
        "Probe Git and Cargo before installing"
    )
    assert probe[6:10] == ["&&", "test", "-x", "$(rustup which rustc)"], "Probe rustc"
    assert probe[10:] == ["&&", "perl", "-MFindBin", "-e", "1"], "Probe Perl"


def _check_runtime(runtime: list[list[str]]) -> None:
    """Keep the installed environment intact and the runtime free of installers."""
    paths = [
        step for step in runtime if step[:1] == ["ENV"] and step[1].startswith("PATH=")
    ]
    assert paths == [["ENV", "PATH=/app/.venv/bin:$PATH"]], (
        "Prioritize the installed environment"
    )
    copies = [step for step in runtime if step[0] in {"COPY", "ADD"}]
    assert copies == [
        ["COPY", "--from=build", "/app/.venv", "/app/.venv"],
        [
            "COPY",
            "--chmod=755",
            "docker/entrypoint.sh",
            "/usr/local/bin/ghillie-entrypoint",
        ],
    ], "Transfer only the installed virtual environment without relocation"
    assert all(step[1] == "useradd" for step in runtime if step[0] == "RUN"), (
        "The runtime must not install dependencies"
    )


def test_runtime_image_recipe() -> None:
    """The VCS requirement must be resolved before crossing the stage boundary."""
    _check_stages(_RECIPE)


@pytest.mark.parametrize(
    ("before", "after", "diagnostic"),
    [
        ("python:3.14-slim@", "python:3.14-slim-", "Pin the Python image"),
        ("FROM build-tools AS build", "FROM python:3.14 AS build", "Inherit Git"),
        ("RUSTUP_TOOLCHAIN=1.93.1", "", "Select pinned Rust"),
        ("uv==0.13.2", "uv", "Pin uv"),
        ('test -x "$(rustup which rustc)" && ', "", "Probe rustc"),
        (" && perl -MFindBin -e 1", "", "Probe Perl"),
        ("RUN uv sync", "RUN uv sync\nRUN uv sync", "Install dependencies once"),
        ("--locked", "", "locked production"),
        ('ENV PATH="/app/.venv/bin:$PATH"', "", "Prioritize the installed environment"),
        ("WORKDIR /app\nCOPY", "WORKDIR /elsewhere\nCOPY", "Use /app"),
        ("WORKDIR /app\nRUN", "WORKDIR /elsewhere\nRUN", "Use /app"),
        ("uv.lock", "", "Copy the lock"),
        ("git=", "other=", "Missing pinned build package git"),
        ("rust:1.93.1-", "rust:latest-", "Pin the Rust source image"),
        ("--from=rust-tools", "--from=missing", "Missing builder cargo"),
        ("git --version", "echo --version", "Probe Git and Cargo"),
        (
            "USER ghillie",
            "COPY --from=build-tools /usr/bin/git /usr/bin/git\nUSER ghillie",
            "without relocation",
        ),
        ("/app/.venv /app/.venv", "/app/.venv /other", "without relocation"),
        ("USER ghillie", "RUN pip install ghillie\nUSER ghillie", "must not install"),
    ],
)
def test_runtime_image_regression(before: str, after: str, diagnostic: str) -> None:
    """Each regression must trip its own guard."""
    changed = _RECIPE.replace(before, after)
    assert changed != _RECIPE, f"Missing mutation input for {diagnostic}"
    with pytest.raises(AssertionError, match=re.escape(diagnostic)):
        _check_stages(changed)


def test_runtime_driver_dependency() -> None:
    """A driver installed only by development extras cannot serve reports."""
    requirements = [Requirement(item) for item in requires("ghillie") or ()]
    assert any(
        item.name == "asyncpg" and item.marker is None for item in requirements
    ), "Missing direct asyncpg runtime dependency"
