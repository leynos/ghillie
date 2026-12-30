# Verify a real report operation in the packaged Ghillie server

Status: Approved draft for Khufu 4.2.3.

## Purpose and conformance basis

Prove that a healthy image can serve the report operation required by the 4.2.1
contract. Follow Khufu roadmap 4.2.3, design sections 6.2 and 12.2 and terms of
reference at `bf4d5c3`. Use the 4.2.2 driver branch at 3240140a and
leynos/khufu PR 94 at `b4c5f4a362432c412d511a04492a9ff02e419c3c`. This witness
qualifies the runtime image. The separate CNPG-backed kind run depends on the
phase 3 platform.

## Context and orientation

The BDD steps in `tests/features/steps/test_on_demand_report_steps.py` create
an event with `tests/helpers/event_builders.py` and use the packaged writer,
transformer and mock model. They exercise an in-process application. The image
gate in `tests/e2e/runtime_image.py` runs the real entrypoint and readiness
check. Extend that gate with the application operation. The earlier 2.3.1 plan
covers simulator isolation, with no comparable budget for this additional
packaged scenario.

## Constraints

Keep networking disabled, use only container loopback and an ephemeral SQLite
file for each run. Keep development imports outside the image. Preserve
existing health and packaging tests and remove only owned resources.

## Tolerances (exception triggers)

Measure `git diff --numstat 3240140a` after staging, excluding ExecPlans. Allow
220 net code lines for a probe, integration and controls, zero configuration
changes and 50 net documentation lines for two guides. Stop if production
semantics or image dependencies must change.

## Risks

A no-content result or stale fixture can mask failure. Seed one fresh event
inside the reporting window. Assert an actual transformation and report
identity. Bound the HTTP transfer and reject malformed success responses.

## Verification plan

M1 extends the operator gate. Match the behaviour of the existing
`tests/features/on_demand_report.feature` in the built image. The following
scenarios run through the explicit pytest operator test.

```gherkin
Feature: Distinguish report generation from health
  Scenario: Generate a report in a packaged server
    Given an isolated application with a recent commit and mock backend
    When the client requests a report for acme/widgets
    Then the server returns a report for acme/widgets from the mock model
  Scenario: Reject a healthy server without report routes
    Given an isolated healthy server without a database
    When the client requests the same report
    Then the route returns 404 and full validation fails
```

First run the report probe against the health-only server and observe a
specific refusal. Keep that control. Start a separate container from the same
image with the documented database bootstrap and mock backend. Use the packaged
writer and transformer, then request the report through HTTP. Require status
200, the exact repository, expected model and non-empty identifier. Exercise
malformed replies in ordinary pytest. Assume Podman isolates the file systems
and the packaged mock backend is deterministic. The test crosses a real process
boundary and needs no solver.

From the checkout set the private cache variable as in the developers' guide.
Run the operator gate and the repository checks in order.

```sh
export UV_PYTHON=3.14
uv run --offline --locked --no-sync pytest -q -m e2e tests/e2e/runtime_image.py
for gate in fmt check-fmt typecheck lint test markdownlint nixie helm-lint
do
    PYTEST_XDIST_AUTO_NUM_WORKERS=1 make "$gate" || exit 1
done
git diff --check 3240140a
```

Require zero exits and inspect cleanup. If interrupted, verify container and
tag identities before removing only resources from this run. Revert the test
and guide commit to withdraw the witness.

## Progress

- [x] 2026-12-30 12:16 UTC. Reviewed the isolation and report obligations.
- [ ] M1. Demonstrate both profiles and validate the resulting candidate.

## Surprises & discoveries

The existing simulator checks cover the OpenAI client only.

## Decision log

Following independent review, require a transformed event inside the active
window and exact response metadata. Keep application-owned SQLite smoke
separate from the CNPG and asyncpg integration matrix.

## Outcomes & retrospective

Awaiting the image evidence.

Revision 3 addresses file safety review. Reject unsafe final directories and
non-regular existing destinations. Pin the directory by descriptor. A rename
may replace the directory entry selected by the user, including a link
introduced after validation, but must never write through that link. Exercise
final path replacement under the pinned parent. An adversary with the same
account can modify private files independently of this operation.

Revision 4. CodeGraph located the profile adapter through its composition root.
Extract its existing directory traversal and atomic publication logic into
khufu/adapters/private_files.py, preserving profile semantics and the same
typed refusal categories. Parameterize the target name and staging prefix.
Repeat all profile tests alongside report exports. Use the existing diagnostic
serializer in future log and feedback work.

### Revision of 30 December 2026

The original health-only image
`3e11037a2815dbc331b7c37ed8a919856177ba176a9bf4db84b73faefe5cc38a` passed
readiness and failed the new report assertion with 404 instead of 200. The
isolated event writer initially lacked the Report relationship. A separate
in-memory run reproduced that mapper error. Importing the gold model in the
isolated process registers the relationship before ingestion.

Run the new metadata controls with the existing three behavioural scenarios.

```sh
uv run --locked pytest -q tests/test_runtime_report.py tests/features/steps/test_on_demand_report_steps.py
```

All ten passed. The rootless image test passed in 46.10 seconds against
`337aabc778f1b962c0bff95a1064286e4045bfb7ac4bcd2da1fb97592516282a`. The two
independent default entrypoints returned 200 and 404 respectively for the
report request. Podman removed both containers and the image. The test
exercised the actual mock backend and SQLite bootstrap. CNPG integration
remains outstanding. The ordinary repository gates follow.

After splitting the report identifier assertions for Ruff, the same operator
gate passed in 38.03 seconds against the formatted test and image
`7b6a445eaf0634d019b97b91683f93d366dca432ad977cc59e77540813e1adcb`. Podman
confirmed image removal. The full gate sequence restarts here.
