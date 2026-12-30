# Bind Ghillie's chart and asynchronous database to Khufu

Status: Approved for draft implementation of Khufu 4.2.1.

## Purpose and conformance basis

Khufu must discover Ghillie and render its chart with an existing application
Secret. A missing database setting leaves only health routes available. Use
Khufu design sections 6.2 and 12.2, roadmap 4.2.1 and terms of reference at
`bf4d5c3`, with discovery from leynos/khufu PR 94 at
`b4c5f4a362432c412d511a04492a9ff02e419c3c`. Phase 3 remains outstanding. This
prepares a source witness. It grants no release or deployment authority.

## Context and orientation

Start from Ghillie PR 271 at `ec7c37bbeec55225e38c402eeb047c3377d38024`. Its
Dockerfile builds from the root. The users' guide specifies SQLAlchemy with
asyncpg. The local Helm fixture enables catch-all ingress. Use a dedicated
local values file for this contract. The previous runtime build plan covers the
image, with no comparable budget history for consumer contracts.

## Constraints

Keep credentials out of the contract. Declare the nested Secret name and the
database environment variable, never a concrete connection string. Leave driver
installation to 4.2.2 and domain execution to 4.2.3. Preserve the existing
preview workflow and shared schema.

## Tolerances (exception triggers)

Use `git diff --numstat ec7c37bb` after staging. Exclude ExecPlans. Allow 180
net code lines for Helm tests and controls, 70 net configuration lines for the
TOML and YAML inputs combined and 50 net documentation lines for the guide,
including room for diagnostic checks. Stop on schema expansion, new
dependencies or a category overrun.

## Risks

A misspelt Helm binding silently renders without the Secret. A working health
probe can conceal missing report routes. Verify rendered structure and reserve
full smoke claims for a real operation.

## Verification plan

M1 covers discovery and chart wiring. Write a test in
`tests/helm/test_khufu_contract.py` first. Run
`uv run --locked pytest tests/helm/test_khufu_contract.py -q`. Observe failure
without the contract. Add `.khufu.toml` and local values, then repeat.

The behavioural example for M1 uses pytest and Helm.

```gherkin
Feature: Bind the local application Secret
  Scenario: Render an isolated deployment
    Given a contract and an existing Secret name
    When Helm renders the chart with the declared bindings
    Then the application imports that Secret and uses the local image
    And no Ingress is rendered
  Scenario: Ignore a misplaced binding
    Given a root-level Secret override
    When Helm renders the chart
    Then the application does not import the supplied Secret
```

The invariant is that the declared paths select the intended container, image
and Secret. Assert a non-empty deployment, exact references and pull policy.
Helm's values precedence and Kubernetes environment import semantics are
external assumptions. Exercise the real renderer and change only the Secret
path as a negative control. This finite configuration needs no solver. Repeat
the installed discovery probe from Khufu's 1.5.1 ExecPlan using this checkout
and the candidate above. Require the exact database key, asyncpg codec and
health paths. This cannot prove a live database connection.

Run the following sequentially from the Ghillie root. Require zero exits.

```sh
for gate in fmt check-fmt typecheck lint test markdownlint nixie helm-lint
do
    PYTEST_XDIST_AUTO_NUM_WORKERS=1 make "$gate" || exit 1
done
git diff --check ec7c37bb
```

Review the resulting diff against the design and repeat failing gates after
repair. The tests create no cluster resources. Revert the contract commit to
withdraw discovery if the consumer cannot be supported.

## Progress

- [x] 2026-12-30 12:04 UTC. Confirmed image base and reviewed schema choices.
- [ ] M1. Demonstrate discovery, render both controls and run gates.

## Surprises & discoveries

The local preview fixture names a fixed Secret. Reusing it could mask an
ignored override.

## Decision log

Following review, require the rendered Never policy and absence of Ingress.
Keep the wrong-path control specific to Helm's response to unknown keys.

## Outcomes & retrospective

Awaiting the implementation and candidate evidence.

### Revision of 30 December 2026

The approved fixture from Khufu PR 94 already declares a required
`deterministic-report` job. Retain that requirement and change only the values
path. The default uv interpreter selected a free-threaded Python 3.15 build.
While its dependencies queued, the predecessor's locked CPython 3.14.7
environment ran the test function directly with the checkout root. It failed
with FileNotFoundError before the contract, then passed both real Helm renders
with the contract.

The isolated Python 3.14 installation from the PR 94 Git archive used wheel
SHA-256 `becd10512f8444779bcb6edbcb36f734cc32ed24c650e67da594e3736c4e5d5c`.
Discovery verified the imported module originated in the environment, the
nested Secret, key, codec, health routes and required functional check. The
platform and runtime obligations remain open.

The initial uv run failed before tests because the PyO3 version in Granian does
not support Python 3.15. Use `UV_PYTHON=3.14` for every uv and Make command.
The failure is independent of the missing-file control above.
