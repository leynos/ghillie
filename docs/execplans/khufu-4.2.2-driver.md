# Package the asynchronous PostgreSQL driver in Ghillie

Status: Approved for draft delivery of Khufu 4.2.2.

## Purpose and conformance basis

Ghillie's chart can supply a PostgreSQL connection while its runtime cannot
load the driver. Require the built image to construct the same asynchronous
SQLAlchemy engine that consumes the 4.2.1 binding. Follow Khufu design sections
6.2 and 12.2, roadmap 4.2.2 and terms of reference at `bf4d5c3`. Khufu PR 94 at
`b4c5f4a362432c412d511a04492a9ff02e419c3c` recognizes `postgresql-asyncpg-uri`.
Phase 3 and the full 4.2.1 integration are pending.

## Context and orientation

Use Ghillie branch `khufu-4.2.2-driver` from contract commit e3fb6d2d. The
Dockerfile copies a locked production environment. The project's
`pyproject.toml` declares asyncpg in the development group. Its presence in
local tests hides a missing production dependency. The 2.3.1 image plan
supplies an operator probe and a prepared offline cache procedure. It covers a
much larger change and offers no comparable tolerance history.

## Constraints

Keep the same driver version bounds. No new toolchain, credentials, connections
or host fallbacks. Preserve the existing readiness and image cleanup checks. Do
not equate driver loading with report behaviour.

## Tolerances (exception triggers)

Use `git diff --numstat e3fb6d2d` after staging, excluding ExecPlans. Allow 80
net code lines for image and metadata probes, 25 net configuration lines across
the manifest and lock, and 40 net documentation lines for the guides. These
include room for diagnostics. Stop for unexpected dependency changes or a
category overrun.

## Risks

A cached layer or development dependency could hide the missing driver. Run the
probe with the packaged interpreter in isolated mode and inspect the module
origin. Require the exact built distribution to name the driver.

## Verification plan

M1 tests the contract between installed distribution metadata and runtime
imports. Use the existing operator path in `tests/e2e/runtime_image.py`. Add an
ordinary metadata assertion in `tests/test_runtime_image.py`. The behavioural
specification runs through pytest and Podman.

```gherkin
Feature: Load the declared asynchronous database driver
  Scenario: Run the packaged interpreter
    Given the locked production image without development packages
    When SQLAlchemy constructs an asynchronous PostgreSQL engine
    Then the driver is asyncpg inside the runtime environment
  Scenario: Leave the driver in the development group
    Given the previous production image
    When the interpreter loads the same driver
    Then the import fails before any network connection
```

Use the developers' guide to prepare a disposable private wheel cache without
Maturin in `GHILLIE_IMAGE_UV_CACHE`. Run from the checkout.

```sh
export UV_PYTHON=3.14
uv run --locked pytest -q tests/test_runtime_image.py
uv run --offline --locked --no-sync pytest -q -m e2e tests/e2e/runtime_image.py
```

Observe failures specifically for absent driver metadata and module. Move
asyncpg into runtime dependencies and run `uv lock`. Inspect the lock diff,
refresh the private cache for the new dependency and repeat. Require the
engine's dialect, driver name and asynchronous flag, then dispose without
connecting. Assume SQLAlchemy constructs lazily and the rootless runtime
isolates host packages. This real integration tests the finite packaging
boundary. A solver would add no coverage.

```sh
for gate in fmt check-fmt typecheck lint test markdownlint nixie helm-lint
do
    PYTEST_XDIST_AUTO_NUM_WORKERS=1 make "$gate" || exit 1
done
git diff --check e3fb6d2d
```

Require zero exits, inspect the image and container cleanup and confirm the
runtime tool exclusions still hold. Revert the manifest, lock and tests
together for rollback. On interruption inspect the specific test tag and
container identities before removing only resources created by that run.

## Progress

- [x] 2026-12-30 12:14 UTC. Reviewed production packaging boundary.
- [ ] M1. Demonstrate red and green image outcomes and run repository gates.

## Surprises & discoveries

The development group also installs asyncpg transitively through py-pglite.

## Decision log

Independent review required a runtime origin check in addition to distribution
metadata. Use the real image with no network to avoid host contamination.

## Outcomes & retrospective

Awaiting the image controls. Live database and report evidence stay separate.

### Revision of 30 December 2026

Before promotion the metadata test failed while 20 recipe checks passed. The
original production image
`4e3704bf78d432e30f5ad7f0578082b047914db28990aeeadd2cc3b89e97f9f5` returned 42,
reserved for ModuleNotFoundError naming asyncpg. The lock diff only moves the
dependency and its unchanged bounds.

After promotion all 21 cases passed. The isolated Podman operator test passed
without skips in 45.78 seconds using image
`f21e491edc2c71c97105d8250472cdf204d4b155bea0b06085f32b8ce3fe4741`. Podman
recorded both image removals. The warm cache used the locked FemtoLogging wheel
with SHA-256
`6d4cac119a07111d7c2918a9a3a8d7747338bd5b91e1d1798cac4b400eacb3aa`. The engine
loaded asyncpg 0.31.0. No database connection was attempted. Repository gates
remain outstanding.
