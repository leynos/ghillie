# Repair the Ghillie simulator witness for Khufu 2.3.1

The seven local gates passed on tree `109d7c05` with 1,759 tests, nine skips,
two warnings and twelve snapshots. Only plan formatting differed at `40f6e060`.
Hosted run 52523683799 passed 1,754 tests with fourteen skips, including the
five simulator cases. At that commit the required local VidaiMock run passed
all five cases. JUnit recorded zero errors, failures or skips.

The first full run and an isolated estate CLI property check exceeded the
Hypothesis input-generation health threshold. A cold Unicode cache reproduced
the timing failure three times. With only Unicode data cached, the same seed
passed 100 examples. The complete estate CLI module passed all 18 cases and the
full rerun passed without changing the health checks.

With `VIDAIMOCK_REQUIRED=1`, SQLite and strict asyncio mode, the fixture,
OpenAI simulator and report feature suites passed all 20 tests without skips.
In isolated copies, each of five mutations failed its intended case. Always
rejecting the configured response, ignoring HTTP status and ignoring a changed
model each failed one provider check. Killing immediately failed the normal
exit check. Omitting the fallback kill timed out on the child that ignored
SIGTERM. The fixture checks the actual exit signal before emergency cleanup.

Following review 6543902859, three module docstrings now describe the fixture,
strict asyncio checks and feature binding. Against `81dd0fb7`, the syntax trees
match after excluding the module docstrings. All bytes after those docstrings
also match. The required strict-mode run again passed all 20 tests with zero
skips, failures or errors in JUnit. The changes use 131 of 150 additional
Python lines since `96fc46bc` and 206 net Python lines against `61efa55b`.

## Purpose and observable outcome

Repair the existing Ghillie OpenAI-compatible simulator witness so it uses
VidaiMock 0.5.0's supported isolated provider format and runs under pytest's
strict asyncio mode. Ordinary tests may retain the intentional skip when the
optional simulator is absent. A dedicated installed-simulator gate must fail if
VidaiMock is missing, its configured provider is not selected, or a test is
skipped. Existing report-domain behaviour remains unchanged.

The outcome is observable when the exact simulator candidate runs all five
existing integration cases without skips, the configured `on_track` response
reaches `OpenAIStatusModel`, and a deliberately misconfigured provider fails
the required gate. This supplies a continuous Ghillie witness for Khufu 2.3.1
PR 77 (`d90ec59`) against Ghillie #271 (`fcd348b`). It does not complete Khufu
adoption, installed-image acceptance, or live report smoke evidence.

## Conformance basis

Use the Ghillie #271 source candidate at `fcd348b` and Khufu 2.3.1 #77 at
`d90ec59` as comparison revisions. Preserve the existing report contract in
`tests/integration/test_openai_vidaimock.py` and the existing BDD report
features. Preserve the shared Khufu engine; do not add a Ghillie-specific Khufu
orchestration path.

CodeGraph inspection identifies `vidaimock_server` and
`openai_config_for_vidaimock` in `tests/integration/conftest.py`, plus
`TestOpenAIStatusModelWithVidaiMock` in
`tests/integration/test_openai_vidaimock.py`. The server fixture currently
skips when the binary is absent or its probe sees a generic default response.
The async `model` fixture uses `pytest.fixture`; the five async test methods
carry `pytest.mark.asyncio`. Recheck these details against the exact integrated
candidate before implementation.

The leased `gh-report-fcd348b` receipt records VidaiMock 0.5.0 ignoring the
attempted `--response-file` override, causing its generic response to produce
five skips. With strict asyncio mode, four async fixture errors and one pass
were observed. A scratch-only provider translation then ran the combined
existing suite with 21 test IDs and no skips. The scratch translation and
asyncio auto mode are evidence for the defect, not repository changes.

## Constraints and non-goals

Limit the correction to test support and tests. Use an isolated provider
fixture and explicit async fixture/test decorators. Do not change global pytest
asyncio mode, application runtime code, driver dependencies, production
provider behaviour, deployment configuration, or the existing report scenarios.
Do not assume a VidaiMock option: use the installed 0.5.0 provider contract
confirmed from its supported help or fixture format. Bind the server to
loopback and keep provider files in a private temporary path.

Preserve the optional-tool contract. An ordinary local test run may skip when
VidaiMock is intentionally absent. The dedicated simulator gate sets a
required-tool mode, so a missing binary or misconfigured provider is a test
failure and any skip fails that gate. No live OpenAI API, production database,
real Khufu installation, container, or cluster is part of this test.

## Tolerances

Limit the correction to five non-plan files and 300 net Python/test lines, with
zero dependency, configuration, application-runtime, or product-document
changes. The ExecPlan is excluded from all source and change-size limits. A
separate provider package, dependency, global asyncio setting, new report
scenario, or broader simulator abstraction exceeds scope and requires lead
review. Count against the exact #271 candidate before implementation.

## Risks and rollback

The provider fixture could accept VidaiMock's generic response. Validate a
distinctive field already in the existing configured JSON and assert the
existing `ReportStatus.ON_TRACK`, highlights, next steps, summary and endpoint
checks. Do not add a report-domain scenario.

The ordinary optional-tool skip can mask failure in continuous evidence.
Exercise both modes: ordinary mode without the binary preserves the skip;
required-tool mode without it fails. Keep the required mode in the dedicated
simulator command so unrelated tests do not require VidaiMock.

Rollback is limited to reverting the test fixture and async markers. The
application and report persistence are untouched, so no database or runtime
recovery is required. If the supported 0.5.0 provider format cannot be used,
preserve the lease evidence and stop for review; do not silently skip the
dedicated gate.

## Plan of work

### M1. Reproduce the harness failures

Add or adjust the smallest tests to reproduce both defects before changing the
fixture. Under strict asyncio mode, show the current async fixture setup does
not execute cleanly. In required-tool mode, show generic or unavailable
provider configuration cannot count as a successful simulator run. Keep the
existing five test assertions and report semantics intact.

Acceptance: each red test fails for the corresponding fixture or asyncio
reason; no production module is changed.

### M2. Correct isolated provider setup and asyncio declarations

Use an isolated provider fixture built from the existing configured response
and the supported VidaiMock 0.5.0 format. Do not rely on the unsupported
`--response-file` assumption. Apply explicit async pytest decorators to the
async model fixture and async test cases that need them; leave global pytest
configuration unchanged. Keep subprocess startup, loopback binding, readiness
deadline, and teardown bounded. Preserve the normal optional-binary skip, but
make required-tool mode fail for an absent binary or invalid provider.

Acceptance: strict-mode execution reaches all existing assertions; `on_track`,
response fields, and endpoint checks pass without skips. A provider-specific
assertion proves the configured response, not the generic fallback, was served.

### M3. Prove rejection controls and run repository gates

Run the focused suite first. In isolated test copies, force the generic default
response and make the required gate unable to find its simulator. Both controls
must fail for their intended reasons. Restore the candidate and prove ordinary
optional-tool mode still skips only when VidaiMock is absent.

Acceptance: all five existing simulator tests pass under strict asyncio mode;
the required gate reports five passed and zero skipped; each negative control
fails; the optional-tool case retains its intentional skip.

## Verification plan

The principal invariant is that the simulator witness cannot pass when it uses
the generic response or lacks its required binary. Verify the configured
provider path and both negative controls; ordinary pytest exit status is
insufficient because skips normally exit successfully. The strict-mode
invariant is that each async fixture/test has an explicit declaration and runs
without changing global mode. Use the strict override as a verification
command, and remove one local decorator in a negative control to establish that
the check detects the defect.

These are finite integration contracts, not formal-proof obligations. No domain
invariant or concurrency protocol is introduced. VidaiMock 0.5.0's provider
format and pytest-asyncio strict-mode behaviour are external assumptions.
Exercise the repository-owned fixture against the installed simulator and
record exact version and executable SHA-256. No live external API is called.

Existing BDD report scenarios remain the application-behaviour witness. Do not
add a BDD feature: this corrects test infrastructure only and does not add a
report scenario.

## Exact commands

Run commands sequentially in the Ghillie worktree. The focused command
explicitly checks strict asyncio mode:

```sh
uv run --locked pytest -q -o asyncio_mode=strict \
  tests/integration/test_openai_vidaimock.py
```

Run the required gate with the recorded VidaiMock 0.5.0 executable available on
`PATH`. The fixture's required-tool mode must fail if the executable is missing
or its provider is misconfigured. Parse JUnit output after the run so the
command also fails on any skip and requires exactly five test cases:

```sh
set -eu -o pipefail
export GHILLIE_TEST_DB=sqlite
report="$(mktemp /tmp/ghillie-vidaimock-XXXXXX.xml)"
trap 'unlink "$report"' EXIT
VIDAIMOCK_REQUIRED=1 uv run --locked pytest -q -o asyncio_mode=strict \
  --junitxml="$report" tests/integration/test_openai_vidaimock.py
uv run --locked python - "$report" <<'PY'
import sys
import xml.etree.ElementTree as ET

cases = ET.parse(sys.argv[1]).findall(".//testcase")
if len(cases) != 5 or any(case.find("skipped") is not None for case in cases):
    raise SystemExit("Expected five simulator cases and no skips")
PY
```

For the optional-tool control, use a `PATH` that excludes VidaiMock:

```sh
uv_path="$(command -v uv)"
uv_dir="${uv_path%/*}"
env PATH="$uv_dir:/usr/bin:/bin" uv run --locked pytest -q -rs \
  tests/integration/test_openai_vidaimock.py
```

The expected ordinary-mode result is the existing intentional skip. The
required-mode result must be a non-zero failure, never a successful run with
skips. If the minimal `PATH` also hides `uv`, preserve the repository's `uv`
path while excluding only VidaiMock and record the exact command.

After focused and negative-control evidence, run gates in order:

```sh
make fmt
make check-fmt
make typecheck
make lint
make test PYTEST_XDIST_WORKERS=1
make markdownlint
make nixie
```

No repository gate is replaced by the simulator witness. This planning task
does not run gates.

## Evidence and completion record

Record exact Ghillie and Khufu candidate SHAs, VidaiMock version and executable
SHA-256, provider-fixture digest, focused command and counts, strict-mode
outcome, negative-control failures, optional-tool skip result, and each gate
outcome. The current lease receipt records VidaiMock 0.5.0, executable SHA-256
`80660060e4e6669b53bc0640876ac64d4a4847629d9f03f16774b5d1d484c24d`, and the
prior scratch-only witness of 21 test IDs with no skips after provider
translation. These are comparison evidence, not acceptance for this plan's
implementation or a later candidate.

## Decision log

1. Keep VidaiMock optional for ordinary local test runs, while making the
   dedicated simulator gate require it and reject skips.
2. Keep the fix in test fixtures and explicit async declarations. The
   observed failure is a simulator/test-harness mismatch, not a Ghillie
   runtime-driver or report-domain defect.

## Revision note

Initial planning checkpoint for the VidaiMock 0.5.0 provider and strict asyncio
witness defect. It does not change application behaviour or the existing report
scenario set.

## Review amendments

The independent repair starts on Ghillie main
`61efa55b8efe6e12ea5c4b3a0b49d8f3c787ba59`. The two existing simulator files
match the original witness. Record the current Khufu image candidate
`6eecf6025eb0183ded9fca90f6e90cb370275320` separately from the original source
witness. Neither application runtime depends on this test change.

Require an exact, distinctive configured response field in the parsed result
and prove the configured endpoint served the request. A generic successful
reply cannot satisfy the test. The five async methods already have markers.
Repair only the async fixture declaration. Remove its decorator in a private
copy and require the strict JUnit gate to fail. The focused command without
JUnit is diagnostic only. An installed but invalid simulator must fail even in
ordinary mode. Bound readiness and teardown. Check that the owned child has
exited after normal operation, startup failure and probe failure.

## Focused implementation evidence

The implementation follows planning commit
`848ea4dc140dffc8588a922ccee2c67383f9a7c1` on the main revision above. The
staged Python changes produced tree `363c079b665bbd17a0d62f221d9ba623ea0060d7`
before documentation updates. Both original simulator files matched Ghillie
`fcd348bb52c7dd934aeca7973ce43e4a443657ae`. The current Khufu comparison remains
`6eecf6025eb0183ded9fca90f6e90cb370275320`. Four non-plan files changed,
including one developer guide, with 62 net Python lines. No product or runtime
configuration changed.

Before correction, required mode skipped five cases. A generic JSON assistant
message passed the old probe and failed the new rejection test. Translating
only the old response into an isolated provider exposed four strict fixture
errors and one passing test. The five existing async test markers remain. Only
the async fixture needed `pytest_asyncio.fixture`.

VidaiMock 0.5.0 matched the executable digest above. The provider file SHA-256
is `7f04711d0179c3ed5dbfdbcc62b73c263d2572d79ab400721a6ac5b57a1a8d76`. The
session starts one worker with an isolated provider directory and checks the
entire response before yielding the endpoint. The parsed summary must match the
exact configured sentence.

Run the required gate above with CPython 3.14.7, `UV_OFFLINE=1`,
`UV_PYTHON=3.14` and a private `UV_PROJECT_ENVIRONMENT`. The initial run and
repeat passed five cases without skips. The combined command passed 25 cases,
including four fixture checks and the 16 unchanged report and status cases.

```sh
GHILLIE_TEST_DB=sqlite uv run --locked pytest -q -o asyncio_mode=strict \
  tests/integration/test_openai_vidaimock.py tests/integration/test_vidaimock_fixture.py \
  tests/features/steps/test_reporting_workflow_steps.py tests/features/steps/test_on_demand_report_steps.py \
  tests/features/steps/test_status_model_steps.py tests/unit/test_reporting_run_for_repository.py --tb=short
```

In a private export from `git checkout-index`, repeat the gate after each
single change and restore the corresponding file before the next change.

- Remove `--isolated` and the `--config-dir` option and value. Ordinary and
  required runs both failed all five setups on the generic provider.
- Replace `@pytest_asyncio.fixture` with `@pytest.fixture`. Strict mode failed
  four setups and passed the independent endpoint case.
- Use `PATH="$HOME/.local/bin:/usr/bin:/bin"` to hide the simulator. Required
  mode failed all five setups. Ordinary mode skipped five as intended.
- Mark the round-trip method skipped. Pytest passed four and skipped one.
  The JUnit check then exited 1.
- Change the configured summary from healthy to modified development activity.
  The endpoint case failed and four others passed.
- The fixture tests held a real sleeping child and checked its exit before
  fallback cleanup after normal use, a startup timeout and a rejected probe.

Focused Ruff formatting, Ruff lint, ty and CodeScene delta passed. The
simulator and SQLite checks do not qualify the installed driver, a deployed
report operation or any Khufu release. The lead retains the full gates and
publication steps.

### Timeout assertion correction

Full verification of the simulator witness exposed an unrelated slow first
Hypothesis draw under concurrent load and a deterministic failure in the
timeout scenario. The estate key property passed 100 examples under one worker.
Keep all health checks enabled. The timeout case still failed under one worker
because it expected the substring `timeout` in the message
`OpenAI API request timed out`. The client factory test passed.

The lead approves correcting that scenario alongside the simulator witness.
Keep the client behaviour unchanged. Require the exact message, HTTPX timeout
cause and POST to the chat completion path. Exercise a connection failure and
an unrelated client error in isolated copies. Both must fail the repaired
assertion. Re-run the focused scenarios and full gates with one worker. This
scenario injects a transport exception before network access. Record it
separately from actual simulator traffic.

The timeout amendment adds one step file to the original four-file allowance.
The five non-plan files now total 69 net Python lines. The original assertion
failed on tree `47a292b3` even with one worker. After the amendment on tree
`1239a368`, the corrected step checks the exception chain, POST method, exact
simulator URL and client message. Three independent changes to the transport or
request in a private export each failed the intended assertion.

- Raising `httpx.ConnectError` failed the cause check.
- Raising an unrelated API error chained from the same HTTPX timeout failed
  the message check.
- Sending the request to `/v1/other` failed the URL check.

After restoring the export, this focused run passed ten cases without skips,
including five simulator cases and 100 examples within the estate property. The
Gherkin dependency emitted one deprecation warning. Focused Ruff format, Ruff
lint and ty passed.

```sh
GHILLIE_TEST_DB=sqlite PYTEST_XDIST_AUTO_NUM_WORKERS=1 python -m pytest -n auto \
  -o asyncio_mode=strict --hypothesis-show-statistics -v --tb=short \
  tests/features/steps/test_llm_integration_steps.py \
  tests/unit/cli/test_estate_import_commands.py::test_property_the_cli_accepts_exactly_the_service_keys \
  tests/unit/status/test_openai_errors.py::TestOpenAIAPIError::test_timeout_factory \
  tests/integration/test_openai_vidaimock.py
```

Use `PYTEST_XDIST_AUTO_NUM_WORKERS=1 make test` for the full rerun. The focused
run confirmed that xdist created one worker with this environment.

### Full local qualification on 29 December 2026

All seven local gates passed on tree `531c4445`. With
`PYTEST_XDIST_AUTO_NUM_WORKERS=1 make test`, 1751 tests passed and nine
skipped. All five simulator tests ran and passed. Twelve snapshots passed. Two
warnings came from the Gherkin parser. No health check was disabled. This
branch uses Ghillie main `61efa55b`. The current Khufu image candidate is
`e22770b` in leynos/khufu#77. The separate image recipe candidate remains
`fcd348b` in leynos/ghillie#271. This simulator result does not qualify its
packaged database driver or establish a real application deployment.

### Hosted verification on 29 December 2026

At `1b02d69fb438041f3a9b41fe678dba480f9ab1aa`, GitHub Actions run 52491199032
and the hosted CodeScene check passed. The ordinary hosted run skipped the five
simulator cases and three language model feature scenarios. Its green result
cannot qualify the simulator. The required local run above exercised all five
cases. The only difference between the local qualification tree and that commit
was this plan.

Assessment 8181382694 confirmed the fixture and timeout assertions by
inspection. Continuous hosted simulator coverage remains open. Any hosted job
would need a pinned simulator installation and the required gate above.

### Review follow-up for 6543902859

The lead approved up to 150 additional net Python lines within the four test
modules and existing five-file limit. Exercise both missing-binary policies
without starting a child. Verify that a failed graceful shutdown forces a kill
and a second bounded wait, and that an exited child cannot lend credibility to
a successful probe. Retain all exact timeout and summary assertions. Check each
new control by removing the corresponding guard in an isolated export.

The repair adds 83 net Python lines against `96fc46bc` across four existing
test files. HTTP method and status comparisons use standard library enums.
Assertion messages identify the expected response, endpoint and child state.
Three module docstrings now describe the provider and feature boundaries.

On CPython 3.14, the required simulator command above passed five cases and the
JUnit check confirmed zero skips, failures or errors. The following selection
passed 27 cases with one Gherkin deprecation warning.

```sh
GHILLIE_TEST_DB=sqlite VIDAIMOCK_REQUIRED=1 uv run --locked pytest -q -o asyncio_mode=strict \
  tests/integration/test_vidaimock_fixture.py tests/features/steps/test_llm_integration_steps.py \
  tests/features/steps/test_reporting_workflow_steps.py tests/features/steps/test_on_demand_report_steps.py \
  tests/features/steps/test_status_model_steps.py tests/unit/test_reporting_run_for_repository.py --tb=short
```

In a separate export run the eight fixture tests after each single change to
`tests/integration/conftest.py`. Forcing optional behaviour failed the required
case. Forcing required behaviour failed the optional case. The tests catch both
pytest outcomes before checking their types so a regression cannot skip the
assertion. Removing the exited-child check failed two cases. Removing the
forced kill or the second wait separately failed the shutdown case. Scoped
Ruff, ty and CodeScene checks passed.
