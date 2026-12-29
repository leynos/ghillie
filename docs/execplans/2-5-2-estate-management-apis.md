# Add estate-management APIs and CLI commands

This ExecPlan (execution plan) is a living document. The sections `Constraints`,
`Tolerances`, `Risks`, `Progress`, `Surprises & Discoveries`, `Decision Log`,
`Outcomes & Retrospective`, `Conformance basis`, and `Verification plan` must
be kept up to date as work proceeds.

Status: COMPLETE (2026-11-21)

Follow-up #219 settles D27 with OpenTelemetry and an environment-configured
OTLP HTTP collector. It adds metrics and spans alongside the existing D21 and
D31 records. Earlier deferrals below describe the original delivery.

Follow-up #233 revises EP-M2 and EP-M3 after #217. The HTTP adapter now decodes
the YAML off the event loop and records any pre-dispatch failure under D21. The
service receives a validated catalogue and coordinates the `EstateCatalogue` and
`EstateRegistry` ports. The composition root supplies their persistence
adapters. Earlier progress entries describe the original implementation. The
HTTP schema and per-estate locking policy are unchanged.

This plan implements roadmap Task 2.5.2 (tracked on the branch
`2-5-2-estate-management-apis`). It was approved by a human on 2026-11-03 and
implementation began the same day. It has been revised once after an
expert-panel design review; see `Decision log` and the revision note at the end.

## Purpose / big picture

Today an operator who wants Ghillie to watch a set of repositories has to write
Python: they construct a `CatalogueImporter`, call
`RepositoryRegistryService.sync_from_catalogue`, and call `enable_ingestion` or
`disable_ingestion` from a REPL or a script. The packaged `ghillie` CLI has the
right command names (`ghillie estate import`, `sync`, `list`, `repo list`,
`repo set`), but every one of them prints a `not_implemented` placeholder, the
HTTP service exposes no estate endpoints, and nothing outside the test suite
creates the database schema.

After this change an operator can configure an estate end to end with no
Python. They start the service with environment variables only (including an
opt-in schema bootstrap), run `ghillie estate import` to upload a catalogue
file for an estate, `ghillie estate sync` to project the catalogue's
repositories into the operational registry, `ghillie estate repo list` to see
which repositories are registered and whether ingestion is enabled, and
`ghillie estate repo set` to switch ingestion on or off for one repository.
Every command calls a stable HTTP endpoint, and the same endpoints can be
driven with `curl`. An ingestion toggle set by the operator survives later
catalogue imports and registry syncs.

Success is observable when:

1. A service started with `GHILLIE_DATABASE_URL` pointing at an empty
   database, `GHILLIE_DB_BOOTSTRAP=create-all`, `GHILLIE_ALLOW_STUB_BROKER=1`,
   and no other configuration answers `GET /estates` with `200` and an empty
   `items` list.
2. Against that service, the command below exits `0` and reports created
   projects, components, and repositories:

   ```bash
   ghillie --api-base-url http://127.0.0.1:8089 estate import \
     --estate-key demo --catalogue-path examples/wildside-catalogue.yaml \
     --commit-sha abc123
   ```

3. `ghillie estate sync --estate-key demo` exits `0` and reports
   `repositories_created` greater than zero.
4. `ghillie --output json estate repo list --estate-key demo` exits `0` and
   prints a JSON document whose `items` list contains `leynos/wildside` with
   `"ingestion_enabled": true`.
5. `ghillie estate repo set --owner leynos --name wildside --ingestion-disabled`
   exits `0`; a subsequent re-import with a new commit and a re-sync leaves
   `leynos/wildside` disabled and lists it in the sync response's
   `repositories_left_disabled`.
6. Requests for an unknown estate or repository return HTTP `404` with a
   structured error body carrying a stable `code`, and the CLI maps them to
   exit code `3` with `code`, `message`, and `hint` fields.
7. `make check-fmt`, `make typecheck`, `make lint`, `make test`,
   `make markdownlint`, and `make nixie` all pass after each milestone.

## Constraints

- Hexagonal boundaries are enforced by Hecate (`[tool.hecate]` in
  `pyproject.toml`, run by `make check-architecture` inside `make lint`). New
  modules must be assigned to a group explicitly, with narrower prefixes listed
  before generic ones (first-match semantics). Pure policy and port modules
  (`ghillie.registry.policy`, `ghillie.estate.models`, `ghillie.estate.errors`,
  `ghillie.estate.ports`) must be in `domain_ports`, so Hecate enforces their
  purity.
- The driving port owns its error vocabulary. Falcon resources import only
  `ghillie.estate.{ports,models,errors}`; they never import catalogue or
  registry exceptions. `EstateManagementService` translates
  `CatalogueValidationError`, `ghillie.registry.errors.RepositoryNotFoundError`,
  `RegistrySyncError`, and SQLAlchemy errors into `ghillie.estate.errors`.
- The CLI stays a thin HTTP client. After `import ghillie.cli.app`, no module
  under `ghillie.catalogue`, `ghillie.registry`, `ghillie.estate`, or
  `sqlalchemy` may be loaded. Hecate cannot express this (the `inbound_adapter`
  group may import `application`), so a subprocess test enforces it.
- `ghillie/estate/__init__.py` contains only a docstring: a re-exporting
  package initializer would drag the service, the catalogue package, and its
  import-time Dramatiq broker guard into every `ghillie.estate.models` import.
- HTTP paths are those in `docs/mvp-cli-specification.md` (endpoint table):
  `GET /estates`, `POST /estates/{estate_key}/catalogue-import`,
  `POST /estates/{estate_key}/registry-sync`,
  `GET /estates/{estate_key}/repositories`, and
  `PATCH /repositories/{owner}/{name}/ingestion`.
- Existing endpoints keep their paths, statuses, and existing body fields.
  Error bodies may gain the additive `code` field (D7); nothing is removed or
  renamed.
- No new runtime or development dependencies.
- No persisted-schema change: no table, column, index, or constraint is added
  or altered. The repository has no migration framework.
- Red-Green-Refactor for every behavioural change. Red stages use
  `@pytest.mark.xfail(strict=True, raises=AssertionError, reason=...)` (or
  `raises=NotImplementedError` against committed stubs); the green step removes
  the marker. Red test modules must collect cleanly: import new symbols inside
  test bodies or commit signature stubs first.
- Gates run sequentially, never in parallel; long output is captured with
  `tee` under `/tmp`.
- British English with Oxford `-ize` spelling (`make spelling` enforces it).

## Tolerances (exception triggers)

The work is delivered as three stacked pull requests (D19). Tolerances apply
per pull request.

- Scope: more than 35 files touched or more than 2500 net new lines in one
  pull request: stop and escalate.
- Interface: any change that removes or renames an existing HTTP path,
  existing response field, existing CLI verb, or an existing public method of
  `RepositoryRegistryService` or `CatalogueImporter`: stop and escalate. Adding
  keyword-only parameters with defaults is allowed.
- Dependencies: any new third-party package: stop and escalate.
- Persistence: any table, column, index, or constraint change: stop and
  escalate.
- Iterations: a gate still failing after 5 focused fix attempts: stop and
  escalate with the log path.
- Architecture: if Hecate rejects an import the design requires and the only
  fix is a new group or a widened `allowed` list: stop and escalate.
- Runtime: if Granian does not deliver ASGI lifespan events to Falcon's
  `process_startup` (D13), stop and present the fallback options.
- Ambiguity: a third interpretation of any option or policy recorded in
  `Decision log`: stop and present options.

## Risks

- Risk: registry sync overwrites `ingestion_enabled` on every run.
  Severity: high. Likelihood: certain (`ghillie/registry/sync.py`
  `_update_silver_repository`). Mitigation: EP-M1, test-first, in its own pull
  request, before any endpoint exposes toggles.
- Risk: a repository listed in two estates' catalogues, or re-imported under a
  second estate key after a typo, makes sync insert a duplicate Silver row and
  fail with a uniqueness violation for the whole estate. Severity: high.
  Likelihood: medium. Mitigation: EP-M1 loads Silver rows by slug, skips rows
  owned by another estate, and reports them in `repositories_conflicted`.
  Moving a repository between estates, and deleting an estate, remain out of
  scope and are documented as known gaps.
- Risk: importing `ghillie.api.app`, `ghillie.runtime`, `ghillie.catalogue`,
  or `ghillie.reporting` in a process with no Dramatiq broker raises
  `RuntimeError` at import time, so the service crashes in every mode unless
  `GHILLIE_ALLOW_STUB_BROKER=1` is set. Severity: medium. Likelihood: certain.
  Mitigation: out of scope (Task 2.5.5 owns worker-free start-up, D15); the
  users' guide documents the variable; the end-to-end test strips `PYTEST_*`
  variables from the child environment and sets the variable explicitly, so the
  hazard is exercised rather than masked.
- Risk: the Helm chart injects `DATABASE_URL` with a `postgresql://` URL,
  whereas the runtime reads `GHILLIE_DATABASE_URL` and needs an asyncpg URL, so
  a chart deployment starts in health-only mode. Severity: medium. Likelihood:
  certain. Mitigation: handed to Task 2.5.5; the runtime logs its mode and
  registered route families at start-up, and the CLI reports a route-level
  `404` as `endpoint_unavailable` with a health-only-mode hint.
- Risk: a crafted catalogue uses YAML anchors and aliases to expand into a
  huge object graph, and synchronous parsing blocks the event loop. Severity:
  high (unauthenticated by default). Likelihood: low. Mitigation: reject
  documents containing anchors or aliases before composition, cap the body at 1
  MiB, and parse in `asyncio.to_thread`.
- Risk: mutating endpoints are unauthenticated by default and the chart's
  ingress uses a catch-all host. Severity: medium. Likelihood: medium.
  Mitigation: opt-in bearer-token check (D14) when `GHILLIE_API_TOKEN` is set;
  the CLI already sends the header.
- Risk: the 30-second CLI timeout expires while the server completes a large
  import, so the operator sees a failure for a committed change. Severity:
  medium. Likelihood: low. Mitigation: `request_timeout` error code with a hint
  that re-running is safe (imports of a repeated `commit_sha` are skipped; sync
  is idempotent). If sync p95 approaches the timeout, D2's asynchronous path is
  triggered.
- Risk: PostgreSQL rejects over-long `commit_sha` (64) and `estate_name`
  (255) values that SQLite silently accepts. Severity: medium. Likelihood:
  medium. Mitigation: request-struct length constraints returning `400`, and
  error-contract rows run against the py-pglite fixture.
- Risk: Skylos flags new symbols with no production caller at a plateau, or
  msgspec response-struct fields read only by the encoder. Severity: low.
  Likelihood: medium. Mitigation: wire `build_estate_service` into
  `ghillie/api/factory.py` in EP-M2; add reasoned
  `[[tool.skylos.dead_code.entrypoints]]` rules where a finding is a verified
  false positive.
- Risk: database-backed Hypothesis runs breach the 30-second pytest timeout or
  mix event loops. Severity: low. Likelihood: medium. Mitigation: one in-memory
  SQLite engine per state-machine run inside a dedicated `asyncio.Runner`,
  bounded settings, and an explicit module timeout.

## Progress

- [x] (2026-10-16) Renamed branch to `2-5-2-estate-management-apis`.
- [x] (2026-10-16) Reconnaissance of CLI, API, catalogue, registry, and docs
  with a Wyvern agent team.
- [x] (2026-10-16) Spiked Cyclopts 3.24 flag naming:
      `Parameter(name=[…], negative=[…])` yields `--ingestion-enabled/--active`
      and
      `--ingestion-disabled/--inactive` aliases on one `bool | None` parameter,
      and a required `bool` reports `MissingArgumentError` when omitted.
- [x] (2026-10-16) Drafted this ExecPlan.
- [x] (2026-10-16) Expert-panel design review (structure, contracts, failure
  modes, alternatives, verification); verdict "proceed with conditions"; plan
  revised to address every finding (see revision note).
- [x] (2026-10-16) Opened draft pull request leynos/ghillie#200 for plan
  review.
- [x] (2026-11-03) Plan approved by a human; implementation commenced.
- [x] PR-A, EP-M1: sync preserves operator toggles and reports conflicts.
  - [x] (2026-11-03) Red artefacts written: `ghillie/registry/policy.py`
        stub, `SyncResult` fields, `dry_run` stubs, the exhaustive policy
        table, the named examples, and the O1 state machine.
  - [x] (2026-11-03) Red observed after the environment build completed:
        `test_sync_preserves_operator_disable` failed with `assert True is
        False`, `test_sync_keeps_readded_repository_disabled` failed the same
        way, `test_sync_reports_cross_estate_conflict` raised
        `RegistrySyncError`, `test_sync_dry_run_leaves_registry_unchanged`
        raised `NotImplementedError`, and the O1 state machine failed with
        `sqlite3.IntegrityError: UNIQUE constraint failed:
        repositories.github_owner, repositories.github_name` because the old
        loader could not see another estate's row.
  - [x] (2026-11-03) Green: `ghillie.registry.policy` implemented; `sync.py`
        loads estate, unowned, and catalogue-named rows, consults the policy,
        and implements `dry_run` by rolling back an explicit transaction.
  - [x] (2026-11-03) Focused suites green: 42 tests across the policy table,
        named examples, and O1; 60 registry unit tests overall. O1 produced
        all five transitions (adopt, preserve, disable_inactive,
        disable_removed, conflict) in the witness seed.
  - [x] (2026-11-03) CodeRabbit review addressed: a dry run now flushes
        before rolling back so constraints are evaluated, the state machine's
        `toggle` rule takes `enabled` keyword-only, and the policy and ADR
        wording were corrected.
  - [x] (2026-11-03) Full gate suite green sequentially: `check-fmt`,
        `check-architecture`, `typecheck`, `lint` (Hecate and Skylos),
        `test` (1222 passed, 11 skipped), `markdownlint`, `nixie`, and
        `spelling`.
  - [x] (2026-11-05) Hosted CodeScene review of the published PR-A head
        flagged `EstateSyncMachine._apply_transition` (complex method, bumpy
        road) and `import_subset` (complex conditional) in the O1 state
        machine. The transition replay now dispatches to `_replay_conflict`,
        `_replay_unlinked`, and `_replay_removed`, and the import replay moved
        into `_replay_import`; behaviour is unchanged and `cs delta
        origin/main` reports no findings.
  - [x] (2026-11-05) Hosted ExecPlan assessment asked for the O1
        seeded-mutation evidence and for coverage of the remaining dry-run and
        preview guarantees. The mutation was run on a disposable worktree at
        `2a56711`: `decide_for_catalogue_repository` returned
        `catalogue_active` for `PRESERVE`, and both
        `test_sync_preserves_operator_disable` (`assert True is False`) and
        `test_sync_transitions_are_modelled` (`AssertionError:
        leynos/wildside-mockup`) failed; the file was then restored. Three
        tests were added: a dry run over existing rows proves metadata updates
        and removal deactivations roll back, a flush-time `IntegrityError`
        surfaces as `RegistrySyncError`, and 101 disabled repositories yield a
        100-entry preview with an exact count of 101.
  - [x] (2026-11-05) The follow-up assessment at `3f7a959` found no remaining
        implementation defect and confirmed all three gaps closed. It raised
        one conformance exception: the PR-A diff is 2657 net new lines, 157
        above the 2500-line scope tolerance. The exception is recorded as D24
        with its rationale; the added tests are EP-M1 verification obligations
        and cannot move to PR-B without breaking the D19 plateau boundary.
  - [x] (2026-11-06) The EP-A-R6 assessment asked to reconcile the O1
        seeded-mutation record. Running the specified field-update mutation
        showed both O1 tests still pass: the policy block reasserts the final
        flag, though the scalar loop can still mark the row changed. The plan
        now records that result and names the policy mutation that did fail.
        EP-A-R7 asked to drop the broader "behaviourally equivalent" claim; the
        text now says only that the final ingestion flag is preserved and notes
        the changed-row side effect.
- [x] (2026-11-06) Reached the hosted pre-merge checks. The PR title now names
      roadmap task 2.5.2. Two test gaps were closed: the cross-estate conflict
      test gives the foreign row distinct metadata and compares a full field
      snapshot before and after sync, and the dry run asserts the exact
      six-repository projection instead of a lower bound.
      `docs/developers-guide.md` gained a "Registry synchronization" section
      covering the policy transitions, their `domain_ports` placement, the
      `dry_run` rollback contract, and the `SyncResult` fields. The remaining
      three pre-merge findings are recorded as D27 with evidence for why each
      is outside the approved scope.
- [x] (2026-11-06) The second hosted review round corrected D27's claim about
      `uq_repositories_owner_name` and asked for concurrent-adoption coverage.
      Adoption of an unowned row is now claimed with a conditional update that
      matches only rows where `estate_id` is null (D28), so a sync that loses
      the race reports a conflict instead of replacing the winner's claim. New
      tests cover the
      primitive under a stale view, the losing sync path, and the insert race's
      preserved `IntegrityError` cause; the Silver snapshot helper now includes
      `is_active`, `created_at`, and `updated_at`.
- [x] (2026-11-06) The hosted CodeScene review of `4866f8e` failed the advisory
      rule gate on `test_concurrent_insert_surfaces_as_a_conflict_cause`
      (excess function arguments). The test now inserts its foreign row
      directly instead of taking the `create_repo` fixture, and the local
      `cs check` reports a code health score of `10.00` for the module.
- [x] (2026-11-06) The third hosted review round accepted the two repaired
      dispositions and asked for the exceptional-state limits to stay explicit.
      The Surprises entry now names both: an ownership-only claim commits
      without advancing `repositories_updated` or `last_synced_at`, and the
      removal path judges ownership from the loaded view, so a row another
      estate claimed after the load can still be disabled. The Verification
      section also says what the D28 tests are — deterministic stale-view and
      missed-read regressions — rather than implying overlapping-transaction
      coverage.
- [x] (2026-11-06) The follow-up review corrected that round's account of the
      two limits. The ownership-only limit is not inherited: at the PR base the
      claim was unconditional and `_update_silver_repository` applied
      `estate_id` itself, so the change counted; D28's conditional claim
      introduced the gap. Only the removal-path limit predates D28. The entry
      now says so, and says that no normal production path creating the state
      was identified rather than that none exists. The Verification section no
      longer says every D28 test drives a sync:
      `test_claim_unowned_repository_is_atomic_under_a_stale_view` calls the
      claim primitive directly.
- [x] (2026-11-06) Rebased onto PR-A's `38f3cac` so this branch carries the
      CodeScene repair. One plan conflict was resolved by keeping PR-A's
      CodeScene bullet ahead of this branch's EP-M2 block, and D28's closing
      sentence still names branch C alone. Later replays moved the branch onto
      `a7a796e`, which records the unowned-row limits the third review round
      asked for, and then onto `d6356b7`, which corrects their provenance.
- [x] (2026-11-06) The EP-B-R11 assessment found the interfaces example still
      sketched the five-argument `import_catalogue` that D22 replaced with a
      `CatalogueImportRequest`. The example now matches D22 and
      `ghillie/estate/ports.py`.
- [x] (2026-11-06) Discharged the EP-C-R8 open verification item. A new
      end-to-end test starts the packaged runtime on a fresh database with
      `GHILLIE_DB_BOOTSTRAP=create-all` and asserts the five layer tables and
      `init_all_storage`'s two log lines. Its first run failed because
      Granian's worker discarded application logs, so the bootstrap lines
      never appeared; D29, introduced by PR-B, configures logging in the
      factory. The test now passes and was repeated three times.
- [x] PR-B, EP-M2: estate port, service, and catalogue queries.
  - [x] (2026-11-03) Red observed: `test_estate_service.py` hit
        `NotImplementedError` from the service stub, and the new importer
        dry-run and rename tests exercised the missing behaviour.
  - [x] (2026-11-03) Green: `parse_catalogue_text` rejects anchors and aliases
        in `asyncio.to_thread`; `ghillie.catalogue.queries` reads estates with
        their latest import; the importer accepts `dry_run` and keeps an
        existing description on rename (D18); `EstateManagementService`
        validates keys and pages, serializes import and sync per estate,
        translates every underlying failure (D17), logs each mutation (D21),
        and implements dry runs (D20).
  - [x] (2026-11-03) Focused suites green: 84 tests on SQLite and 53 tests on
        py-pglite across the models, parser, queries, service, pagination, and
        importer modules. The O2 walk covers 780 count, filter, and limit
        combinations.
  - [x] (2026-11-03) Hecate groups extended for the new ports, application
        service, and catalogue query adapter; `build_estate_service` provides
        the production caller.
  - [x] (2026-11-03) Full gate suite green sequentially: `check-fmt`,
        `test` (1298 passed, 11 skipped), `markdownlint`, and `nixie` on the
        candidate. The first `lint`/`typecheck` run failed: Skylos reported
        six service helpers as dead and `MAX_REQUEST_BODY_BYTES` as unused, and
        `ty` rejected the importer's transaction annotation and a possibly
        `None` page offset.
  - [x] (2026-11-03) Repairs: the importer now annotates
        `AsyncSessionTransaction` (the type `session.begin()` returns), the
        pagination test narrows `next_offset` before arithmetic,
        `MAX_REQUEST_BODY_BYTES` was removed until EP-M3 adds it with its
        consumer, and a reasoned `type = "function"` Skylos entrypoint rule
        records that the six helpers have verified runtime callers in
        `EstateManagementService`. `make lint` and `make typecheck` then
        passed on the repaired candidate.
- [x] PR-B, EP-M3: HTTP endpoints, error contract, bootstrap, and auth.
  - [x] (2026-11-03) Red artefacts written: `tests/unit/test_api_auth.py`,
        `test_api_estate_errors.py`, `test_api_estate_resources.py`,
        `test_openapi_estate_paths.py`, `test_runtime_wiring.py`, and
        `test_storage_bootstrap.py`, plus updates to `test_api_app.py`,
        `test_api_errors.py`, and `test_api_report_resource.py`.
  - [x] (2026-11-03) Green: `ghillie/api/estate/schemas.py` and
        `resources.py` implement the five endpoints with msgspec decoding, a
        one-megabyte body limit, media-type checks, and single-valued query
        parameters; `ghillie/api/auth.py` adds the optional bearer middleware
        (D14); `ghillie/storage_bootstrap.py` creates missing tables at ASGI
        start-up behind `GHILLIE_DB_BOOTSTRAP` (D13); `ghillie/api/errors.py`
        renders every failure through the D7 envelope with stable codes and
        Falcon's own headers preserved; `ghillie/api/app.py` registers route
        families independently and `ghillie/runtime.py` reads the new
        environment variables; `specs/openapi.yml` documents the endpoints,
        security scheme, parameters, and reusable error responses.
  - [x] (2026-11-03) Focused suites green: 129 tests across the nine API,
        runtime, and OpenAPI modules.
  - [x] (2026-11-03) First full gate run found four `ty` diagnostics and one
        stale Skylos contract test. Repairs: the middleware protocol keeps
        Falcon's keyword-compatible parameter names, the error handler narrows
        `HTTPError.headers` to `dict[str, str]`, the chunked-body test casts
        the Falcon app at the `httpx.ASGITransport` boundary, and
        `_RUNTIME_ENTRY_POINTS` gained the EP-M2 function rule.
  - [x] (2026-11-03) Second full gate run went seven of eight green;
        `make lint` then reported five `SKY-U006` unused-parameter findings on
        the Falcon-mandated middleware arguments. A narrow `type =
        "parameter"` entrypoint rule with its rationale records why the bearer
        check cannot consume them, and the contract test asserts that rule.
  - [x] (2026-11-03) Third full gate run went seven of eight green again; the
        exhaustive O2 walk timed out during py-pglite fixture start-up on a
        heavily loaded host. The module now carries the explicit 120-second
        timeout the plan reserves for database-heavy runs; its test body takes
        about four seconds, so the longer budget covers start-up only.
  - [x] (2026-11-03) Fourth full gate run green sequentially: `check-fmt`,
        `check-architecture`, `typecheck`, `lint` (Hecate, Ruff, and Skylos),
        `test` (1391 passed, 11 skipped), `markdownlint`, `nixie`, and
        `spelling`.
  - [x] (2026-11-04) CodeRabbit review of this milestone returned nine
        findings (six minor, three trivial). Repairs: the bootstrap docstring
        now states that concurrent `CREATE TABLE` can fail a replica;
        `GHILLIE_API_TOKEN` is stripped before use; the bearer check compares
        bytes so a Latin-1 credential is a 401 rather than a `TypeError`; a
        catch-all `Exception` handler renders the D7 envelope and logs the
        detail; the BOM literal is an escape sequence; per-estate locks live
        in a `WeakValueDictionary` with a regression test; the empty estate
        port double is shared from `tests/unit/estate_test_helpers.py`; every
        new-test assert carries a failure message; and the four
        `nullable: true` OpenAPI fields are JSON Schema null unions, asserted
        by a new test.
  - [x] (2026-11-04) Final gate suite after the review repairs, run
        sequentially on the candidate: `check-fmt`, `check-architecture`,
        `typecheck`, `test` (1396 passed, 11 skipped), `markdownlint`,
        `nixie`, and `spelling` were green. `lint` found one `ANN401` in the
        new OpenAPI walker; retyping its argument as `object` fixed it, and
        `make lint` and the OpenAPI module then passed on the final
        candidate.
  - [x] (2026-11-04) Second CodeRabbit review (against the real base
        `2-5-2-estate-management-apis`) returned fourteen findings (twelve
        unique; one was reported twice). Repairs: `MAX_PAGE_OFFSET` bounds
        `offset` so an oversized value is a 400 instead of a SQLite
        `OverflowError` 500 or a PostgreSQL storage 503, and the OpenAPI
        `Offset` parameter documents the same maximum; the bearer middleware
        is built whenever estate routes are exposed (or a token is
        configured) so the disabled-authentication warning logs without
        dropping protection from a reports-only app; `handle_falcon_http_error`
        passes `HTTPError.headers` to `set_headers` so list-form headers
        survive; `get_estate_by_key` scopes its ranking window to the
        requested estate; the unreachable 409 and 422 responses are removed
        from `setRepositoryIngestion`; the `-ise` docstrings use en-GB
        Oxford `-ize` spelling; and the remaining bare test asserts carry
        failure messages. Regression tests were added for the offset bound,
        middleware construction, and scoped subquery. The full gate suite was
        green on the repair commit (`6bb5d44`): `check-fmt`,
        `check-architecture`, `typecheck`, `lint`, `test` (1401 passed, 11
        skipped), `markdownlint`, `nixie`, and `spelling`.
  - [x] (2026-11-04) Third CodeRabbit review returned five findings (one
        minor, four trivial). Repairs: `CatalogueImportRequest.estate_name`
        is a JSON Schema null union, matching the server's accepted null; the
        public port, service, and `get_estate_by_key` docstrings carry NumPy
        parameter, return, and raise sections; `_sync_error` matches on the
        wrapped cause and compares `RegistrySyncError.reason` to the new
        `ESTATE_NOT_FOUND_REASON` constant exported by
        `ghillie.registry.errors`; the remaining bare property-test assert
        carries a message; and the two oversized test modules were split at
        their endpoint and service seams, with the shared fake port and
        database builders moved into `tests/unit/estate_test_helpers.py`. The
        full gate suite was green on `946ad03`: `check-fmt`,
        `check-architecture`, `typecheck`, `lint`, `test` (1401 passed, 11
        skipped), `markdownlint`, `nixie`, and `spelling`.
  - [x] (2026-11-05) Fourth CodeRabbit review returned fifteen findings (three
        major, three minor, nine trivial). Triage and repairs:
        - The reported partial-read upload bug is a false positive for Falcon
          4.3: `BoundedStream.read(size)` already loops over ASGI events until
          it fills the requested size or reaches the end of the body. A new
          regression test pins multi-chunk assembly and the existing streamed
          oversize test still rejects at the limit.
        - `parse_catalogue_text` now rejects collections nested deeper than 64
          levels during the preparse event scan, before the recursive
          constructor can exhaust the interpreter stack.
        - `EstateManagementService.list_repositories` delegates to a new
          `RepositoryRegistryService.list_repositories`, so the Silver query
          uses the registry's own session factory instead of the catalogue
          factory.
        - `list_estates` selects its page before ranking latest imports, and
          `_latest_import_subquery` accepts `estate_ids` so the window covers
          only that page.
        - `generateReport` documents its 401 response.
        - The test helper treats only `None` as "use the fixture", so an
          explicitly empty upload reaches validation.
        - NumPy `Attributes` sections were added to the public estate data
          classes, estate exceptions, and `EstateRow`; the three newly exported
          API handlers gained parameter and return sections.
        - Remaining trivial repairs: a `TypedDict` for the error-body helper,
          `collections.abc.AsyncIterator`, removal of a redundant `__future__`
          import, and `AsyncSessionTransaction` moved under `TYPE_CHECKING`.
        Focused red-then-green runs are recorded above; fast gates
        (`check-fmt`, `typecheck`, `lint`) were green before the repair commit.
  - [x] (2026-11-05) Fifth CodeRabbit review returned seventeen findings (two
        major, four minor, eleven trivial). Triage and repairs:
        - A configured but blank `GHILLIE_API_TOKEN` now stops start-up instead
          of silently disabling authentication. `_read_api_token` strips the
          value (secrets read from files often carry a newline) and raises
          `SystemExit` when the stripped value is empty; a regression test
          covers it.
        - `ghillie.estate.ports` imports its model types at runtime, so
          `typing.get_type_hints` resolves annotations for adapters and
          documentation tools under PEP 649; a regression test resolves the
          `list_estates` return type.
        - `handle_registry_sync_failed` logs the exception before rendering the
          envelope, so a handled 500 still leaves an operator-visible record;
          a `capture_femto_logs` test asserts the line.
        - The generated-report 422 example and `ErrorResponse` schema now carry
          the optional `review_id`, asserted by the OpenAPI walker.
        - `estate service` private helpers gained single-line docstrings; every
          API error handler gained full NumPy sections.
        - The registry, service, and estate-service test fixtures moved to
          `tests/unit/conftest.py`, removing three duplicate local fixtures; the
          pagination matrix now walks an empty registry for every filter and
          limit; the lock-leak test probes lock lifetime through weak
          references instead of reading the protected `_locks` map; the dry-run
          importer test asserts neither an estate nor an import record
          persists; the bootstrap idempotence test inserts a row between runs
          and asserts it survives; and `estate_test_helpers` documents its
          exported builders.
        - Skipped with reasons: the claimed future-dated plan entry is correct
          (the cited commit `8d26df3` is dated 2026-11-05), and no
          `types-PyYAML` stub package is needed (`pyright` reports no
          missing-stub diagnostic for the test file, and Pyright is not a
          gate). The suggestion to rewrite the loader's explicit `isinstance`
          event scan as structural pattern matching is stylistic; the current
          form is clear, and the `getattr(event, "anchor", None)` guard
          deliberately covers event types that declare the attribute
          differently.
  - [x] (2026-11-05) Full gates on the fifth-review repair commit `bb2d39d`
        were green sequentially: `check-fmt`, `check-architecture`,
        `typecheck`, `lint`, `test` (1410 passed, 11 skipped), `markdownlint`,
        `nixie`, and `spelling`. The milestone CodeRabbit CLI review against
        base `2-5-2-estate-management-apis` returned two trivial findings:
        - The five exported estate resource classes gained NumPy `Parameters`
          and `Raises` sections on their public `on_get`, `on_post`, and
          `on_patch` handlers, naming the API and port errors each path can
          raise.
        - Skipped with reason: making an unset `GHILLIE_API_TOKEN` a fail-fast
          configuration error unless `GHILLIE_API_AUTH=disabled` is set would
          contradict decision D14, which deliberately keeps an unset token as
          "unauthenticated with a start-up warning". The reviewer labels it a
          posture suggestion rather than a defect; changing it needs a new
          decision and is outside this plan's approved scope.
        The follow-up review of the docstring commit returned one minor
        finding: `tests/unit/test_api_auth.py` used `-ise` spellings in
        assertion messages. They now use the repository's en-GB Oxford `-ize`
        form; the `unauthorized` code literal was already correct.
        A third pass returned one trivial test-strength finding: the
        Falcon-description test repeated the `/nope` case and only asserted
        truthiness. It now drives the 415 media-type path, where the resource
        sets its own description, and asserts that the accepted media type
        reaches the envelope.
        A fourth pass returned two minor findings, both accepted:
        - `GET /estates` now normalizes `last_import.imported_at` to an aware
          UTC timestamp at the wire boundary. SQLite drops `tzinfo` on
          round-trip, so a self-hosted deployment previously emitted an ISO
          string with no offset, violating the OpenAPI `format: date-time`
          contract. A red-then-green test covers the naive case.
        - The `ghillie/api/auth.py` module docstring claimed an unset *or
          empty* token leaves every route open. The launcher now refuses a
          set-but-blank token, so the docstring and the corresponding test
          docstring state the middleware-level behaviour separately from the
          launcher's fail-fast.
        A fifth pass returned one trivial finding: `ghillie/catalogue/queries.py`
        annotated `estate_ids` as `typ.Sequence`. It now imports
        `collections.abc` under `TYPE_CHECKING` and uses `cabc.Sequence`, per
        the repository rule that ABCs come from their defining module.
        A sixth pass returned two findings, both accepted:
        - `handle_storage_unavailable` now logs the chained exception before
          rendering the 503, matching the other server-fault handlers; a
          `capture_femto_logs` test asserts the line.
        - `_log_mutation` renders the client-supplied `estate_key` and
          `commit_sha` with `%r`. A newline can no longer split the record or
          forge a second line; a red-then-green test feeds a hostile
          `commit_sha` and asserts the record stays single-line with a visible
          escape.
        A seventh pass returned two findings, both accepted:
        - `import_catalogue` applied `validate_new_estate_key` before the
          lookup, so an estate created earlier through Python under a legacy
          key (for example `"Wildside Estate"`) could never be re-imported.
          That contradicted D16: the strict pattern belongs only to creation.
          The method now validates the key as a reference up front and applies
          the creation pattern inside the per-estate lock only when no row
          exists. A red-then-green test seeds a legacy-key estate and imports
          into it.
        - `set_ingestion` interpolated the client-supplied `owner` and `name`
          with `%s`. They now use `%r`, matching `_log_mutation`, and a test
          feeds a newline-bearing name and asserts the record stays on one
          line. `make test` also produced five `vidaimock` fixture-teardown
          timeout errors under twelve-worker load in code untouched by this
          branch; the next gate run confirmed they were flaky: `test`
          reported 1415 passed and 11 skipped with no vidaimock errors.
        An eighth pass returned two findings:
        - `AppDependencies.api_token` appeared in the dataclass-generated
          `__repr__`, so a token could leak through a log line or traceback.
          The field is now excluded from `repr`, with a red-then-green test
          asserting the token never renders.
        - Skipped with the earlier reason: rewriting the loader's explicit
          `isinstance` event scan as structural pattern matching is stylistic;
          the current form is clear, and the `getattr(event, "anchor", None)`
          guard deliberately covers event types that declare the attribute
          differently.
        A ninth pass returned one minor finding: `load_catalogue` caught only
        `OSError`, so a file with invalid UTF-8 raised an uncaught
        `UnicodeDecodeError` instead of the validation report the catalogue
        CLI prints for other read and parse failures. The read-time handler
        now covers `UnicodeError` too, with a red-then-green test writing
        undecodable bytes to a temporary file.
        A tenth pass returned two low-severity findings on the same lines,
        proposing conflicting remedies for one gap: an over-length catalogue
        value (project or component name, repository owner/name/default
        branch) passed validation and failed at flush with `DataError`, which
        the service reported as a 503 storage fault rather than a 422
        rejection. The validator remedy was chosen over mapping `DataError` to
        422, because `DataError` also covers faults unrelated to length, and
        the validator runs before a session opens, so a dry run now fails
        exactly as a real import does. `_validate_stored_length` records an
        issue for any value beyond `String(255)`, without echoing the
        over-length value; red-then-green unit tests cover each field at 255
        (accepted) and 256 (rejected), and a service test asserts the HTTP
        boundary maps it to `CatalogueRejectedError`. The reviewer's separate
        observation that the `except (OperationalError, InterfaceError)` branch
        duplicates the following `SQLAlchemyError` branch is correct — both
        exceptions are subclasses — and was applied as its own behaviour-
        preserving refactor commit, after the functional change, per the
        repository's atomic-refactor rule.
  - [x] (2026-11-05) Final EP-M3 gate run at `1dde1aa` was green across all
        eight gates: `check-fmt`, `check-architecture`, `typecheck`, `lint`,
        `test` (1424 passed, 11 skipped, 94 warnings, exit 0),
        `markdownlint`, `nixie`, and `spelling`. The milestone CodeRabbit CLI
        review against base `2-5-2-estate-management-apis` reviewed 45 files
        and returned no findings; the two previously skipped stylistic and
        D14-posture suggestions were not re-raised. EP-M3 is complete and
        PR-B is ready for publication.
  - [x] (2026-11-05) Hosted CodeScene review of the PR-B head flagged eleven
        findings: `EstateManagementService.import_catalogue` (large method,
        excessive parameters, complex conditionals), `_log_mutation` (excessive
        parameters), `_reject_unsafe_structure` (bumpy road), six duplicated
        error handlers in `ghillie/api/errors.py`, `_build_middleware`
        conditionals, and duplicated assertion blocks in the API, catalogue,
        and pagination test modules. Repairs, all behaviour-preserving:
        - `CatalogueImportRequest` (D22) replaces the five-argument port
          method; `_run_import`, `_import_summary`, `_import_details`,
          `_parse_catalogue`, and `_MutationLog` split the service method.
        - `_reject_unsafe_structure` delegates to `_reject_anchor` and
          `_track_depth`.
        - A declarative `_ESTATE_ERROR_SPECS` table plus a shared `_Envelope`
          and `_set_error` collapse the six estate handlers, the catalogue
          rejection handler, and the report-validation handler into one
          `handle_estate_error`; every remaining handler renders through the
          same envelope builder.
        - `_needs_auth` and `_has_bootstrap` name the middleware conditions.
        - The duplicated tests merge into parametrized cases, and the 780-case
          pagination walk extracts `_walk_every_limit`, `_walk_every_filter`,
          and `_import_seed`.
        Focused suites were green; the eight-gate run at `6903e14`, recorded below,
        covers this entry (its first attempt at `507f684` failed `check-fmt`
        on `mdtablefix` and was reformatted before the green run).
  - [x] (2026-11-05) The hosted ExecPlan assessment for PR-B found no core
        mutation or authentication defect and listed three evidence gaps,
        all now closed:
        - D21: `import_catalogue`, `sync_registry`, and `set_ingestion` wrap
          their work and log exactly one terminal record on success, skip, or
          failure, with the error class and message on failure; import records
          now include edge counts. Red run first: the five new tests failed
          against the previous service (missing edge counts and missing
          failure records) and pass after the change. The success, skipped,
          failed, and pre-lock rejection paths each assert a single record.
        - O4: two database-backed HTTP cases now run the real service over
          `session_factory`. An over-long `estate_name` is a 400
          `invalid_input`, and a second import replays the losing insert of a
          concurrent import so the unique estate key raises a real
          `IntegrityError` and the response is a 409 `conflict`; both assert
          that no SQL or driver text reaches the body.
        - O5: `test_body_limit_boundary` builds exact-byte JSON bodies at
          1 MiB − 1, 1 MiB, and 1 MiB + 1 using multibyte padding and escaped
          newlines, so character count and byte count differ; the first two are
          accepted and the third is a 413 `payload_too_large`.
        - The PR-B scope-tolerance exception is recorded as D23.
        Focused suites (101 tests) were green; the full eight-gate run at
        `6903e14` then passed: `check-fmt`, `check-architecture` (`hecate:
        architecture check passed`), `typecheck` (`All checks passed!`), `lint`
        (Hecate, Ruff, Skylos), `test` (1440 passed, 11 skipped, 94 warnings,
        exit 0), `markdownlint` (58 files, 0 issues), `nixie` (all diagrams
        validated), and `spelling` (93.70% coverage). Logs are under
        `/tmp/*-ghillie-2-5-2-estate-management-apis-b.out`; the hosted
        re-observation follows.
  - [x] (2026-11-05) The PR-B re-assessment at `6903e14` confirmed the O4,
        O5, and D23 closures and left one narrow D21 omission: `set_ingestion`
        logged a terminal record only for `RegistryRepositoryNotFoundError`
        and `SQLAlchemyError`, so any other exception escaped without one. A
        direct service caller has no HTTP catch-all to log it, so the attempt
        vanished from the operator's view. Red run first: the new test
        (`test_set_ingestion_logs_one_terminal_record_for_an_unexpected_error`)
        failed because no record was written; it now passes. The fix logs one
        `estate.set-ingestion` record naming the error class and re-raises the
        exception unchanged, preserving the two existing translations. The
        full eight-gate run at `ec3a80d` passed: `check-fmt`,
        `check-architecture`, `typecheck`, `lint`, `test` (1441 passed, 11
        skipped, 0 failed), `markdownlint`, `nixie`, and `spelling`. Logs are
        under `/tmp/*-ghillie-2-5-2-estate-management-apis-b.out`.
  - [x] (2026-11-05) The PR-C gate run at `0655461` failed `make test` with a
        native segmentation fault in `msgspec._core`, crashing xdist worker
        `gw3` while the O4 conflict test raced two imports. The test now
        replays the loser's insert deterministically: one import commits the
        estate, then a patched `_ensure_estate` inserts the duplicate and
        flushes, so the database's unique key produces the `IntegrityError`
        the service translates. The focused module passes (16 tests). The
        crash itself is recorded under Surprises as unexplained; the
        two-thread `msgspec.convert` race did not reproduce in 200 fresh
        processes. The PR-B re-gate at `95c7886` then passed all eight gates:
        `check-fmt`, `check-architecture`, `typecheck`, `lint`, `test` (1442
        passed, 11 skipped, 0 failed), `markdownlint`, `nixie`, and `spelling`.
        Logs are under `/tmp/gate-B-95c7886-*.out`. PR-C's rebase follows this
        entry.
  - [x] (2026-11-06) Rebased onto PR-A's `497283b`, which closes the hosted
        pre-merge checks. The three plan conflicts were resolved by keeping
        PR-A's D27 block alongside this branch's D22/D23 entries; `git diff
        497283b HEAD` names the same implementation, test, and documentation
        changes as the pre-rebase diff. The full eight gates passed at
        `9333bc3`: `check-fmt`, `check-architecture`, `typecheck`, `lint`,
        `test` (1442 passed, 11 skipped, 0 failed), `markdownlint`, `nixie`,
        and `spelling`. Logs are under `/tmp/gate-B-9333bc3-*.out`.
- [x] (2026-11-07) The first formal review of `d6356b7` failed the pre-merge
      checks on four rows. Two were actioned rather than reconciled a third
      time. A sync that loses an owner/name insert race no longer aborts the
      whole estate: `_insert_or_reconcile` inserts with `ON CONFLICT DO
      NOTHING`, re-reads the survivor when the insert did not land, and runs
      the ordinary decision path, so the slug lands in
      `repositories_conflicted`. An integrity failure with no surviving row is
      still re-raised with its cause for the D17 409 mapping. A savepoint
      version was tried first and reverted: pysqlite commits on `RELEASE
      SAVEPOINT`, so it broke dry-run rollback. Two overlapping-sync tests were
      added, guarded on a
      Postgres-bound session factory; both were executed against Postgres 17 in
      a throwaway container and the insert test fails with `RegistrySyncError`
      when the repair is reverted. D28 and the Verification section record the
      repair and the pglite limitation that keeps the pair skipped in this
      suite. The documentation and observability rows were reconciled with the
      existing evidence: no 2.0.0 release exists to migrate from, and D21's one
      structured line per mutation is already implemented in the estate service
      that PR-B adds.
- [x] (2026-11-07) The repair's repair commit `57ca6e1` failed the hosted
      CodeScene critical-rule gate: `test_registry_service_sync.py` scored
      8.82 for Low Cohesion, because the concurrency harness and the four race
      witnesses gave the file a second cluster of shared data. The four
      concurrency tests and their five helpers moved to
      `tests/unit/test_registry_service_sync_concurrency.py`; both modules now
      score 10.00 and `cs check` reports neither finding. No test body changed,
      and the focused run is unchanged at 18 passed, 2 skipped.
- [x] (2026-11-07) The R15 assessment reply accepted the lost-insert repair but
      raised a further concurrency defect: the sync loop followed catalogue
      order, so two estates with different orders could deadlock and lose one
      estate's conflict reports. The sync now makes one sorted pass over the
      catalogue and Silver slugs, flushing each, and
      `test_sync_writes_slugs_in_sorted_order` proves it with a reversed
      catalogue and a row outside it. A follow-up reply noted that two separate
      phases would still take their locks in two orders;
      `test_overlapping_syncs_across_both_phases_do_not_deadlock` fails with
      `RegistrySyncError` on the two-phase order and passes on the one-pass
      order. The same reply asked for the Postgres run to be reproducible from
      committed configuration, so `tests/conftest.py` now accepts a
      `postgresql+asyncpg://` URL in `GHILLIE_TEST_DB` and resets that
      database's `public` schema per test; it raises under `pytest-xdist`,
      which shares one schema. All 22 tests in the three sync modules pass
      against Postgres 17 with no skips.
- [x] (2026-11-07) The review of `0693e93` returned four pre-merge rows. Three
      are actioned: the disabled preview is now asserted exactly (two tests,
      both mutation-checked); `docs/migration-guide.md` records the 2.0.0
      upgrade actions and is linked from the users' and developers' guides; and
      the `SyncResult` docstring plus both design documents now say the preview
      reports that ingestion is off, not why. The observability row is rebutted
      with D21 (one structured line per mutation, implemented in the estate
      service that PR-B adds) and D27 (metrics and tracing are a platform
      decision), per the plan's prohibition on new runtime dependencies.
- [x] (2026-11-08) The D27 rebuttal above is kept as the historical record for
      the estate-service line. The follow-up disposition is separate: direct
      registry-sync observability — a terminal event, bounded-cardinality
      reliability and transition metrics, catalogue and Silver tracing, and
      tests for the success, conflict, dry-run, and database-failure paths — is
      deferred to issue #219 and is not delivered by this PR. CodeRabbit
      accepted that disposition in the review conversation on `fb6ef25`.
      (Superseded 2026-11-13: the terminal event, the conflict and transition
      records, and the success/dry-run/failure-path tests are now delivered;
      see D31 and the progress entry for that date.)
- [x] (2026-11-08) The formal review of `fb6ef25` (5815901876) re-raised three
      pre-merge rows and one inline request, all actioned. Testing (Overall):
      `test_external_postgres_setup_raises_under_xdist_before_connecting`
      proves the guard raises before an engine is built, and
      `test_external_postgres_setup_works_serially` proves serial setup against
      a disposable PostgreSQL 17 container (27 passed, 0 skipped with
      `GHILLIE_TEST_DB`). Domain Architecture: a lost adoption claim now
      re-reads the row and reapplies the policy, so a claim lost to this same
      estate continues the sync while a claim lost to another estate is still
      reported (`test_sync_continues_after_losing_a_claim_to_its_own_estate`).
      The re-read passes `populate_existing=True`: a plain select returned the
      cached pre-claim row, which both hid the conflict and let the losing
      sync overwrite the winner.
      `test_overlapping_syncs_adopt_an_unowned_row_once` caught that; its unit
      counterpart now loads the row in the sync's own session, so it
      reproduces the staleness without Postgres. Inline: the dated #219 entry
      above. Observability remained deferred to #219 at that point; its
      structured events are delivered as of 2026-11-13 (D31), and its metrics
      and spans remain outstanding there.
- [x] (2026-11-08) CodeScene failed its delta gate on the new head with a
      critical Low Cohesion finding in `test_registry_service_sync.py` and an
      advisory Complex Method in `sync.py::_sync_one_repository`. Both came
      from this review's changes and are fixed rather than suppressed: the
      adoption-race tests moved to
      `tests/unit/test_registry_service_sync_adoption.py`, and the lost-claim
      reconciliation moved into `_reconcile_lost_claim`. `cs check` now scores
      both files 10.00.
- [x] (2026-11-08) Reconciled the three inline findings still open from the
      2026-11-07 review round. The users' guide now states that an external
      Postgres `GHILLIE_TEST_DB` must run serially and gives the
      `uv run pytest -q tests/` command. The test helpers in
      `test_registry_service_sync.py`, `test_registry_service_sync_concurrency.py`,
      and `test_registry_service_sync_adoption.py` now annotate with
      `collections.abc` members instead of the deprecated `typing` aliases, as
      a path instruction requires. No behaviour changed.
- [x] (2026-11-08) The queued formal review of `fde7289` raised two findings,
      both actioned. The serial external-Postgres test deleted
      `PYTEST_XDIST_WORKER`, which defeats the conftest guard and would reset a
      shared schema from a worker; it now skips under xdist and no longer
      clears the variable. The same-estate adoption test loaded its stale view
      from a separate session, so it could not detect a lost
      `populate_existing`. It now loads through the sync's session and has the
      winner link the row; disabling `populate_existing` makes it fail on the
      preserved ingestion flag, so the reload is now guarded directly.
- [x] (2026-11-08) Replayed the branch onto `main` at `d5bf67b`, which added
      the `interrogate` docstring gate to `make lint` (#226). CI evaluates the
      merged tree, so the 27 undocumented helper definitions this branch adds
      across six test modules are now documented. `make interrogate` reports
      100.0%.
- [x] (2026-11-09) Actioned the eight findings from the formal review of
      `91c1875`. The D28 record now explains that a lost claim is a conflict
      only when another estate owns the row, and the concurrency inventory
      names the three adoption tests and five concurrency tests by module. The
      concurrency helper is renamed to `_synchronize_silver_load`, the dry-run
      and state-machine modules import ABCs from `collections.abc`, the
      catalogue builder moved to the shared test helpers, and the
      state-machine assertions name the field they check. The flush-failure
      test now counts a real run's flushes and fails on the dry run's next
      one: removing the dry-run flush makes it fail with `DID NOT RAISE`.
- [x] (2026-11-09) Closed the Domain Architecture pre-merge row instead of
      rebutting it again. The removal write now carries the ownership
      condition, so a stale view cannot disable a row another estate claimed
      after the load (D28). The Surprises entry records the limit as closed.
      The new direct-primitive test is red when the condition is removed —
      it reports a deactivation and leaves the winner's row disabled — and
      green with it. The sorted-order test's removal recorder became async to
      match the awaited removal path.
- [x] (2026-11-09) Actioned the three remaining findings from the pre-merge
      reconciliation of `3743ce1`. The users' guide now counts an
      inactive-row disable as an update, the removal write requires
      `ingestion_enabled IS TRUE`, and a PostgreSQL same-estate overlap test
      covers the reload path CodeRabbit asked for. Both repairs have a red
      case: the count test reports one deactivation without the predicate.
- [x] (2026-11-10) Actioned the two follow-ups from CodeRabbit's confirmation
      of `eb1be5f`. The inactive-catalogue test now asserts the update count,
      a zero deactivation count and the left-disabled preview. The same-estate
      overlap test is corrected and strengthened: its cached-copy claim was
      wrong for a linked row, and it now seeds the catalogue's documentation
      paths so a cached pre-claim copy is observable as one reported update.
      Passing `populate_existing=False` makes it fail with `assert 1 == 0`.
- [x] (2026-11-10) Closed CodeRabbit's remaining verification gap in the
      dry-run failure test. It used to run the failing dry run against the
      rows the baseline had just committed, which already matched the
      catalogue, so its snapshot could not tell a rollback from having nothing
      to undo. The test now clears those rows after measuring the flush count,
      leaving six pending inserts in the failed dry run's transaction; a dry
      run that committed on the failure path fails the snapshot assertion with
      six rows.
- [x] (2026-11-10) Actioned the review of `d31dee3`. Two docstring spellings
      now use the project's `-ize` forms, and the D28 record attributes the
      ownership-condition mutation result to
      `test_removal_path_leaves_a_row_another_estate_claimed` rather than the
      same-estate overlap test. The Domain Architecture row asked for a
      consistent state boundary or an explicit observation contract for the
      left-disabled count and preview; D29 records the second choice, because
      a locked re-read would undo the sorted single-pass order and still race
      a later commit. The users' guide and `SyncResult` now say the report
      describes the loaded view, and
      `test_a_concurrent_enable_is_not_reflected_in_the_left_disabled_report`
      pins it on PostgreSQL. Re-reading committed state before reporting makes
      that test fail with an empty left-disabled list.
- [x] (2026-11-10) Finished the D29 wording sweep. The follow-up reply named
      three passages that still promised a completion-state result:
      `docs/developers-guide.md`, `docs/migration-guide.md`, and
      `docs/ghillie-bronze-silver-architecture-design.md`. Each now says the
      preview and count describe the view the sync loaded plus its own writes,
      that a toggle another writer commits after the load is not seen or
      overwritten, and that the count is the estate total rather than a
      remainder beyond the preview. No runtime, test, or `SyncResult` text
      changed.
- [x] (2026-11-12) Qualified the D29 contract for the one path that does
      re-read committed state, as the review of `14f375e` asked.
      `_reconcile_lost_claim` reloads an adoption claim that lost a race in
      order to judge ownership (D28), so a toggle committed before that reload
      can be observed, and a row it makes enabled is not reported as left
      disabled. D29 and `SyncResult` now name that exception, and the users',
      developers' and migration guides and the architecture design carry the
      same sentence, and the preserve branch still never rewrites the toggle.
- [x] (2026-11-12) The review of `f85af72` found a second reload path and
      asked for both to be named. When an owner/name insert loses a race,
      `_insert_or_reconcile` loads the winning row and reapplies the decision
      path, so a linked, active, disabled row of this estate can enter the
      left-disabled report even though it was absent from the loaded view.
      D29 now names both the lost adoption claim and the lost insert race,
      states that each reloads one row from committed state, and no longer
      claims that every other row is reported from the loaded view.
      `SyncResult` and the four guides carry the same sentence, and D30
      records the refactor boundary.
- [x] (2026-11-12) Cleared the CodeScene failure the hosted check raised on
      `f6396f3`. Its delta analysis reported Excess Number of Function
      Arguments on `sync_from_catalogue`, which D30 had grown to six
      parameters; `function_max_arguments` is 4. The run's choices now travel
      as one frozen `SyncOptions` record (dry run, clock, upsert strategy), so
      the function takes the estate and its options. The service resolves the
      dialect default strategy once in its constructor. `cs delta d5bf67b
      f6396f3` reproduced the hosted finding before the change and the working
      tree's `cs check` scores `ghillie/registry/sync.py` at 10.00 after it;
      the pre-existing duplication warnings in `ghillie/registry/service.py`
      are unchanged from `main` (9.38). No behaviour changed: the dry-run,
      adoption, concurrency, and storage suites pass unchanged apart from the
      new call shape.
- [x] (2026-11-13) Delivered the structured-event half of registry-sync
      observability (D31), answering most of the Observability pre-merge
      warning CodeRabbit re-raised on `2724139`. That warning is **not** fully
      closed: its metrics and spans remain outstanding on #219, which is the
      prerequisite for that row, and D27 keeps the runtime dependency that
      work would need out of this PR. The new
      `ghillie/registry/observability.py` emits a completion event, a failure
      event from the one `except` at the public edge, a per-slug conflict
      event and a per-toggle transition event; `sync.py` gained the estate key
      on `_SilverSyncContext` so each event can name it. Five tests added in
      that round in `tests/unit/test_registry_observability.py` assert the
      text an operator reads through the femtologging capture, including the
      exactly-one-event property for the success and failure paths. Metrics,
      spans and catalogue/Silver tracing stay with #219 as D27 records. The
      same round closed the Developer Documentation warning: the developers'
      guide gained a persistence-and-upsert-strategy section, a
      registry-sync-events table and a dead-code-detection note, the users'
      guide describes the four events an operator will see, and the
      architecture design gained the ownership paragraph describing the
      storage seam.
- [x] (2026-11-13) CodeRabbit's follow-up review of `e62f6ad` found two real
      defects in the new events, both fixed tests-first. A slug whose adoption
      claim lost to another estate was appended to `repositories_conflicted`
      but recorded no conflict event, so the count and the per-slug lines
      disagreed; it now records one like any other conflict. And the per-slug
      events were logged at the point of writing, inside a transaction that
      could still roll back, so a dry run reported changes the database never
      kept and a failure reported changes it undid. They are now recorded in a
      `SyncEventBuffer` and published by
      `_sync_catalogue_repositories_or_raise` only once the transaction
      settles — after the commit, or after a dry run's rollback with
      `dry_run=true` — and a failed run publishes only `SYNC_FAILED`. New tests
      pin a dry run's transition label, a failure after a recorded transition,
      and a lost-claim conflict, and the existing conflict test still covers
      the ordinary path. The
      event-volume claim in the developers' guide and D31 was overstated and is
      corrected: terminal lines are one per run, per-slug lines scale with what
      the run changed. Skylos cannot follow a call through the
      `_SilverSyncContext.events` dataclass field, so the two buffer recorders
      needed a precise entry-point rule, pinned with the rest in
      `tests/unit/test_skylos_lint_contract.py`. Metrics and spans stay with
      #219.
- [x] (2026-11-13) The formal review of `9a2d2d9` raised one outside-diff
      finding and the standing Observability check. The finding was accurate:
      the 2026-11-08 progress entry still implied observability was delivered
      as a whole. Both progress entries now name the structured events as what
      shipped and say metrics and spans remain outstanding on #219. For the
      check, the reviewer recorded an explicit accepted exception (quoted in
      D31) after the evidence that the repository has no metrics or tracing
      stack to extend and that a dependency needs the D27 platform decision.
      The exception covers metrics and spans only.
- [x] (2026-11-14) Replayed PR-B onto the landed PR-A squash `54e4436`.
      PR-A advanced past this branch's base `d6356b7` while this branch
      waited: it moved the persistence statements into
      `ghillie/registry/storage.py`, added `observability.py`, the migration
      guide and the Interrogate gate, and main took #227–#230 on top. A merge
      of the old branch into main would have deleted those files, so the 32
      PR-B commits were replayed with `git rebase --onto 54e4436 d6356b7`.
      The one conflict was this document. The replay kept this branch's text
      so the later plan edits applied cleanly, and PR-A's entries were merged
      back afterwards with `git merge-file` against the shared base. The
      Progress section keeps this branch's entries and then PR-A's
      2026-11-07..13 entries; PR-A's two unchecked PR-B placeholders are
      dropped because the checked milestone blocks replace them. The decision
      log keeps the landed D21 wording before D22 and D23. PR-A's landed D29
      is the left-disabled report contract, so this branch's D29 (worker
      logging) is renumbered D32; no source, test or other document names it.
      The gates then found three replay artefacts, all fixed: two
      `list_repositories` imports in `ghillie/registry/service.py`, two
      `function` keys in the Skylos contract's `_RUNTIME_ENTRY_POINTS`, and 22
      nested test helpers the Interrogate gate wants documented, which landed
      after this branch's base. All eight gates are green at `b9fd298`:
      `test` 1480 passed, 17 skipped, interrogate 100.0%, and the Skylos
      dead-code gate ran and was clean.
- [x] (2026-11-14) Fixed the three findings from the first hosted review of
      PR-B (`747d6dc`), each reproduced against the current head first and each
      covered by a test observed red before the fix.
      `parse_catalogue_text` let a `ValueError` escape: YAML 1.2 resolves
      `2026-13-01` as a timestamp and the constructor's
      `datetime.date(2026, 13, 1)` raised, so that uploaded text surfaced as an
      unhandled error instead of a validation failure. Scalar construction now
      shares the malformed-YAML translation. The three D21 wrappers missed
      cancellation, because `asyncio.CancelledError` derives from
      `BaseException`; each now records `outcome=cancelled` once and re-raises.
      The OpenAPI identifier test compared an unordered set of ids, so two
      endpoints could trade ids undetected; it now pairs each path with its own
      method and id. The swap was injected into `specs/openapi.yml` to prove the
      test fails, and the spec was restored. All eight gates are green on the
      committed tree `b0a8bbc`: `test` 1484 passed, 17 skipped, interrogate
      100.0%, and the Skylos dead-code gate ran and was clean.
- [x] (2026-11-14) Cleared the CodeScene gate on the repaired head. The
      database review flagged `EstateManagementService.set_ingestion` as a
      Complex Method (file health 9.69) once the cancellation clause landed,
      because each `except` clause adds to the method's cyclomatic complexity.
      The two translations moved into `_toggle_failure`, which logs the D21
      record and returns the error to raise, or `None` to re-raise unchanged;
      the method keeps two clauses. Behaviour is unchanged and the four
      pre-existing failure tests plus the cancellation test pass unmodified.
      The helper joins the module's existing Skylos function entrypoint rule in
      `pyproject.toml`, which already records that Skylos cannot resolve these
      private helpers from the async methods that call them, and the contract
      test that pins that table gains the name. `make lint` is green
      (interrogate 3506/3506, Ruff clean, Skylos clean) and `cs check
      ghillie/estate/service.py` reports code health 10.00.
- [x] (2026-11-15) Cleared the second hosted review of PR-B at head `89aa30b`:
      two inline findings and three failed pre-merge checks. The Unit
      Architecture error was that D21 rendering and timing still lived in
      `EstateManagementService`; they now live in `ghillie/estate/observability.py`
      behind `MutationRecord.begin`, `ToggleRecord.begin`, `record_mutation`,
      `record_toggle`, `import_details`, `sync_details` and `failure_details`,
      with a closed `MutationOutcome` vocabulary. The service keeps only
      orchestration and calls the renderer. The record format is unchanged, so
      the log-based service tests only move their capture to the new logger
      name, and `tests/unit/test_estate_observability.py` pins the format,
      escaping and outcome vocabulary directly. Moving those helpers removed
      four names and the `_MutationLog` class from the Skylos entrypoint rule;
      the contract test's pin shrinks with it. The review also asked that the
      two bootstrap tests share one engine fixture, which now creates and
      disposes each test's own SQLite engine, and that the API tests name
      statuses through `http.HTTPStatus` rather than bare numbers. The two
      documentation warnings are answered by a new "Estate management HTTP API
      (Task 2.5.2)" section in `docs/users-guide.md` and an "Estate management
      boundary" section in `docs/developers-guide.md`. All eight gates are
      green on the repaired tree: `test` 1496 passed, 17 skipped, interrogate
      100.0%, Ruff and Skylos clean, and `cs check` reports code health 10.00
      for both changed modules.
- [x] (2026-11-15) Answered the third hosted review of PR-B (`89aa30b`, review
      `5909375798`) in full. Its Unit Architecture error asked for five
      changes, and its documentation checks asked for the rest of the guides.
      Rendering and timing now live behind `MutationRecorder` in
      `ghillie/estate/observability.py`, which owns the record format, the
      outcome vocabulary, and an injectable clock defaulting to
      `time.perf_counter`; the record dataclasses keep only request fields and
      the start instant, the format strings and `%r` escaping are unchanged,
      and the service no longer measures anything. The importer factory and the
      catalogue parser join the recorder in
      `ghillie/estate/collaborators.py`, so `EstateManagementService` takes one
      `EstateCollaborators` value and a test can substitute a single seam. The
      pure translators moved to `ghillie/estate/translation.py` with the three
      user-facing messages, and the service records the outcome itself, using
      the translated error when a toggle failure has one. Query read-only tests
      now snapshot the estate, project, import, and Silver repository counts
      before and after `list_estates`, `get_estate_by_key`, and
      `list_repositories` (both the catalogue and Silver paths) and assert that
      no recorder line is emitted. The DDL placement is documented in the
      `StorageBootstrapMiddleware` docstring and the developers guide: the ASGI
      lifespan hook is the one point every driver awaits before accepting
      requests, while the composition root still decides whether it runs.
      The Skylos entrypoint pin shrinks from nine service helpers to the five
      pure mappers that remain, and gains a method rule for `MutationRecorder`:
      the service calls the recorder through an injected instance attribute,
      which the analyser's liveness graph does not follow, so
      `begin_mutation`, `begin_toggle`, `record_mutation`, `record_toggle` and
      `_elapsed_ms` are declared entry points, with the verified callers named
      in the rule's reason. The documentation additions are a start-up
      warning, schema-bootstrap section, `curl` examples, and completed
      environment and runtime tables in `docs/users-guide.md`; a 2.0.0 estate
      API section in `docs/migration-guide.md`; middleware, Hecate placement,
      and the recorder/collaborator design in `docs/developers-guide.md`; and
      the corrected route conditions plus labelled D13 and D14 decision records
      in `docs/ghillie-design.md` §8.4.
- [x] (2026-11-15) Closed CodeRabbit's follow-up assessment of that round.
      The users-guide import example was invalid: a project without
      `components` cannot parse, because `ghillie/catalogue/models.py` requires
      the field. The worked example now shows a complete catalogue and builds
      the request body with `jq --rawfile`, so the newlines are encoded rather
      than hand-escaped. The migration guide now records the
      specification change it previously denied: `specs/openapi.yml` at the
      base revision declared a placeholder `ApiKeyAuth` header scheme that no
      route enforced, and 2.0.0 replaces it with `BearerAuth`. The read-only
      tests no longer rely on row counts alone, which cannot see an update that
      leaves the counts unchanged: `record_statements` and `data_writes` in
      `tests/unit/estate_test_helpers.py` capture the SQL the test database
      runs, and both query suites assert that no data-modifying statement ran
      while asserting the capture is non-empty so the check cannot pass
      vacuously. A probe that updated one estate's name inside the capture
      failed with `a lookup must not write: ['UPDATE estates SET name=?,
      updated_at=?']` while the row counts stayed equal, so the assertion
      detects exactly what the counts miss.
- [x] (2026-11-15) Corrected two claims CodeRabbit's re-assessment found in
      the estate documentation. `docs/users-guide.md` called its import
      catalogue "the smallest catalogue the schema accepts" and said every
      component names its repository; `ghillie/catalogue/models.py` makes
      `Component.repository` optional, so the example is now described as an
      example and the prose says a component names a repository when it has
      code to track. `docs/migration-guide.md` claimed the estate routes are
      "the first to require a credential"; `BearerTokenMiddleware` protects
      every route except the two probes, but only when `GHILLIE_API_TOKEN` is
      set, so the guide now says authentication is optional and that a
      configured token also covers the report route that already shipped.
      Both replacements were checked against the base revision: the report
      route exists at `54e4436`, and `specs/openapi.yml` at that revision
      declares `ApiKeyAuth` with no route enforcing it.
- [x] (2026-11-15) Closed the two findings from the full review of `f7deecb`.
      The bootstrap guarantee was false for one table: `init_all_storage` calls
      `init_gold_storage`, which runs `_ensure_report_metric_columns` and
      issues `ALTER TABLE reports ADD COLUMN` for telemetry columns an older
      database lacks. `docs/ghillie-design.md` and the schema-bootstrap section
      of `docs/users-guide.md` now state that exception and its ALTER
      privilege, and keep the create-only description for every other table.
      `data_writes` in `tests/unit/estate_test_helpers.py` was a first-word
      check, so `/* audit */ UPDATE ...` and a `WITH ... UPDATE` both read as
      writes-free. It now strips leading `--` and `/* ... */` comments and
      allow-lists the keywords it can prove are reads (`select`, `values`,
      `pragma`, `explain`), so any form it cannot classify — a `WITH` clause, a
      blank statement, an unknown verb — counts as a write and the read-only
      checks fail closed. The regression cases live in
      `tests/unit/test_estate_test_helpers.py` and were observed failing against
      the old filter before the fix.
- [x] (2026-11-16) Closed review `5913322290` on PR-B. The two inline
      findings were real write forms the read-only filter missed:
      `PRAGMA user_version = 7` and `PRAGMA journal_mode(WAL)` change
      connection or database state, and `EXPLAIN ANALYZE UPDATE ...` executes
      the statement it explains on PostgreSQL. Read pragmas are now
      allow-listed by name, an `=` argument marks an assignment, and `EXPLAIN`
      is not a read keyword. The three regressions were observed failing
      against the old filter first.
- [x] (2026-11-16) Reconciled the two failed pre-merge rows. The Domain
      Architecture row's five items: `MAX_REQUEST_BODY_BYTES` moved to
      `ghillie/api/estate/resources.py` as an HTTP transport limit;
      `MAX_PAGE_OFFSET` restated as a domain ceiling with the storage range
      enforced in `ghillie/catalogue/queries.py`; the port's YAML text
      justified in `ghillie/estate/ports.py`; every `sqlalchemy.exc` import and
      registry failure classification moved to the new
      `ghillie/estate/persistence.py`, classified `outbound_adapter`; and the
      per-estate lock qualified as an in-process guarantee in the developers
      guide. The Developer Documentation row: the design document's module
      tree re-roots at `ghillie/`, gains an estate-layer component bullet and
      decision records D9, D13, D14, D16, D17, D21, D22 and D32.
- [x] (2026-11-16) Cleared the CodeScene gate. The two new files scored 9.38
      (`Overall Code Complexity` for `persistence.py`, `Code Duplication` for
      its test). Each persistence function now states its store call and a
      pure translator, with one wrapper that raises the translated error from
      the original; the two catalogue-read tests became one parametrized test.
      Both files score 10.00 under `cs review`.
- [x] (2026-11-16) Gate evidence for the above: all eight gates ran
      sequentially on the candidate; `check-fmt` first flagged mdtablefix
      drift in the two edited Markdown files and `lint` first flagged two
      undocumented nested functions, both fixed and the affected gates re-ran
      green; `test` reported 1531 passed and 17 skipped, and
      `check-architecture` printed `hecate: architecture check passed`.
- [x] (2026-11-16) Closed the six inline findings from the review posted at
      08:20Z on head `baf4a1b`; all were documentation claims that had drifted
      from the code. Each was checked against the source before editing. The
      per-estate lock is now
      described as one lock table per `EstateManagementService` instance rather
      than an in-process guarantee, because `_locks` lives on the instance.
      `IntegrityError` mapping is stated per operation: an import or registry
      projection yields `EstateConflictError`, while an ingestion toggle, whose
      translator recognizes only `RepositoryNotFoundError` and outages, yields
      `StorageUnavailableError`. The observability paragraph distinguishes the
      estate-keyed import and sync records, whose details are counts or an
      error summary, from the toggle record, which names owner and name and has
      no commit or dry-run field. The catalogue-import request value now says
      the request object stops at the service, which passes the parsed
      catalogue and metadata separately. The port's `Notes` keeps the
      domain-parsing rationale but drops the false claim that the importer
      stores the raw document; `CatalogueImportRecord` holds only the estate
      and the commit.
- [x] (2026-11-16) Gate evidence for that repair: all eight gates ran
      sequentially on the working tree. `check-fmt`, `check-architecture`,
      `typecheck`, `lint`, `test`, and `nixie` were green, with `test`
      reporting 1531 passed and 17 skipped. `spelling` first failed on the
      -ise spelling of `recognize` in this file, which the oxendict rule
      rejects; after correcting it, `spelling`, `markdownlint`, and `check-fmt`
      re-ran green over the 59 Markdown files.
- [x] (2026-11-19) Added the HTTP end-to-end suite to PR-B under D33:
      `tests/e2e/__init__.py`, `tests/e2e/conftest.py` and
      `tests/e2e/test_estate_management_e2e.py`, plus the `e2e` marker in
      `pyproject.toml`. The three tests start the packaged runtime against a
      fresh SQLite database with `GHILLIE_DB_BOOTSTRAP=create-all` and a
      configured bearer token, then assert the open `/health` and `/ready`
      probes, the `401` envelope for an unauthenticated `GET /estates`, and an
      authenticated import, list, sync and ingestion toggle whose result a
      second client reads back. All three passed on the working tree.
- [x] (2026-11-20) Closed the two inline findings from the review of
      `0f26aef`. The e2e modules now name statuses through the standard-library
      `http.HTTPStatus` enum instead of `httpx.codes`, matching the repository's
      coding guideline and the API tests. The journey now reads the listed
      repository before the PATCH and asserts `ingestion_enabled` is true, then
      asserts the PATCH response's `changed` is true, so the second client's
      read proves a transition rather than a value that was already there.
      Both changes are in e2e tests, and `uv run pytest tests/e2e -v` passed
      three tests on the working tree. The repair also answers the standing
      Observability row by its third option: a new "Metrics and tracing
      decision" subsection in `docs/ghillie-design.md` records D27, the
      intended metric shape and labels, the exclusion of unbounded identifiers,
      and the #219 dependency that must settle the platform first. The hosted
      check's follow-up asked that the subsection name it explicitly, so it now
      names the Observability pre-merge check as the record's reason and
      explains why options 1 and 2 are the deferred work itself.
- [x] (2026-11-20) Delivered the Observability row's first remediation option.
      The hosted check separates the logging part, which it accepts, from the
      metrics and tracing parts, which it did not; its third option, a
      design-doc record, had already been taken. The row's own latest wording
      then asked that the record stop claiming metrics need a platform where
      the log-event convention applies, so the events themselves are now
      delivered. `ghillie/api/estate/observability.py` owns a bounded
      `operation`, `outcome`, and `status_class` vocabulary, and
      `EstateOutcomeMiddleware` records exactly one `estate.http.outcome` line
      per request. The middleware is registered first in
      `ghillie/api/app.py::_build_middleware`, so its response hook runs last
      and sees the status the client receives after the session middleware
      settles. Falcon calls that hook even for a request an earlier request
      hook rejected, so the path fallback attributes a pre-routing 401 to the
      endpoint addressed. Unit tests pin the vocabulary and the capture shape;
      app-level tests cover a 200, a 400, a 503, and a 401 through the real
      application. The design doc's "Metrics and tracing decision" subsection
      now separates the delivered events from the still-deferred exporter,
      duration histogram, and spans, and the users' and developers' guides
      document the event. Spans and an external metrics pipeline stay with
      #219.
- [x] (2026-11-21) Reconciled the round-four review of `f95f0d1` and the four
      failed pre-merge rows. Three inline findings were valid and are fixed:
      the pre-routing fallback in `operation_for` now collapses repeated
      leading slashes the way Falcon's router does, so an unauthenticated
      `//estates` is attributed to `list_estates` instead of emitting no
      event; the developers' guide and the users' guide now state that
      femtologging's bounded queue can drop a record, and that the failure
      alert needs `GHILLIE_LOG_LEVEL` to admit ERROR records. The module
      docstrings for `ghillie/catalogue/validation.py` and
      `ghillie/registry/errors.py` now name their callers, closing the
      Module-Level Documentation row. The Testing row's property ask is met by
      Hypothesis tests over `data_writes` (a statement that passes the filter
      cannot write, and a pragma call form tracks its bare getter) and the
      64-level YAML depth guard (every depth up to the limit reaches the schema
      check, every depth beyond it is rejected). The Domain Architecture row's
      port decomposition contradicts the composition recorded in
      `docs/ghillie-design.md` and EP-M2, and it changes the port contract
      PR-C builds on, so it is proposed as issue #233; the Observability
      remainder (spans) stays with D27 and #219. Both rows are dispositioned
      with that evidence in the reconciliation comment.
- [x] (2026-11-21) Strengthened the property tests and corrected wording after
      the review's own assessment of `91fe39e`. `ghillie/catalogue/storage.py`
      declares project and component names as `String(255)`, so the
      `validation.py` docstring now attributes those limits to the catalogue
      tables and the repository segment and branch limits to both
      `catalogue_repositories` and the Silver `repositories` table. The depth
      boundary is pinned to literal 64 and 65, with a guard test that fails if
      `_MAX_YAML_DEPTH` moves, and the properties now cover flow sequences,
      flow mappings, and mixed forms. The pragma properties use an
      independently listed verified-getter set, plus an unverified generator
      over the whole name alphabet rather than a `zz_` prefix. The lock wording
      in `docs/developers-guide.md`, `docs/ghillie-design.md`, and
      `ghillie/estate/service.py` now says one service instance in one worker
      in one replica. The Domain Architecture deferral to #233 and the
      Observability deferral to #219 stand, with the waiver left to the
      maintainer.
- [x] PR-C, EP-M4: CLI commands, rendering, and error mapping.
  - [x] (2026-11-05) Red artefacts written:
        `tests/unit/cli/harness.py` and `conftest.py` (a shared fake control
        plane built on `httpx.MockTransport`), `test_estate_commands.py`
        (later split into `test_estate_import_commands.py`,
        `test_estate_sync_commands.py`, `test_estate_list_commands.py`,
        `test_estate_repo_commands.py`, and `test_estate_error_mapping.py`),
        `test_estate_output_snapshots.py`, `test_estate_token_redaction.py`,
        `test_cli_import_closure.py`, and additions to `test_output.py`. The
        first run failed at import because `ghillie.cli.commands.estate` had
        no `MAX_REQUEST_BODY_BYTES` or `NEW_ESTATE_KEY_PATTERN`.
  - [x] (2026-11-05) Green: `control_plane` gained the `ControlPlaneError`
        taxonomy, the D7 envelope reader, and `request_json`, which quotes
        each path segment, serializes a body exactly once, and maps timeout,
        transport, HTTP, and malformed-success responses; `output` gained
        `render_collection`, `render_document`, and `render_error`, with
        `table` output aligned and the full document emitted for `json` and
        `yaml`; `commands/estate.py` now performs all five verbs, applies D2,
        D4, D5, D6, D16, and D20, rejects bad local input with exit `2`, and
        prints the hint table plus the `SKIPPED` announcement. The two service
        constants are duplicated under O6 with an equality test against
        `ghillie.estate.models`.
  - [x] (2026-11-05) Focused suites green: 111 tests in `tests/unit/cli`
        including 10 syrupy snapshots. `ruff check` and `ruff format --check`
        are clean. `ty` initially reported 23 diagnostics, all in the new
        tests: the fixture factory's `**kwargs: object` could not satisfy the
        harness constructor, the mocked client factory used `object`
        parameters, and `pytest.CaptureResult` is not exported. The factory
        now binds `transport` with `functools.partial`, the fixture exposes an
        explicit keyword signature, and the error helper takes the standard
        error text; `ty check` is clean.
  - [x] (2026-11-05) Milestone CodeRabbit CLI review against
        `origin/2-5-2-estate-management-apis-b` covered all 12 committed paths
        and raised two findings. The major finding was valid: `estate repo
        set` ignored the root `--dry-run` and sent a live PATCH. Because the
        ingestion endpoint has no dry-run parameter, the command now refuses
        locally with `dry_run_unsupported` and exit `2`, matching the D20
        amendment. The trivial finding was also valid: the BOM test wrote a
        raw U+FEFF; it now uses the visible `\ufeff` escape. A new unit test
        asserts the refusal sends no request.
  - [x] (2026-11-05) A second milestone review of `e59b4f1` re-examined the
        repaired work and raised eight findings, all valid and repaired in the
        same commit. The shared `catalogue_file` fixture moved to
        `tests/unit/cli/conftest.py`; `ControlPlaneClient.request_json` now
        types its method as `http.HTTPMethod`; `_format_value` uses structural
        pattern matching; the three renderers gained NumPy-style parameter and
        return sections; `httpx.RequestError` (not only `ConnectError`) became
        the transport branch with a parametrized test over redirect and
        decoding errors; the redaction test split the bearer and URL-credential
        cases because `httpx` replaces a bearer header with basic auth when the
        URL carries credentials; `estate repo set` gained its dry-run refusal
        test; and the BOM literal became `\ufeff`. A third review then raised
        one stylistic finding — the `catalogue_invalid` hint said "listed
        above" although table output prints `Hint:` before `Issue:` — and the
        wording became "Fix the listed catalogue issues".
- [x] PR-C, EP-M5: behavioural, snapshot, and end-to-end coverage.
  - [x] (2026-11-05) Red artefacts written before the harness:
        `tests/features/estate_management.feature` (nine scenarios covering
        import, skipped re-import, dry run, sync and list, a disabled
        repository surviving re-sync, unknown estate, invalid catalogue,
        unknown repository toggle, and invalid pagination),
        `tests/features/steps/test_estate_management_steps.py`,
        `tests/helpers/runner_transport.py`, and `tests/e2e/` (`conftest.py`
        plus `test_estate_management_e2e.py`).
  - [x] (2026-11-05) The in-process harness builds a SQLite engine with
        `StaticPool`, initializes storage, wires
        `EstateManagementService` into `create_app`, and patches
        `ghillie.cli.control_plane.httpx.Client` with `functools.partial` so
        every command sends through `RunnerTransport`. `RunnerTransport`
        re-wraps the ASGI response in a fresh synchronous `httpx.Response`;
        returning the async response directly made the sync client raise
        `StreamConsumed`. The e2e fixture starts the packaged runtime on a free
        port with a clean environment, waits for `/estates` to answer, runs the
        console script over real HTTP, and repeats key calls with raw `httpx`
        to prove the wire contract.
  - [x] (2026-11-05) Focused evidence: nine BDD scenarios pass, the e2e test
        passes in 6.19s, and the full gate run at `e59b4f1` reported 1514
        passed, 11 skipped, and 12 snapshots in 124.83s. The `e2e` marker is
        registered in `pyproject.toml` so `-m "not e2e"` opts out.
- [x] PR-C, EP-M6: documentation, roadmap, and final gates.
  - [x] (2026-11-05) Documentation updated to match behaviour: the users' guide
        gained "Estate management through the CLI and API (Task 2.5.2)" with
        the five endpoints, request and response examples, dry runs, toggle
        rules, the `repositories_left_disabled` and `repositories_conflicted`
        semantics, a `jq` bulk re-enable recipe, the error-code table, and the
        start-up variables; the CLI specification's estate section was
        rewritten from its 2.5.1 placeholders and gained the D7 envelope and
        code table; the design document gained §8.5 and an updated §8.4 module
        tree; the developers' guide gained the adapter, error-vocabulary,
        msgspec, `RunnerTransport`, and `e2e` guidance; the gap analysis marks
        estate configuration met; the roadmap marks Task 2.5.2 done and
        carries D15 into Task 2.5.5.
  - [x] (2026-11-05) The third review's `catalogue_invalid` hint was reworded
        and its snapshot and documentation updated. Final gates on the
        complete working tree: `check-fmt`, `check-architecture`, `typecheck`,
        `lint` (Hecate, Ruff, Skylos), `test` (1514 passed, 11 skipped, 12
        snapshots, exit 0), `markdownlint` (58 files, 0 issues), `nixie`, and
        `spelling` all green.
  - [x] (2026-11-05) Hosted CodeScene review of PR-C reported code-health
        regressions in the new CLI tests, step definitions, and helpers. The
        repairs keep behaviour and coverage unchanged: the 915-line
        `test_estate_commands.py` is split by concern into
        `test_estate_import_commands.py`, `test_estate_sync_commands.py`,
        `test_estate_list_commands.py`, `test_estate_repo_commands.py`, and
        `test_estate_error_mapping.py`, with shared documents in `payloads.py`;
        the CLI harness constructor takes the resolved config whole; table
        rendering is split into cell, width, alignment, body, and meta-line
        helpers; `control_plane.py` gains a `ControlPlaneResponse` value and
        narrows `ControlPlaneError` construction; the BDD import steps share an
        `_ImportSpec` and `_register_import`/`_register_import_and_sync`
        factories, which pass `stacklevel=2` so pytest-bdd registers the step
        in the module namespace, typed by a `_StepRegister` protocol; the e2e
        journey and the snapshot helpers are decomposed into named steps; and
        the redaction case bundles its three secrets in a `NamedTuple`.
        `cs delta origin/2-5-2-estate-management-apis-b` reports no issues in
        the checked changes, and the focused estate suites pass (129 tests,
        10 snapshots). The gate evidence is recorded in the entry below.
  - [x] (2026-11-05) PR-C was rebased onto PR-B's head `6903e14`, which
        carries the deterministic O4 proof. The only conflict was this
        ExecPlan's Progress section; both sides were kept, with the PR-B O4
        entry above the EP-M4 entry. The PR-C scope-tolerance exception is
        recorded as D25 (30 files, 4,746 additions, 136 deletions: 4,610 net),
        and D23's comparison figures were refreshed to PR-B's current head.
        The gate evidence is recorded in the entry below.
  - [x] (2026-11-05) Hosted ExecPlan assessment r1
        (`ghillie-2-5-2-pr217-execplan-20261105-r1`) found one correctness
        defect and four gaps, all closed:
        - A status below 400 was treated as success, so a 302 with a JSON body
          was rendered and the command exited 0. Success is now exactly 2xx
          (`_HTTP_SUCCESS_MIN` and `_HTTP_SUCCESS_MAX_EXCLUSIVE`), and 302 and
          307 regression rows assert exit 3 and a non-empty hint.
        - The bulk re-enable recipe now collects every page before applying
          toggles, and gives the last sync's `repositories_left_disabled` as
          the alternative.
        - The O4 client matrix gained `invalid_input`,
          `unsupported_media_type`, `method_not_allowed`,
          `registry_sync_failed`, `internal_error`, and the two redirect rows.
        - The developers' guide and design §8.5 now name `EstateManagement`,
          describe the CLI-to-HTTP boundary, and align the decision references
          with this plan.
        - The roadmap's Task 2.5.5 names the import-time broker guard and the
          Helm `DATABASE_URL`/driver mismatches from D15.
        The `Artefacts and notes` section is complete, including the e2e
        transcript, the seeded-mutation results, and the `estate list`
        first-page limitation.
  - [x] (2026-11-05) Branch C was rebased onto PR-B's new head `367327c`.
        `check-fmt`, `check-architecture`, and `typecheck` passed at the parent
        `05e1a02`; `make lint` rejected two magic values, which became named
        constants. At `3b31e2c`, `lint`, `test` (1538 passed, 11 skipped, 94
        warnings, 12 snapshots), `markdownlint` (58 files, 0 issues), `nixie`,
        and `spelling` passed sequentially (logs `/tmp/gate-C2-*.out`). This
        final paragraph is a Markdown-only change, so the same `check-fmt`,
        `markdownlint`, `nixie`, and `spelling` gates cover it.
  - [x] (2026-11-05) The r2 assessment confirmed the five r1 areas and found
        two residual documentation statements, both corrected: §8.4 named
        `EstateManagementPort` where the implemented protocol is
        `EstateManagement`, and the developers' guide claimed the CLI reads
        `field` and `max_bytes` when it reads only `code`, the description, and
        `issues`. The CLI still carries an unknown server code with a fallback
        hint, so no client change is needed for a new code.
  - [x] (2026-11-06) The EP-C-R5 assessment found two gaps, both closed: the
        users' guide and ExecPlan now limit the legacy-key HTTP workaround to
        routable keys and record the `/` exception, and
        `test_estate_key_with_encoded_slash_is_not_found` (PR-B) pins the
        route miss. EP-C-R6 then found the seeded-mutation table still named
        the field-update mutation; the O1 row now names the policy mutation
        that failed, and the text records that the field-update mutation
        passed.
  - [x] (2026-11-06) PR-B corrected its ExecPlan Progress entry to record the
        eight-gate pass at `95c7886`; branch C was then rebased onto that head
        (`27c0efd`). `check-fmt`, `markdownlint`, `nixie`, and `spelling`
        passed at the rebased head `ca2a258` (logs
        `/tmp/gate-C-ca2a258-*.out`). This entry is a Markdown-only change, so
        the same four gates cover it.
  - [x] (2026-11-06) PR-B then corrected the EP-M3 outcome, which had named
        `code`, `message`, `status`, and `issues` instead of the implemented
        `title`, `description`, and `code`, and branch C was rebased onto that
        fix (`1039e19`). `git diff 6efa4e7 1d573ab` names only the ExecPlan;
        the four Markdown gates cover the rebased delta at `1d573ab`.
  - [x] (2026-11-06) PR-B then rebased onto the corrected PR-A head and
        published `aa841f8`; branch C was replayed onto it, giving 19 replayed
        commits and the decision order D24, D25, D26, D27. All eight gates
        passed sequentially at `a096bf5`: `check-fmt`, `check-architecture`,
        `typecheck`, `lint`, `test` (1539 passed, 11 skipped, 0 failed, 94
        warnings, 12 snapshots), `markdownlint` (58 files, 0 issues), `nixie`,
        and `spelling` (logs `/tmp/gate-C-a096bf5-*.out`). This entry is a
        Markdown-only change, so the same four Markdown gates cover it.
  - [x] (2026-11-06) PR-A then repaired the hosted CodeScene finding and
        PR-B was rebased onto it, so branch C was replayed onto PR-B's
        `94398e0`: 20 replayed commits, one plan conflict resolved by keeping
        the D28 paragraph, and decision order unchanged.
  - [x] (2026-11-06) PR-A then corrected the unowned-row limit provenance at
        `d6356b7` and PR-B was replayed onto it, so branch C was replayed onto
        PR-B's `747d6dc`. The replay applied cleanly and changed only this
        plan; PR-C's own commits are unchanged.
  - [x] (2026-11-19) PR-B answered its six hosted review findings and published
        `803a2bf`, so branch C was replayed onto it from the exclusive
        boundary `747d6dc`. All 23 commits were replayed. Four conflict sites
        were resolved: the `_api_placeholder` deletion and its blank lines in
        the CLI, this plan's EP-M4 Progress block and D20/D21 decision
        records, and the design document. The design resolutions keep PR-B's
        "Current implementation" paragraph, package tree, and shared-envelope
        error-handler bullet, adopt branch C's corrected §8.5 architecture
        wording (the CLI is a separate client adapter), and keep the fuller
        decision list that names D10 and D15. The replay also dropped a
        `# weave:` hint line that the merge driver had appended to
        `ghillie/cli/commands/estate.py`. `git range-diff 747d6dc..e2144af
        803a2bf..5ea16f1` reports identity apart from the resolutions above,
        and the reference to `EstateManagementPort` survives only in this
        plan's record of the corrected finding.
  - [x] (2026-11-19) PR-B answered its last unresolved thread, the lock-table
        guarantee wording, and published `ae63172`; branch C was replayed onto
        it from the same exclusive boundary `747d6dc`. The 27 C-owned commits
        reapplied cleanly with no conflict, and the lock paragraph now carries
        PR-B's wording. That replay exposed three defects that exist only
        because PR-B's review repairs moved shared resources: the CLI test
        imported `MAX_REQUEST_BODY_BYTES` from `ghillie.estate.models` after
        it had moved to `ghillie.api.estate.resources`, eight test helpers had
        no docstring once interrogate covered them, and the resulting CLI test
        import block was unsorted. Each was repaired in its own commit (D13's
        duplication rationale is unchanged; the test now pins the two copies
        to the moved constant). All eight gates then passed sequentially at
        `45e8aee`: `check-fmt`, `check-architecture`, `typecheck`, `lint`
        (including Skylos, which the earlier Ruff failure had hidden), `test`
        (1629 passed, 17 skipped, 12 snapshots), `markdownlint` (59 files, 0
        issues), `nixie`, and `spelling` (logs `/tmp/gate-C-45e8aee-*.out`).
        Branch C was force-pushed with lease from `e2144af` to `45e8aee`, and
        the refreshed tracking ref and `ls-remote` both report `45e8aee`.
  - [x] (2026-11-19) The hosted Module-Level Documentation pre-merge check
        named two modules whose docstrings no longer described their contents:
        `ghillie/api/factory.py` covered only `build_reporting_service`, and
        `ghillie/catalogue/loader.py` covered neither loader. PR-B published
        the corrected docstrings as `1951d01`, and branch C was replayed onto
        it from the exclusive boundary `ae63172`; all 29 C-owned commits
        reapplied cleanly and `git range-diff ae63172..0e394e4
        1951d01..dc494fc` reports identity.
  - [x] (2026-11-19) The hosted Testing (Unit And Behavioural) pre-merge check
        required an end-to-end journey inside PR-B's own range and refused the
        stacked deferral to PR-C, so PR-B gained an HTTP end-to-end suite
        (`tests/e2e/{__init__,conftest,test_estate_management_e2e}.py`) and
        published it as `0f26aef` under D33. Branch C was replayed onto it
        from the exclusive boundary `1951d01`. Five of the 30 C-owned commits
        differ from their originals, all through the e2e merge: commit 1 keeps
        the new D33 progress bullet alongside the checked EP-M4 entry; commit 3
        adds only the CLI delta, because the harness, the `e2e` marker and the
        HTTP journey already exist in the base; commit 6 differs only in hunk
        context, shifted by the developers' guide's new e2e section; commit 7
        no longer refactors `test_estate_management_e2e.py`; and commit 22
        keeps the six-field `GhillieServer`. The merged harness keeps PR-B's
        bearer-token server and adds `CliResult` and `run_cli`, which hands the
        CLI `GHILLIE_AUTH_TOKEN` so the CLI journey crosses the same
        authenticated boundary. C's CLI journey now lives in
        `tests/e2e/test_estate_cli_e2e.py`; its `_assert_wire_contract` was
        dropped because PR-B's journey in
        `tests/e2e/test_estate_management_e2e.py` proves the same wire
        contract over raw `httpx`. The gates
        at `26889a2` found two replay artefacts, a surviving `# weave:` line
        and a missing trailing newline, repaired in `0adfb96`. All eight gates
        then passed sequentially at `0adfb96`: `check-fmt` (318 files, 59
        Markdown files unchanged), `check-architecture`, `typecheck`, `lint`
        (including Skylos), `test` (1632 passed, 17 skipped, 12 snapshots, all
        five e2e tests green), `markdownlint` (59 files, 0 issues), `nixie`,
        and `spelling` (logs
        `/tmp/<gate>-ghillie-2-5-2-estate-management-apis-c-repair.out`).
- [x] (2026-11-21) Hosted review reconciliation on PR-C after its restack onto
      the merged PR-B landing `55a9a58`. Fourteen inline findings were
      verified against the code: ten were valid and repaired, one was stale
      (`httpx.codes` had already given way to `http.HTTPStatus` in
      `tests/e2e/conftest.py`), and three were answered without the proposed
      edit. The CLI now rejects a page whose `items` is missing, is not a
      list, or holds a non-object, taking the `invalid_response` path with
      exit `3` instead of raising `TypeError` or reporting a false empty
      success (`test_estate_list_rejects_a_malformed_page`). Dot-only estate
      keys are percent-encoded per segment, because `quote(..., safe="")`
      leaves `.` and `..` to the HTTP client's normalization — a `..` key
      turned `/estates/../repositories` into `/repositories`
      (`test_repo_list_encodes_a_dot_only_estate_key`). The catalogue loader
      now translates the `KeyError`, `TypeError`, and `OverflowError` that
      ruamel's constructors raise for an invalid `!!bool`, an unhashable
      mapping key, and a timestamp past year 9999, so a crafted upload to
      C's import endpoint returns the documented `422` instead of a `500`
      (`test_parse_catalogue_text_rejects_constructor_failures`). Test
      hygiene: the e2e table probe closes its SQLite handle with
      `contextlib.closing`, and the BDD fixture registers cleanup around
      construction and tears down client, engine, and runner through nested
      `finally` blocks. Documentation was corrected in four places: D22 now
      says the service unpacks the request, the design document separates the
      registry-sync `500` from the `503` outages, the CLI specification gives
      the real `--estate-name` default, and the users' guide keeps the bearer
      token out of argv, uses `mktemp`, aborts on a failed page, and no
      longer claims the inactive listing recovers a capped preview.
- [x] (2026-11-21) Closed the round-five review and its pre-merge rows. The
      CLI now rejects an offset above the service's `MAX_PAGE_OFFSET` locally
      with exit `2`, and the acceptance test drives the parser so the bound
      cannot be bypassed; mutants at the ceiling minus one and plus one each
      fail a test. The success rule is pinned as exactly 2xx, and a bodyless
      `204` is a separate case that reports `invalid_response` rather than an
      empty document. Three invariants are Hypothesis properties: catalogue
      text either parses or raises `CatalogueValidationError`; a quoted path
      segment decodes back to itself, carries no raw slash, and is never
      dot-only; and the CLI key gate accepts exactly what
      `validate_new_estate_key` accepts. The e2e references and gate evidence
      name the run that produced them, the design document states
      `PRESERVE`/`DISABLE_INACTIVE`/`DISABLE_REMOVED`, and the re-enable recipe
      stops on failure and warns that concurrent toggles or syncs can shift a
      page. D36 then moved `NEW_ESTATE_KEY_PATTERN` and `MAX_PAGE_OFFSET` into
      `ghillie.common.estate` so the CLI, service and models share one
      definition without the CLI importing `ghillie.estate`.
- [x] (2026-11-21) Split the CLI command unit after the Unit Architecture
      pre-merge row. `commands/estate.py` now holds only the Cyclopts commands
      and their parameter annotations; `estate_input`, `estate_view` and
      `presentation` hold the validation and file I/O, the rendering, and the
      hint and exit-code policy (D37). `control_plane.parse_page` validates a
      collection response before rendering, `CommandContext.client_factory`
      and `main(client_factory=...)` replace the module-level `httpx.Client`
      patch in the unit harness and the BDD fixture, and each new unit has its
      own focused tests.

## Surprises & discoveries

- Observation: registry sync resets operator toggles. Evidence:
  `ghillie/registry/sync.py` `_update_silver_repository` includes
  `("ingestion_enabled", cat_repo.is_active)` in its field updates. Impact:
  EP-M1.
- Observation: the deployed process cannot import its own application without
  a broker. Evidence:
  `env -u GHILLIE_ALLOW_STUB_BROKER uv run python -c
  "import ghillie.api.factory"`
  raises `RuntimeError: No Dramatiq broker configured` from
  `ghillie/catalogue/importer.py`; the panel reproduced the same failure for
  `import ghillie.api.app` through `ghillie/reporting/__init__.py` importing
  the reporting actor. Impact: health-only mode is affected too; deferred to
  Task 2.5.5 (D15).
- Observation: no production code path creates the Silver, Gold, or Bronze
  tables; `init_*_storage` is called only by tests and by the catalogue
  Dramatiq job. Impact: D13.
- Observation: the runtime requires `GHILLIE_STATUS_MODEL_BACKEND` whenever
  `GHILLIE_DATABASE_URL` is set, because `build_reporting_service` calls
  `create_status_model()`. Impact: D13 decouples estate routes from reporting
  configuration.
- Observation: the catalogue YAML has no `active` field; the importer never
  writes `RepositoryRecord.is_active`, so `False` is reachable only by direct
  database writes, yet an existing test requires sync to honour it.
- Observation: re-importing without `--estate-name` renames the estate to its
  key and clears its description (`ghillie/catalogue/importer.py`
  `CatalogueImporter.__init__` and `_ensure_estate`). Impact: D18.
- Observation: Falcon decodes `%2F` before routing, so an estate key
  containing `/` misses the route and receives Falcon's default `404`; it never
  reaches validation. Impact: D16 and the error contract.
- Observation: `ghillie/registry/ingestion.py` `set_ingestion_enabled`
  already reports whether the state changed, and the docstrings of
  `enable_ingestion` and `disable_ingestion` in `ghillie/registry/service.py`
  misdescribed the return value. Impact: corrected in EP-M1.
- Observation: the old sync loaded only this estate's and unowned rows, so a
  catalogue slug already owned by another estate became an INSERT and failed
  the global unique `(github_owner, github_name)` constraint. Evidence: the O1
  machine's witness seed raised `sqlite3.IntegrityError`. Impact: EP-M1 adds a
  second, slug-scoped query so conflicts are visible rather than fatal.
- Observation: Hypothesis passes only the machine instance to a `@precondition`
  callable, never the rule's arguments. Impact: O1 keeps coarse preconditions
  and guards the chosen index inside each rule body; a guard that rejects the
  index is a no-op step.
- Observation: pull-request CI runs pytest through the shared
  `generate-coverage` action (`.github/workflows/ci.yml`), not `make test`.
  Impact: EP-M5 confirms the `e2e` tests run there.
- Observation: `/tmp` contains a stray `bisect.py`, so Python run with `/tmp`
  as its working directory cannot import the standard library. Impact: run
  scratch Python with `-I` from the repository root.
- Observation: `ty` matches Falcon middleware protocol members by parameter
  name, so an underscore-prefixed unused argument fails conformance, while the
  keyword-compatible name triggers Skylos's `SKY-U006`. Impact: the protocol
  keeps Falcon's names and the five arguments the bearer check cannot consume
  are declared as documented Skylos parameter entry points.
- Observation: Falcon's ASGI `App` annotates the scope as `dict[str, Any]`,
  while `httpx.ASGITransport` requires a `MutableMapping`. Impact: the
  chunked-body test casts at that boundary instead of weakening either type.
- Observation: `session_factory` starts a fresh py-pglite Postgres for every
  test, so fixture set-up alone costs about 26 seconds; under heavy host load
  pytest-timeout's 30-second default can expire during set-up before the test
  body runs. Impact: `test_estate_pagination` carries the plan's explicit
  120-second module timeout.
- Observation: Falcon routes an exception with no registered handler to its
  default 500, which bypasses the D7 envelope and emits only a `title`.
  Registering a domain handler set is therefore not "every failure type"; the
  catch-all `Exception` handler is required, and `falcon.HTTPError` handlers
  still win by method-resolution order. Impact: EP-M3.
- Observation: OpenAPI 3.1 aligns the Schema Object with JSON Schema
  2020-12, which has no `nullable` keyword, so `nullable: true` is silently
  ignored by validators; `type: [T, "null"]` is the portable form. Impact: the
  four optional response fields in `specs/openapi.yml`.
- Observation: the local CodeRabbit CLI reviews committed history, not the
  working tree, so review repairs must be committed before a re-assessment can
  cover them. Impact: the review loop for EP-M3.
- Observation: the O4 conflict proof raced two imports through
  `asyncio.to_thread(parse_catalogue_text, ...)`, and one full-suite run
  crashed an xdist worker with a native segmentation fault inside
  `msgspec._core` at `ghillie/catalogue/loader.py`'s `msgspec.convert` call.
  Evidence: the scrutineer's gate-5 log for PR-C head `0655461` (1 failed, 1529
  passed, 11 skipped); the same test alone passed ten times, and 200 fresh
  processes racing two threads through the first `msgspec.convert` of
  `Catalogue` did not reproduce it. Impact: the proof now replays the losing
  insert deterministically instead of racing, so O4 no longer depends on thread
  scheduling or on a concurrent parse. The crash remains unexplained and is
  recorded here rather than attributed to a cause the evidence does not
  support; if it recurs, capture a core dump before changing production code.

- Observation: the Silver schema permits an unowned row (`estate_id` null) that
  still carries a `catalogue_repository_id`. Because the policy treats a null
  `estate_id` as adoptable, and therefore as owned for its purposes, such a row
  falls through to the removal and update paths like an owned one. No normal
  production path that creates that state was identified: adoption applies only
  to unlinked rows, and creation always sets `estate_id`. One narrow limit
  follows. EP-M1 records it rather than adding a special case.
  - An ownership-only claim does not register as an update. D28 introduced this
    limit. `_claim_unowned_repository` mirrors the new `estate_id` onto the
    loaded row, so `_update_silver_repository` afterwards finds every field
    already equal. The claim commits, but `repositories_updated` does not
    increment and `last_synced_at` does not advance for that row. At the PR
    base the claim was unconditional and `_update_silver_repository` applied
    `estate_id` itself, so the same change was counted.
  - ~~The removal path judges ownership from the loaded view.~~ **Closed
    2026-11-09.** The removal write now carries the ownership condition, so a
    row another estate claimed after the load matches no row and is left
    untouched (D28). The stale view still decides *whether* a removal is
    attempted; it no longer decides what may be written.
  - ~~The removal count judges the enabled flag from the loaded view.~~
    **Closed 2026-11-09.** The same statement also requires
    `ingestion_enabled IS TRUE`, so a row another writer disabled after the
    load is neither counted in `repositories_deactivated` nor restamped
    (D28).
  - The left-disabled count and preview describe the loaded view.
    **Documented and pinned 2026-11-10.** They are observations of that view
    plus the sync's own writes, not a re-read of committed state: a locked
    re-read would undo the sorted single-pass order and still race a commit
    landing afterwards (D29).
    `test_a_concurrent_enable_is_not_reflected_in_the_left_disabled_report`
    holds the contract on PostgreSQL.
- Observation: three YAML documents pass the anchor and depth scan but still
  fail inside ruamel's constructors. Evidence with ruamel.yaml 0.19.1:
  `version: !!bool invalid` raises `KeyError: 'invalid'`, `? [[a]]` raises
  `TypeError: cannot use 'tuple' as a dict key`, and
  `9999-12-31T23:59:59.9999999Z` raises
  `OverflowError: date value out of range`. Impact: `parse_catalogue_text` now
  translates all three, and `tests/unit/test_estate_service.py` proves the
  service turns one of them into the documented catalogue rejection. The event
  scan cannot catch these, because they are properties of construction rather
  than of the event stream.

## Decision log

All decisions dated 2026-10-16 by the planning agent, revised after the
expert-panel review.

- D1, catalogue upload. `POST /estates/{estate_key}/catalogue-import` takes
  `application/json` body
  `{"commit_sha": str (1–64), "estate_name": str
  (1–255) | null, "catalogue_yaml": str}`.
  The 1 MiB limit applies to the HTTP request body (checked from
  `Content-Length` and while reading); the `413` body carries `max_bytes`. The
  CLI serializes the body once and checks those exact bytes, so the client
  check is advisory and no constant is shared. The server rejects documents
  containing YAML anchors or aliases, and parses in `asyncio.to_thread`. The
  response carries `skipped`, `skipped_reason` (`"commit_already_imported"` or
  `null`), `registry_sync_required` (`true` unless skipped or dry run), and
  `state: "succeeded"`. Rationale: the file is local to the operator;
  server-side paths are non-portable and a path-traversal hazard. Rejected: raw
  YAML body, server path, server-side git fetch (overlaps
  `GitCatalogueWatcher`, adds credential and request-forgery risk). The upload
  is the manual path; `GitCatalogueWatcher` remains the automated one.
- D2, synchronous operations. Import and sync complete within the request.
  `estate sync` drops `--wait/--no-wait`, and the specification removes
  `estate sync` from the run-state contract. Responses include
  `state: "succeeded"` so that a later asynchronous mode (`202` with a
  `run_id`) is an additive change. Rationale: both are single transactions well
  inside the timeout for MVP estates; a run resource without a status endpoint
  would be dishonest. Trigger for revisiting: sync p95 approaching the request
  timeout.
- D3, toggle ownership (recorded as ADR-005). Sync decides ingestion with two
  pure functions in `ghillie.registry.policy`. For a repository present in the
  catalogue: a new row, or an unlinked row (`catalogue_repository_id IS NULL`)
  being adopted, takes `catalogue.is_active` (`ADOPT`); a linked row of this
  estate keeps its state (`PRESERVE`) unless the catalogue marks it inactive
  (`DISABLE_INACTIVE`); a row owned by another estate is left untouched and
  reported (`CONFLICT`). For a linked row of this estate absent from the
  catalogue: `DISABLE_REMOVED`. Sync assigns `ingestion_enabled` only when the
  decided value differs, which narrows the lost-update window with concurrent
  toggles. Fail-closed applies to linked rows: sync never re-enables one. A
  repository removed and later re-added therefore stays disabled until an
  operator enables it, and the sync response lists such repositories in
  `repositories_left_disabled` (first 100 slugs plus a count). A toggle on an
  unlinked ad hoc row lasts only until adoption; this is documented. Rejected:
  an override column (needs migrations); unlinking removed rows (breaks
  `ghillie/evidence/project_service.py`, which joins on
  `catalogue_repository_id`); moving rows between estates (no safe ownership
  rule without estate deletion).
- D4, estate listing. `estate list` drops `--active/--inactive` (estates have
  no lifecycle state). `GET /estates` uses the same paginated envelope as
  repository listing and returns key, name, description, and latest import
  (`commit_sha`, `imported_at`). The query lives in a catalogue-owned module,
  `ghillie/catalogue/queries.py` (outbound adapter).
- D5, repository listing. `repo list` takes one `bool | None` parameter named
  `--ingestion-enabled/--ingestion-disabled`, with `--active/--inactive` as
  documented aliases (the specification's spelling); neither flag lists all.
  The query parameter `ingestion_enabled` accepts exactly `true` or `false`.
  Pagination: `limit` 1–500 (default 50), `offset` ≥ 0 (default 0); the
  response carries `has_more` (from a `limit + 1` look-ahead) and `next_offset`
  (`null` on the last page). Items reuse
  `ghillie.registry.models.RepositoryInfo` fields. The CLI validates `limit` and
  `offset` locally with `cyclopts.validators.Number` and exits `2` without a
  request.
- D6, toggles. `repo set` uses
  `Parameter(name="--ingestion-enabled", negative="--ingestion-disabled")`
  (required). `PATCH` accepts `application/json` or
  `application/merge-patch+json` with `{"ingestion_enabled": bool}`; `null`,
  strings, missing, or unknown fields return `400`; other media types return
  `415`. The response is `{"owner", "name", "ingestion_enabled", "changed"}`;
  repeating a toggle returns `changed: false`.
- D7, error contract. Every error body is
  `{"title", "description", "code"[, "field"][, "issues"][, "max_bytes"]}`.
  `code` is added to the three existing handlers (`repository_not_found`,
  `invalid_input`, `report_validation_failed`) and to a `falcon.HTTPError`
  handler (`not_found`, `method_not_allowed`, `unsupported_media_type`,
  `unauthorized`, `payload_too_large`). `issues` is always a list of
  `{"code", "message"}`; catalogue validation strings become
  `{"code": "catalogue_schema", "message": ...}`. RFC 9457 (problem details) is
  deferred to Task 2.6.3, which can negotiate it with `detail` mirroring
  `description`. The CLI writes errors to standard error as
  `{"error": {"code", "message", "hint", "status", "issues"?}}` in `json` and
  `yaml` modes and as readable lines in `table` mode, and exits `3`. JSON and
  YAML success output is the server document unchanged and is a contract; table
  output is not.
- D8, msgspec at the HTTP boundary. Request bodies decode into
  `msgspec.Struct` types with `forbid_unknown_fields=True` and `Meta` length
  constraints; responses encode from structs. The CLI decodes responses
  leniently. Compatibility rule: adding a response field is non-breaking;
  adding a request field needs the server upgraded first.
- D9, driving port. `ghillie.estate.ports.EstateManagement` is a
  `typing.Protocol` implemented by
  `ghillie.estate.service.EstateManagementService`, which composes
  `CatalogueImporter`, `RepositoryRegistryService`, and
  `ghillie.catalogue.queries`. The panel's alternative (methods directly on
  `RepositoryRegistryService`, concrete services in resources) was weighed: it
  saves about six files but couples the HTTP layer to catalogue and registry
  exceptions and leaves no single place for estate-key resolution, translation,
  locking, and logging. The port is kept because the task requires domain logic
  to be separated from adapters. The service stays a thin coordinator. This
  records the original PR-B implementation. Issue #233 supersedes its concrete
  collaborator choice after PR-B and PR-C landed. The service now accepts the
  `EstateCatalogue` and `EstateRegistry` driven ports. The composition root
  injects their storage adapters, and the HTTP decoder parses the upload before
  calling the service. For a successful decode, the request carries the start
  and elapsed interval. The runtime injects the same recorder on both sides to
  measure one D21 duration from decode start. Independent recorders combine
  elapsed intervals to avoid comparing unrelated clock origins. For a failed or
  cancelled decode, the HTTP adapter calls `record_pre_dispatch_failure` before
  returning control to the caller.
- D10, Vidai Mock is not used: no inference service is involved. The
  end-to-end test does not configure a status model at all (D13).
- D11, ADR-005 records D3 ("Registry sync preserves operator ingestion
  toggles"), because it changes operator-visible semantics and amends the
  registry design. Other decisions are recorded in `docs/ghillie-design.md`
  §8.5.
- D12, path naming. `catalogue-import` and `registry-sync` are kept as
  specified action sub-resources of an estate. Pluralizing them would imply
  persisted, addressable records that do not exist.
- D13, start-up decoupling and schema bootstrap. `ghillie/runtime.py` builds
  the estate service whenever `GHILLIE_DATABASE_URL` is set, and the reporting
  service only when `GHILLIE_STATUS_MODEL_BACKEND` is also set (an invalid
  value still fails fast); it logs the mode and registered route families. A new
  `ghillie/storage_bootstrap.py` provides `init_all_storage(engine)`; when
  `GHILLIE_DB_BOOTSTRAP=create-all` the app runs it from a Falcon
  `process_startup` lifespan hook. The default is off. It uses `create_all`,
  which only creates missing tables and is documented as single-replica and
  pre-migration. Rationale: the completion criterion forbids Python scripting,
  and the end-to-end test must exercise the operator path, not a test helper.
- D14, optional authentication. When `GHILLIE_API_TOKEN` is set, a middleware
  requires `Authorization: Bearer <token>` on every route except `/health` and
  `/ready`, compared with `hmac.compare_digest`; failures return `401`
  `unauthorized`. Unset means unauthenticated, as today, and a start-up warning
  is logged. The token is never logged.
- D15, deferred to Task 2.5.5: the import-time broker guard, the Helm
  environment-variable and driver mismatch, and worker-free start-up. The
  hand-off is written into `Outcomes & retrospective` and the roadmap's 2.5.5
  entry.
- D16, estate keys. Creating an estate (import) requires
  `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`; other endpoints accept any 1–64
  character key so that keys created earlier through Python stay reachable. The
  CLI pre-validates the import key with the same pattern and exits `2`; a test
  asserts the two patterns are equal. Keys containing `/` cannot be routed and
  surface as `not_found`.
- D17, concurrency and storage failures. The service serializes import and
  sync per estate with an in-process `asyncio.Lock` (single replica in MVP).
  `IntegrityError` maps to `409` `conflict`; connection-level
  `OperationalError` and `InterfaceError` map to `503` `storage_unavailable`.
  Descriptions never include SQL or driver detail; the cause is logged.
- D18, estate identity on re-import. When `estate_name` is `null`, the service
  passes the stored name, and `_ensure_estate` no longer clears the description
  on rename (catalogues carry no estate description).
- D19, delivery as three stacked pull requests: PR-A (EP-M1 and ADR-005),
  PR-B (EP-M2 and EP-M3), PR-C (EP-M4 to EP-M6). Each is a coherent plateau
  that passes every gate. The roadmap is marked done in PR-C.
- D20, dry runs. The root `--dry-run` option, already parsed into
  `ResolvedCliConfig.dry_run`, maps to `?dry_run=true` on import and sync. The
  service runs the operation in its transaction and rolls back, returning the
  counts it would have produced. `CatalogueImporter.import_catalogue` and
  `RepositoryRegistryService.sync_from_catalogue` gain keyword-only
  `dry_run: bool = False`. Rationale: the pre-mortem's most likely incident is
  importing the wrong file into a live estate. The ingestion PATCH has no
  dry-run parameter, so `ghillie estate repo set` refuses locally with
  `dry_run_unsupported` and exit `2` when the root option is set instead of
  silently applying the toggle. Amended after the EP-M4 milestone review showed
  that the command was sending a live PATCH under `--dry-run`.
- D21, observability. Each mutation logs one structured line through
  `ghillie.logging`: operation, estate key, commit, dry run, counts, duration,
  and outcome. Toggles also log the old and new state. For a registry sync, D31
  names the events and where they are emitted. Cancellation is a terminal
  outcome like any other: each of the three wrappers records
  `outcome=cancelled` from its own `except asyncio.CancelledError` clause and
  re-raises, because `CancelledError` derives from `BaseException` and the
  `except Exception` clause would otherwise leave a cancelled attempt with no
  record at all. The rendering itself lives in
  `ghillie/estate/observability.py`, following the pattern D31 set for registry
  sync: the `MutationRecorder` there owns the record format, the outcome
  vocabulary, and the clock, and the service only decides which outcome
  applies. Issue #233 supersedes the original `EstateCollaborators` wiring.
  Inject the recorder directly into the service and into the HTTP decoder. The
  decoder calls `ghillie.estate.observability.record_pre_dispatch_failure` on
  rejection, failure or cancellation. After dispatch the service owns the
  single terminal record.
- D22, catalogue-import request value. The port method is
  `import_catalogue(estate_key, request: CatalogueImportRequest)` rather than a
  five-argument signature. Keep the parsed catalogue, commit, optional estate
  name and dry-run flag together in the frozen request in
  `ghillie.estate.models`. Issue #233 adds the optional decode timing for D21.
  The service resolves the estate name before passing the request and resolved
  name to `EstateCatalogue.apply_import`. The catalogue adapter constructs the
  importer and passes it the catalogue, commit and dry-run flag.
- D23, PR-B scope-tolerance exception. PR-B exceeds the per-PR tolerance in
  `Tolerances (exception triggers)`: the comparison against PR-A's head
  `5d7868f` reports 45 changed files, 8,298 additions, and 156 deletions: 8,142
  net added lines, against limits of 35 files and 2,500 lines. The earlier
  assessment measured 7,718 net against `2a56711`; PR-A's head grew when D24
  and the deterministic O4 proof were recorded, and the comparison base moved
  with it. The overage is an exception, not an unnoticed drift. Rationale:
  EP-M2 and EP-M3 are one coherent plateau — the service, its models, and its
  error vocabulary are not independently testable from the five HTTP routes,
  the auth middleware, and the bootstrap wiring that expose them, and D19 fixes
  that pairing in PR-B. Splitting them would leave an unexercised port in one
  PR and an untested adapter in the next. The escalation outcome is the
  standing instruction to continue the approved plan to completion; no scope
  was added beyond EP-M2 and EP-M3, and no interface, dependency, or
  persisted-schema tolerance is exceeded. Recorded here so a later reviewer
  sees the deviation and its basis rather than discovering it from the
  comparison.
- D24, PR-A scope-tolerance exception. The hosted ExecPlan assessment measured
  PR-A against `main` at `2ffdb4d` as 13 files, 2748 additions, and 91
  deletions: 2657 net new lines, 157 above the 2500-line tolerance. The overage
  is the three tests the same assessment requested at `3f7a959` (an
  existing-row dry-run rollback, a flush-time `IntegrityError` translation, and
  a 100-entry disabled preview from 101 repositories). Those tests are part of
  EP-M1's own verification obligations, so deferring them to PR-B would break
  the D19 plateau boundary; the alternative was shipping EP-M1 with the dry-run
  and preview guarantees unproved. Recorded as an accepted exception under the
  standing instruction to continue delivery. No interface, dependency, or
  persistence tolerance is exceeded, and the file-count tolerance (35) is not
  approached.
- D25, PR-C scope-tolerance exception. PR-C exceeds the per-PR tolerance in
  `Tolerances (exception triggers)`: the comparison against PR-B's head
  `6903e14` reports 30 changed files, 4,746 additions, and 136 deletions: 4,610
  net added lines, 2,110 above the 2,500-line limit. The file-count tolerance
  (35) is not approached. The overage is an exception, not an unnoticed drift.
  Rationale: EP-M4, EP-M5, and EP-M6 are one coherent plateau — the five CLI
  verbs, the rendering and error mapping they share, the behavioural and
  end-to-end proofs that exercise them, and the documentation that describes
  them. D19 fixes that pairing in PR-C. Splitting the proofs from the verbs
  would leave the CLI unproved in one PR and its documentation detached in the
  next, and the end-to-end test needs the packaged runtime the verbs introduce.
  No scope was added beyond EP-M4 to EP-M6, and no interface, dependency, or
  persisted-schema tolerance is exceeded. Recorded here so a later reviewer
  sees the deviation and its basis rather than discovering it from the
  comparison.
- D26, legacy estate-key re-import. The EP-C-R4 assessment found that
  `ghillie estate import` rejects any key outside the creation pattern, so an
  estate created earlier through Python under a key such as `Wildside Estate`
  can be re-imported through the HTTP API but not through the CLI. The HTTP
  workaround covers only routable keys: a key containing `/` misses the estate
  route and returns `404` with `not_found`. D16 and EP-M4 explicitly require
  the CLI pre-validation, and the service already applies the pattern only to
  new estates. Rather than revise an approved requirement without
  authorization, this plan keeps the CLI behaviour and records the limitation
  in the users' guide and under Artefacts and notes. A future change that
  permits legacy keys must move creation validation wholly to the service and
  add a CLI-to-service regression test.
- D27, pre-merge-check reconciliation. The hosted pre-merge checks raised six
  findings against PR-A. Three are actioned in this round: the title names
  roadmap task 2.5.2; `test_sync_reports_cross_estate_conflict` gives the
  foreign row a distinct branch, catalogue link, documentation paths, and sync
  time, then proves a full field snapshot is unchanged; and the dry run asserts
  the exact six-repository creation count. Three are dispositions:
  1. ~~A "2.0.0 migration document" has no basis here: `pyproject.toml` declares
     version 1.0.0, and no release or migration process exists. The users' guide
     already signposts toggle ownership, conflict reporting, the result fields,
     and `dry_run`.~~ **Superseded 2026-11-07.** Later review rounds raised this
     row again, and the cost of satisfying it is one page, so
     `docs/migration-guide.md` now records the upgrade actions. It is framed as
     the next major release: `pyproject.toml` still declares 1.0.0, so the guide
     says explicitly that 2.0.0 is unpublished and the changes ship there.
  2. Ownership of an existing row is not arbitrated by
     `uq_repositories_owner_name`: that constraint guards concurrent *inserts*
     of the same owner/name, and D17 maps the resulting `IntegrityError` to
     409. It cannot arbitrate two estates adopting the same unowned row,
     because changing `estate_id` leaves the owner/name pair unique. The
     second review round made that distinction explicit, so the adoption claim
     is now a conditional `UPDATE ... WHERE estate_id IS NULL` (D28) and a
     losing sync re-reads the committed row: another estate's claim is a
     conflict, while this estate's own claim continues the sync. The earlier
     wording overstated the constraint's reach and is corrected here.
  3. The repository has no metrics or tracing stack, and the plan forbids new
     runtime dependencies and persisted-schema changes. D21 specifies exactly
     one structured line per mutation at the estate-service boundary; adding a
     second line in the registry module would contradict that. Metrics and
     tracing are a cross-cutting platform decision, not an EP-M1 deliverable.
     Since 2026-11-20 the decision is also recorded where readers of the
     architecture expect it, in the "Metrics and tracing decision" subsection
     of `docs/ghillie-design.md`, with the intended metric names, labels, and
     exclusions, and the #219 dependency that must settle the platform first.
     **Amended later on 2026-11-20.** Delivery showed that the metric events
     themselves never needed the platform: the hosting convention already
     renders metrics as structured log events, so the five estate endpoints now
     emit one bounded `estate.http.outcome` event per request, emitted by
     `ghillie/api/estate/observability.py`. D27 now defers only the metrics
     exporter or client, the mutation duration histogram, and the tracing spans
     to #219.
- D28, atomic adoption of an unowned Silver row. `_claim_unowned_repository`
  (moved to `ghillie.registry.storage` by D30) issues a conditional update of
  `estate_id` that matches only rows where `estate_id` is null. A zero row
  count means the claim lost, and losing it is not by itself a conflict:
  `_reconcile_lost_claim` reloads the committed row with `populate_existing`
  and re-applies the policy. A row another estate owns is reported in
  `repositories_conflicted`; a row this same estate claimed a moment earlier is
  adopted and the sync continues. This closes the race the owner/name
  constraint cannot see: two estates syncing concurrently can both read the
  same unowned row, and without the conditional update the later writer
  silently replaces the earlier claim. The claim runs inside the sync
  transaction, so a dry run rolls it back.

  Concurrent inserts of the same slug are arbitrated by
  `uq_repositories_owner_name`. The first revision of this decision let the
  losing insert surface as `IntegrityError`, which D17 maps to 409. That failed
  the whole estate sync for one repository another estate happened to own,
  which is the outcome EP-M1 set out to remove. `_insert_or_reconcile` now
  inserts through a dialect `ON CONFLICT DO NOTHING` statement (`RETURNING id`
  reports whether it landed). When it did not, the slug is re-read and the
  ordinary decision path runs again, so a row owned by another estate is
  reported in `repositories_conflicted` and the rest of the sync completes. A
  conflict that leaves no row behind is not an owner/name race, so a plain
  insert runs and its `IntegrityError` reaches the caller with its cause for
  the 409 mapping.

  A savepoint was tried first and rejected: pysqlite's legacy transaction mode
  commits on `RELEASE SAVEPOINT`, so a dry run persisted all six rows and
  `test_sync_dry_run_leaves_registry_unchanged` failed.
  `ON CONFLICT DO NOTHING` needs no nested transaction and behaves the same on
  both supported dialects. A dialect without an upsert construct falls back to
  the plain insert.

  The removal write carries the same ownership condition.
  `_deactivate_removed_repository` now issues
  `UPDATE ... WHERE id = :id AND (estate_id IS NULL OR estate_id = :estate)`
  rather than mutating the loaded instance. The stale view may still decide
  that a removal is attempted — the policy is applied to it — but it no longer
  decides what may be written: a row another estate claimed after the load
  matches no row and keeps its owner and ingestion flag. Mutating the instance
  instead would queue an unconditional UPDATE on the next flush and overwrite
  the winner, so the statement synchronizes the session by fetch.
  `test_removal_path_leaves_a_row_another_estate_claimed` drives the
  direct-primitive case: an unowned but linked row, which is the only state in
  which the removal path reaches a write and another estate can also claim it.
  Removing the ownership condition makes that test report a deactivation and
  leave the winner's row disabled.

  The same statement also carries `ingestion_enabled IS TRUE`. The count and
  `last_synced_at` describe what this sync changed, so a row an operator (or an
  earlier sync) disabled after the load must not be counted again or restamped.
  `test_removal_path_does_not_count_a_row_an_operator_disabled` holds the stale
  enabled view, disables the row from another transaction, and asserts a zero
  count with `last_synced_at` still null; removing the enabled predicate makes
  the count 1. `test_overlapping_syncs_of_one_estate_share_an_unowned_row`
  covers the PostgreSQL case CodeRabbit asked for: two overlapping syncs of one
  estate contend for an unowned, linked, disabled row, neither reports a
  self-conflict, and the committed row keeps the estate's ownership, the
  catalogue link and the operator's disabled flag. The row is seeded with the
  catalogue's documentation paths, so a session that reloaded the committed
  claim finds every compared field equal and reports no update. The losing
  sync's cached pre-claim copy still reads as unowned, so it would rewrite
  `estate_id` and report one update; passing `populate_existing=False` in
  `_reconcile_lost_claim` makes the test fail with `assert 1 == 0`.

  The sync makes one sorted pass over the union of catalogue and Silver slugs,
  flushing each slug before the next. Catalogue order is not guaranteed to
  agree between two estates, and separate claim and removal passes would give
  the two phases different orders, so either sync could hold a row the other
  waits for; Postgres resolves that by aborting one transaction and losing that
  estate's remaining conflict reports. One sorted, flushed pass gives every
  sync the same lock order, which is the deadlock-avoidance rule PostgreSQL
  documents for explicit locking. `test_sync_writes_slugs_in_sorted_order`
  drives the pass with a reversed catalogue and a row outside it, and asserts
  both phases write in one sorted order.
  `test_overlapping_syncs_across_both_phases_do_not_deadlock` runs two syncs
  where each estate claims one unowned row and removes the other's; against
  Postgres 17 it passes on the one-pass order and aborts with
  `RegistrySyncError` on the two-phase order.

  D25 and D26 are introduced by branches B and C and follow this entry once the
  stack is applied.

- D29, the left-disabled report describes the loaded view. The count and
  preview are built as the sync walks the rows it loaded, so they are an
  observation of that view plus this sync's own writes, not a re-read of
  committed state. A toggle another writer commits after the load is not
  observed, and the sync must not overwrite it: the preserve branch leaves
  `ingestion_enabled` untouched, so the concurrent toggle survives. Two paths
  reload a single row from committed state to judge ownership: a lost adoption
  claim, which `_reconcile_lost_claim` re-reads with ``populate_existing``
  (D28), and a lost owner/name insert race, where `_insert_or_reconcile` loads
  the winning row and reapplies the decision path. A row reloaded that way is
  reported from the reloaded state, so a toggle committed before the reload can
  be observed, a reloaded disabled row of this estate can enter the report even
  though it was absent from the loaded view, and a row the reload shows as
  enabled is not reported as left disabled. Those single-row reloads do not
  make the report a census: every other row is still reported from the loaded
  view. Making the report an exact completion-state census would need a locked
  re-read of every row, which would undo the sorted single-pass lock order D28
  relies on, and would still race a commit landing after that read. The users'
  guide and `SyncResult` therefore document the observation contract instead of
  promising exactness under concurrent edits.
  `test_a_concurrent_enable_is_not_reflected_in_the_left_disabled_report` pins
  it on PostgreSQL: a writer enables the row between the load and the sync's
  completion, the result still reports the slug as left disabled, and the
  committed row stays enabled.

- D30, the Silver persistence seam. The statements a sync uses to write Silver
  live in `ghillie/registry/storage.py`, not in `sync.py`: the claim of an
  unowned row (D28), the guarded removal, and the insert that ignores an
  owner/name conflict (D29). Each returns an explicit value — a `bool` for the
  two conditional `UPDATE`s and an `InsertOutcome` (`INSERTED`, `CONFLICT`,
  `DECLINED`) for the insert — so `sync.py` tells "this sync made the change"
  from "another writer got there first" without inspecting row counts or
  catching constraint errors. `sync.py` keeps loading, calling `decide_for_*`,
  and applying the decisions. The dialect branch that used to sit inside a
  statement builder is now an injected `UpsertStrategy`:
  `DialectUpsertStrategy` resolves the dialect's strategy and is the default
  the service installs, `PostgresUpsertStrategy` and `SqliteUpsertStrategy`
  express the upsert, and an unsupported dialect uses the named
  `PlainInsertStrategy` fallback, which declines so the caller inserts plainly
  and the uniqueness constraint arbitrates. The fallback is a named, tested
  strategy rather than an error because a new backend should degrade to the
  portable insert, not fail every sync. `RepositoryRegistryService.__init__`
  accepts the strategy so the choice is explicit at the composition edge and
  resolves the dialect default once, so every sync the service runs uses the
  same object. `sync_from_catalogue` takes a `SyncOptions` record — dry run,
  clock (defaulting to `utcnow`, so tests no longer patch time and one reading
  stamps a whole run), and upsert strategy — rather than one keyword per
  choice: the two added keyword-only parameters took the function to six
  arguments, which CodeScene's `function_max_arguments` (4) reports as Excess
  Number of Function Arguments. The record keeps the sync's public signature at
  the estate plus its options, and a further persistence choice widens the
  record instead of an interface every caller must read. The bounded-preview
  policy stays on `SyncResult.note_left_disabled`: the preview and its count
  are one reported value, and keeping the invariant with the fields means no
  caller can add a slug without incrementing the count. Tests:
  `tests/unit/test_registry_storage.py` covers the dialect mapping, the
  declining fallback, the compiled upsert, the explicit outcomes, a substituted
  strategy at the sync edge, and the injected clock.

- D31, registry-sync observability. D21's one-line-per-mutation contract now
  has a home: `ghillie/registry/observability.py` names the events and renders
  them through `ghillie.logging`, and `sync.py` emits four of them.

  - `SYNC_COMPLETED` (INFO) once per run that returns, carrying the estate key,
    the dry-run flag, the duration, the outcome and every `SyncResult` count.
  - `SYNC_FAILED` (ERROR) once per run that raises `RegistrySyncError`, from
    the one `except` at the public edge, so the catalogue-load and Silver-write
    failures both report exactly once. The reason it logs is the error's own
    sanitized `reason`, never SQL or driver text.
  - `SYNC_CONFLICTED` (INFO) per slug the run reports as owned by another
    estate, including a slug whose adoption claim this run lost to a
    concurrent sync.
  - `INGESTION_TRANSITION` (INFO) per repository whose ingestion flag the run
    changed, naming the policy transition and the new state.

  Every line carries `estate_key` and `dry_run`. The terminal events carry
  counts rather than repository lists, so they stay one line whatever the
  estate's size; the per-slug events scale with the conflicts and changes the
  run made, not with the estate. The per-slug events are recorded in a
  `SyncEventBuffer` while the transaction is open and published only once it
  settles: after a commit, or after a dry run's rollback labelled
  `dry_run=true`. A failed run publishes nothing but `SYNC_FAILED`, because the
  changes it had recorded were rolled back — logging them at the point of
  writing would report work that never happened.
  `tests/unit/test_registry_observability.py` pins each event through the house
  femtologging capture: the exactly-one-line property for success and failure,
  the dry-run label on a rolled-back change, a failed run logging only its
  failure, and a lost claim still recording a conflict. Metrics, spans and
  catalogue/Silver tracing remain out of scope for this PR: the repository has
  no metrics or tracing infrastructure to attach them to, and adding one is the
  platform decision D27 records. Issue #219 keeps that remainder; the terminal
  event and the transition record it also named are now delivered here.

  The Observability pre-merge check asks for that remainder in this PR. It is
  not deliverable here without a telemetry dependency the maintainer has not
  approved, so the reviewer recorded an explicit exception on PR #200. Its
  wording is reproduced here so the disposition is the reviewer's, not ours:

  > For PR `#200`, I accept an exception to delivering registry-sync metrics
  > and catalogue/Silver tracing in this PR. The structured events are
  > delivered; they are not metrics or spans. Issue `#219` tracks the missing
  > bounded-cardinality metrics, spans, platform infrastructure and tests. D27
  > reserves the platform decision for follow-up.

  The exception covers the metrics and spans only. It waives no other finding
  and no required check, and #219 stays open until the platform work lands.

- D32, worker logging configuration. `create_app` applies `GHILLIE_LOG_LEVEL`
  through `configure_logging` before building the app. Granian calls the
  factory in a worker process, so the configuration `main` performs in the
  parent never reaches it; without this call the worker's application logs,
  including D21's mutation lines, are discarded. `force=False` leaves an
  existing handler in place, so in-process callers such as the unit tests are
  unaffected.
- D33, end-to-end coverage within each pull request. The HTTP end-to-end suite
  lands in PR-B (EP-M3) rather than PR-C (EP-M5), because the hosted pre-merge
  check requires an end-to-end journey inside the pull request's own range and
  accepts no deferral to a stacked child. The suite proves the ASGI lifespan
  bootstrap, the bearer-token boundary, and the full import, sync and toggle
  journey over HTTP; PR-C keeps the CLI journey, which needs EP-M4's commands.
  D19's plateau boundary is otherwise unchanged.
- D34, round-four review reconciliation. The review of `f95f0d1` raised three
  inline findings and four failed pre-merge rows. The leading-slash fix is a
  behaviour decision: `operation_for`'s pre-routing fallback strips leading
  slashes before matching `_PATH_OPERATIONS`, because Falcon's router collapses
  repeated slashes before routing, so `//estates` and `/estates` are the same
  endpoint and a refused request must be attributed to it. The femtologging
  caveat is documentation, not a code change: the middleware emits one event
  per request, but the handler's bounded queue may drop a record, so the events
  are a stream to rate and trend rather than an exact request count. The Domain
  Architecture row asks the estate service to take read and registry ports and
  to leave YAML parsing to the adapter. That decomposition is coherent but
  contradicts the composition recorded in `docs/ghillie-design.md` (the estate
  application layer bullet, and `persistence.py` as the only `sqlalchemy.exc`
  importer) and EP-M2, and it changes the port contract that PR-C's CLI work
  builds on, so it is proposed as a follow-up in issue #233 rather than folded
  into this stacked PR. The Observability row's remaining option is tracing
  spans, which D27 defers to the telemetry platform decision tracked in #219;
  the fourth option is a check-owner waiver, which only the maintainer can
  issue.
- D35, review dispositions on PR-C after the restack. Three findings were
  answered without the proposed code change. (1) `persistence._sync_failure`
  keeps `RegistrySyncFailedError` for a non-integrity `SQLAlchemyError`, and
  `_sync_error` keeps it for a `RegistrySyncError` whose cause is neither an
  integrity nor a connection-level failure. A projection that failed for an
  unexplained reason is a defect in the sync rather than a storage outage; the
  error contract above already records `500 registry_sync_failed` for this
  case, so the sentence in `docs/ghillie-design.md` that said otherwise was the
  stale artefact and is corrected rather than the code. (2) The `loader.py`
  boundary widening was folded into this PR instead of deferred: the import
  endpoint that makes the text untrusted is C's, so its error contract is C's
  to keep. (3) `httpx.codes` appears nowhere in the tree; the e2e harness
  already uses `http.HTTPStatus`.
- D36, one estate contract instead of copied constants. `NEW_ESTATE_KEY_PATTERN`
  and `MAX_PAGE_OFFSET` moved to `ghillie.common.estate`, a module that imports
  nothing and sits in the `domain_ports` Hecate group. The domain models, the
  application service and the CLI now import the single definition; the
  equality tests that policed the copies are gone. The CLI still does not import
  `ghillie.estate` or any other server-side package, because O6 makes the CLI
  a thin HTTP client and forbids that boundary crossing;
  `tests/unit/cli/test_cli_import_closure.py` asserts both facts:
  `ghillie.common.estate` is loaded and no forbidden prefix is. The
  request-body limit stays duplicated because it is a transport limit owned by
  `ghillie.api.estate.resources`, with its equality test retained.
- D37, one job per CLI unit. The Unit Architecture pre-merge row found
  `commands/estate.py` carrying validation, file I/O, body policy, transport
  orchestration, rendering, hints and exit codes. It now holds the Cyclopts
  commands and parameter annotations only. `estate_input` validates the key,
  reads the catalogue and enforces the byte limit, raising `LocalInputError`;
  `estate_view` renders a validated page or import document; `presentation`
  owns the hint table, the stderr write and the exit codes, filling a missing
  hint onto a copy rather than mutating the caller's error; and
  `control_plane.parse_page` checks the page shape before any renderer sees it.
  Commands read `get_current_context()` once and pass `output`, `dry_run` and
  the client through explicit values. `CommandContext.client_factory` and
  `main(client_factory=...)` are the substitution seams, so tests inject a
  transport instead of replacing `control_plane.httpx.Client`.

## Outcomes & retrospective

Complete. Each pull request records below what shipped against the success
criteria and its gate results; the D15 hand-off is carried in the roadmap's
Task 2.5.5 entry.

### PR-A, EP-M1 (complete)

Outcome: `ghillie.registry.policy` decides ingestion from four inputs
(ownership, linkage, current flag, catalogue activity) through
`decide_for_catalogue_repository` and `decide_for_removed_repository`.
`sync.py` consults it, loads estate, unowned, and catalogue-named rows, reports
other-estate rows in `repositories_conflicted` instead of failing, and supports
`dry_run`. `SyncResult` gained `repositories_conflicted`,
`repositories_left_disabled`, and `repositories_left_disabled_count`.

Evidence: the red run failed exactly as predicted (see Progress), and the
focused suites are green (42 tests for policy plus named examples plus O1; 60
registry unit tests). The O1 witness seed produced every `IngestionTransition`,
so the non-vacuity assertion holds.

Retrospective: the state machine found a real defect that the named examples
alone could not express — the cross-estate UNIQUE violation — because it
exercised interleavings in which one estate claims a slug first. A CodeRabbit
review then found that a dry run could report counts for a sync whose unique
constraint would fail on commit; flushing before the rollback closes that gap
and keeps the dry-run contract honest.

### PR-B, EP-M2 (complete)

Outcome: `ghillie.estate` provides the `EstateManagement` protocol and its
`EstateManagementService`, which composes `CatalogueImporter`,
`RepositoryRegistryService`, and `ghillie.catalogue.queries`. The service
validates keys and pages, serializes import and sync per estate, translates
every underlying failure into the estate error vocabulary, logs each mutation,
and implements dry runs. `parse_catalogue_text` rejects anchors and aliases off
the event loop, and the importer keeps an estate's description on rename.

Evidence: red and green runs are recorded in Progress; the focused suites pass
on SQLite (84 tests) and py-pglite (53 tests), and the O2 walk covers 780
count, filter, and limit combinations. The full gate suite passed, then the
dead-code and type repairs described in Progress were re-gated with `make lint`
and `make typecheck`.

Retrospective: Skylos's liveness graph misses module-private helpers called
from async methods, so the six false positives needed an entrypoint rule with
the caller rationale; the rule stays narrow rather than disabling the gate.

### PR-B, EP-M3 (complete)

Outcome: `ghillie/api/estate/` exposes the five documented endpoints over
msgspec request and response structs. `ghillie/api/errors.py` renders the D7
envelope — `title`, `description`, and a stable `code`, plus optional fields
such as `field`, `issues`, or `max_bytes` — for every failure, with the HTTP
status carried separately on the response, including the catch-all handler
Falcon would otherwise answer with a bare 500. `BearerTokenMiddleware` enforces
an optional token while the probes stay open, `AppDependencies` lets each route
family appear independently, and `StorageBootstrapMiddleware` creates the
schema only when `GHILLIE_DB_BOOTSTRAP` opts in. Catalogue parsing runs off the
event loop, rejects anchors, aliases, and excessive nesting before composition,
and now also rejects values that cannot fit their storage columns.

Evidence: the ten review cycles recorded in Progress each ended in a green
eight-gate run; the final run at `1dde1aa` reported 1424 passed, 11 skipped,
and 94 warnings with exit 0, and the milestone CodeRabbit CLI review returned
no findings across 45 files. The O4 and O5 server halves are covered by
`tests/unit/test_api_estate_resources.py`, `test_api_estate_errors.py`,
`test_api_auth.py`, and the py-pglite endpoint suite.

Retrospective: ten independent review passes were needed because each pass
looked at a different facet — wire-format contracts, log safety, validation
ordering, secret redaction, and input decoding. Two lessons carried forward:
validate untrusted input against the storage contract rather than mapping the
database's error afterwards, and treat a seeded legacy key as a first-class
case whenever a new key format is introduced.

### PR-C, EP-M4 to EP-M6 (complete)

Outcome: the `estate` CLI verbs are live. `ghillie/cli/commands/estate.py`
implements import (local UTF-8 read with BOM stripping, key and body-size
validation, exact serialized bytes on the wire), sync, estate listing, paged
repository listing, and the ingestion toggle, with a local refusal for
`--dry-run` on the live-only toggle. `ghillie/cli/control_plane.py` carries the
error taxonomy and the D7 envelope reader, and `ghillie/cli/output.py` renders
documents, collections, and failures for `table`, `json`, and `yaml`.
Behavioural coverage runs the real CLI against an in-process ASGI app through
`RunnerTransport`. `tests/e2e/test_estate_cli_e2e.py` drives the CLI module
entry point and the installed console script against a real server process,
while `tests/e2e/test_estate_management_e2e.py` re-checks the same endpoints
over raw `httpx`. Documentation and the roadmap now describe the shipped
behaviour.

Evidence: the CLI unit suite (119 tests, 10 snapshots), nine BDD scenarios, and
the CLI and HTTP e2e journeys pass. The eight-gate run on the replay-complete
tree at `0adfb96` reported 1632 passed, 17 skipped, and 12 snapshots; the run at
`abde60a`, after the hosted-review repairs, reported 1708 passed, 17 skipped,
and 12 snapshots. Formatting, architecture, types, lint, Markdown, Mermaid, and
spelling were clean in both. Three CodeRabbit CLI milestone reviews were
triaged; every valid finding was repaired with a failing test first.

Retrospective: the `--dry-run` gap appeared because the root option was
threaded through the client but not checked by the one verb with no dry-run
parameter; the fix makes the command refuse locally instead of relying on the
server. The second review showed the same class of issue in the hint text —
"listed above" assumed a rendering order the table output does not use — which
is why hints now name the object rather than its position.

## Context and orientation

Ghillie is a Python 3.14 service. Source lives in `ghillie/`, tests in
`tests/`, documentation in `docs/`. Use `make` targets and `uv`.

An *estate* is a named collection of projects, components, and repositories
described by a YAML *catalogue* (example: `examples/wildside-catalogue.yaml`;
schema: `schemas/catalogue.schema.json`). Estates live in the `estates` table
(`ghillie/catalogue/storage.py`, class `Estate`: `id` UUID string, unique `key`
up to 64 characters, `name`, `description`). `CatalogueImportRecord`
(`catalogue_imports`) records each processed `(estate_id, commit_sha)`.
Catalogue repositories (`RepositoryRecord`, table `catalogue_repositories`) are
unique by owner and name across all estates.

*Catalogue import* is `ghillie/catalogue/importer.py` class
`CatalogueImporter(session_factory, *, estate_key, estate_name)`, with
`import_path` and `import_catalogue(catalogue, *, commit_sha)` returning
`CatalogueImportResult`. A repeated `commit_sha` returns `skipped=True`.
Validation failures raise
`ghillie.catalogue.validation.CatalogueValidationError` (`issues: list[str]`).
`ghillie/catalogue/loader.py` `load_catalogue(path)` parses YAML 1.2 with
`ruamel.yaml` and converts with `msgspec`. Importing anything under
`ghillie.catalogue` runs the package initializer, which imports the importer
and its module-level broker guard.

The *registry* is the Silver `repositories` table (`ghillie/silver/storage.py`,
class `Repository`: `github_owner`, `github_name` unique together,
`default_branch`, `estate_id` (the estate UUID, no foreign key),
`catalogue_repository_id` (no foreign key), `ingestion_enabled`,
`documentation_paths`). Ingestion (`ghillie/github/ingestion.py`) and reporting
(`ghillie/reporting/actor.py`) honour `ingestion_enabled`.
`ghillie/registry/service.py`
`RepositoryRegistryService(catalogue_session_factory, silver_session_factory)`
provides `sync_from_catalogue(estate_key) -> SyncResult`, listing by estate
UUID, and `enable_ingestion` / `disable_ingestion(owner, name) -> bool` (raising
`ghillie.registry.errors.RepositoryNotFoundError`). Sync is implemented in
`ghillie/registry/sync.py`; listing in `ghillie/registry/listing.py`
(`RepositoryListOptions` supports `ingestion_enabled: bool | None`, `limit`,
`offset`, ordered by owner then name).

The *HTTP API* is a Falcon ASGI app from `ghillie/api/app.py`
`create_app(dependencies: AppDependencies | None)`. Errors are domain
exceptions mapped by handlers in `ghillie/api/errors.py`.
`ghillie/api/middleware.py` `SQLAlchemySessionManager` provides
`req.context.session`, used by `ghillie/api/gold/resources.py` `ReportResource`.
`ghillie/api/factory.py` builds services. `ghillie/runtime.py` is the Granian
entry point (`python -m ghillie.runtime`; `GHILLIE_HOST`, `GHILLIE_PORT`,
`GHILLIE_DATABASE_URL`). `specs/openapi.yml` is maintained by hand.

The *CLI* is a Cyclopts app in `ghillie/cli/` (console script `ghillie`, module
entry `python -m ghillie.cli`). `ghillie/cli/app.py` `main(argv) -> int`
pre-parses root options into `ResolvedCliConfig` (`ghillie/cli/config.py`,
including `output`, `request_timeout_s`, `dry_run`) and exposes it through
`ghillie/cli/context.py` `get_current_context()`. A command returns a `str`
(printed, exit `0`) or an `int` (exit code). `ghillie/cli/control_plane.py`
`ControlPlaneClient(config, *, http_client=None)` builds an `httpx.Client` with
base URL, timeout, and bearer token. `ghillie/cli/output.py`
`render_output(payload, *, output)` renders flat mappings. Estate verbs live in
`ghillie/cli/commands/estate.py` and call `_api_placeholder`.

*Hecate* enforces import rules between groups (`composition_root`,
`domain_ports`, `application`, `inbound_adapter`, `outbound_adapter`,
`package_facade`). *Skylos* blocks dead code in `ghillie/` (tests do not count
as callers).

Test infrastructure: `tests/conftest.py` `session_factory` (py-pglite
PostgreSQL, SQLite when `GHILLIE_TEST_DB=sqlite`, an external Postgres when
`GHILLIE_TEST_DB` is a `postgresql+asyncpg://` URL); `tests/unit/conftest.py`
(`registry_service`, `create_repo`, `fetch_repo`, `wildside_catalogue_path`);
BDD features in `tests/features/*.feature` with steps in
`tests/features/steps/` (pattern: `test_on_demand_report_steps.py`); API unit
tests with `falcon.testing.TestClient`
(`tests/unit/test_api_report_resource.py`); CLI unit tests with
`httpx.MockTransport` (`tests/unit/cli/`). `make test` runs
`uv run pytest -v -n auto`; the default per-test timeout is 30 seconds.

Documents and skills to keep open:

- `AGENTS.md` and `.rules/python-*.md`.
- `docs/mvp-cli-specification.md` (CLI and endpoint contract).
- `docs/ghillie-design.md` §3.0 (CLI boundary) and §8.4 (HTTP API layer).
- `docs/ghillie-bronze-silver-architecture-design.md` §9.1 and §9.2.
- `docs/async-sqlalchemy-with-pg-and-falcon.md`,
  `docs/testing-async-falcon-endpoints.md`,
  `docs/testing-sqlalchemy-with-pytest-and-py-pglite.md`.
- `docs/developers-guide.md` "Architecture checks (Hecate)" and "Dead-code
  detection (Skylos)"; `docs/adr-003-adopt-hecate-for-architecture-checks.md`
  and `docs/adr-004-adopt-the-shared-cv005-contract-library.md` (ADR format).
- Skills: `execplans`, `hexagonal-architecture`, `python-router` (then
  `python-types-and-apis`, `python-data-shapes`, `python-errors-and-logging`,
  `python-testing`, `hypothesis`), `skylos`, `en-gb-oxendict-style`,
  `pr-creation`.

## Conformance basis

Upstream artefacts at base commit `2ffdb4d`:

- `docs/roadmap.md` Task 2.5.2. Identifiers assigned by this plan:
  `RM-2.5.2-IMPORT` (catalogue import per estate), `RM-2.5.2-SYNC` (registry
  sync), `RM-2.5.2-LIST` (repository listing), `RM-2.5.2-TOGGLE` (ingestion
  toggles), `RM-2.5.2-DONE` (end to end via CLI and HTTP with no Python).
- `docs/mvp-cli-specification.md`: "Estate commands" (`SPEC-EST-CMDS`), the
  endpoint table (`SPEC-EST-PATHS`), the `--wait/--no-wait` contract
  (`SPEC-WAIT`), "Error handling and exit codes" (`SPEC-EXIT`), "Security
  constraints" (`SPEC-SEC`).
- `docs/ghillie-design.md` §3.0 (`TDD-CLI-THIN`) and §8.4 (`TDD-API-LAYER`).
- `docs/ghillie-bronze-silver-architecture-design.md` §9.2 (`TDD-REG-SYNC`).
- ADR-003 (Hecate). No Terms of Reference document exists.

Trace links:

```plaintext
RM-2.5.2-TOGGLE -> TDD-REG-SYNC (amended by D3, ADR-005) -> EP-M1
                -> tests/unit/test_registry_sync_policy.py
                -> tests/unit/test_registry_sync_state_machine.py
                -> tests/unit/test_registry_service_sync.py::test_sync_preserves_operator_disable
RM-2.5.2-IMPORT -> SPEC-EST-PATHS (D1, D16, D18, D20) -> EP-M2, EP-M3, EP-M4
                -> tests/unit/test_api_estate_resources.py
                -> tests/features/estate_management.feature "Operator imports a catalogue for a new estate"
RM-2.5.2-SYNC   -> SPEC-EST-PATHS, SPEC-WAIT (amended by D2) -> EP-M1, EP-M2, EP-M3, EP-M4
                -> tests/features/estate_management.feature "Operator syncs the registry and lists repositories"
RM-2.5.2-LIST   -> SPEC-EST-CMDS (D4, D5) -> EP-M2, EP-M3, EP-M4
                -> tests/unit/test_estate_pagination.py
RM-2.5.2-TOGGLE -> SPEC-EST-CMDS (D6) -> EP-M3, EP-M4
                -> tests/features/estate_management.feature "Operator disables ingestion and it survives a re-sync"
SPEC-EXIT       -> D7 -> EP-M3, EP-M4 -> tests/unit/test_api_estate_errors.py, tests/unit/cli/test_estate_error_mapping.py
SPEC-SEC        -> D14 -> EP-M3, EP-M4 -> tests/unit/test_api_auth.py, tests/unit/cli/test_estate_token_redaction.py
TDD-CLI-THIN    -> Constraint -> EP-M4 -> tests/unit/cli/test_cli_import_closure.py
RM-2.5.2-DONE   -> D13 -> EP-M5 -> tests/e2e/test_estate_management_e2e.py
```

D2, D3, D4, D5, and D16 amend `docs/mvp-cli-specification.md` and
`docs/ghillie-bronze-silver-architecture-design.md` §9.2; EP-M1 and EP-M6
update them. Approving this plan accepts those amendments.

## Verification plan

Axioms (not verified here): Falcon routes by URI template after
percent-decoding the path; SQL `ORDER BY owner, name LIMIT ... OFFSET ...` is
deterministic because owner and name are unique together; msgspec enforces
`forbid_unknown_fields` and `Meta` constraints; Cyclopts maps `name` and
`negative` lists as observed in the spike; `httpx.MockTransport` and
`httpx.ASGITransport` faithfully present requests and responses;
`ruamel.yaml`'s event parser reports anchors and aliases.

Obligation O1, toggle ownership under sync (D3).

- Statement: for every combination of current row state (absent; linked or
  unlinked; owned by this estate or another; enabled or disabled) and catalogue
  state (present active, present inactive, absent), the policy returns the
  transition and value in D3; and across any sequence of real imports, syncs,
  toggles, inactive markings, and ad hoc row creations, a linked row of the
  estate is never changed from disabled to enabled by sync, and a present,
  active, linked row keeps the operator's last toggle.
- Method: an exhaustive parameterized table for the pure functions (the input
  space is finite, about 20 cases, so the table is a complete check), plus a
  Hypothesis `RuleBasedStateMachine` driving the real
  `CatalogueImporter.import_catalogue`, `sync_from_catalogue`, and
  `enable/disable_ingestion` against a model.
- Rationale: the defect is order-dependent and lives in the ORM application in
  `sync.py`, not in the pure decision, so the generated adversary must run the
  real code.
- Domain: four repository slugs from the wildside example; rules
  `import_subset(subset)` (fresh `commit_sha` from a counter on each call),
  `sync()`, `toggle(slug, enabled)`, `mark_inactive(slug)` (direct
  `RepositoryRecord.is_active = False`, because YAML cannot express it),
  `create_ad_hoc(slug)` with a precondition that the slug is absent from
  Silver, and `import_into_other_estate(slug)` for `CONFLICT`. One in-memory
  `sqlite+aiosqlite://` engine with `StaticPool` per run, created inside an
  `asyncio.Runner` owned by the machine and closed in `teardown()`. Settings:
  `max_examples=15`, `stateful_step_count=15`, `deadline=None`; module timeout
  120 seconds.
- Artefacts: `tests/unit/test_registry_sync_policy.py` (table),
  `tests/unit/test_registry_sync_state_machine.py` (machine),
  `tests/unit/test_registry_service_sync.py` (named examples, one witness per
  transition, including `test_sync_preserves_operator_disable`,
  `test_sync_keeps_readded_repository_disabled`, and
  `test_sync_reports_cross_estate_conflict`).
- Evidence: before the fix, `test_sync_preserves_operator_disable` fails with
  `assert True is False` and the machine finds a counterexample of the form
  sync, toggle off, import, sync.
- Non-vacuity: the machine test calls
  `hypothesis.stateful.run_state_machine_as_test` inside one test function
  while the model records each observed transition in a `collections.Counter`;
  the same test then asserts the counter covers every `IngestionTransition`
  member. This avoids `event()` statistics (not assertable) and cross-worker
  counters (broken by `-n auto`). Seeded mutation: changing
  `decide_for_catalogue_repository` to return `catalogue_active` for `PRESERVE`
  makes both the named test and the machine fail. Re-adding
  `("ingestion_enabled", cat_repo.is_active)` to the field updates in `sync.py`
  preserves the final ingestion flag, because the policy block reasserts
  `decision.ingestion_enabled` afterwards, but the scalar loop can still mark
  the row changed before the policy restores the flag, so it can increment
  `repositories_updated` and advance `last_synced_at`. It was run and both
  tests still passed, so it is not usable as non-vacuity evidence for the
  final-flag invariant.

Obligation O2, pagination completeness (D4, D5).

- Statement: for `N` registered repositories, any `limit` in 1..10, and each
  filter value (`None`, `True`, `False`), walking pages from `offset=0` while
  `has_more` is true visits every matching repository exactly once, in the
  order of a single unpaged query; the last page has `has_more == False` and
  `next_offset is None`; an offset past the end returns no items.
- Method: exhaustive enumeration (finite domain of 26 × 10 × 3 = 780 cases).
- Domain: one engine seeded one repository at a time (alternating enabled and
  disabled); after each insert, every `limit` and filter is walked. Covers
  `N == 0`, `N % limit == 0`, and `N % limit != 0` by construction.
- Artefact: `tests/unit/test_estate_pagination.py` (runs against
  `session_factory`, so PostgreSQL collation is exercised under py-pglite).
- Evidence: written before `EstateManagementService.list_repositories`
  exists, failing on a `NotImplementedError` stub.
- Non-vacuity: the expected order comes from the database, not Python
  `sorted()`; seeded mutation "fetch `limit` rows instead of `limit + 1`" must
  fail at the first `N == limit` case.

Obligation O3, estate-key validation (D16).

- Statement: `validate_new_estate_key` accepts exactly the strings matching
  the pattern; `validate_estate_key_reference` accepts exactly the strings of
  length 1–64; the CLI pattern equals the server pattern.
- Method: parameterized boundaries plus a Hypothesis property.
- Domain: boundary rows (empty, 1, 64, 65 characters, leading `-` or `.`,
  space, non-ASCII, `..`); Hypothesis `from_regex(pattern, fullmatch=True)` for
  accepted keys and `text()` for arbitrary strings, asserting
  `accepted == bool(pattern.fullmatch(s))`.
- Artefact: `tests/unit/test_estate_models.py`; the CLI equality check lives
  in `tests/unit/cli/test_estate_import_commands.py`.
- Non-vacuity: the property is split so each outcome class is generated by
  construction: one test draws keys from `from_regex` and asserts acceptance;
  the other draws `text()` filtered to non-matching strings (a filter that
  rejects few inputs, so no health-check suppression is needed) and asserts
  rejection. The mutation "drop the length bound" must fail the 65-character
  row. The route-miss behaviour of `/` is pinned by
  `tests/unit/test_api_estate_errors.py::test_estate_key_with_encoded_slash_is_not_found`,
  which sends `%2F` inside the estate-key segment and expects `404` with code
  `not_found`; the port double raises `StorageUnavailableError`, so routing
  would have produced `503` and the `404` proves the route was never matched.

Obligation O4, error-contract totality (D7, D17).

- Statement: every row of the error contract in `Interfaces and dependencies`
  yields its status and `code`; every non-2xx response, transport failure,
  timeout, and non-JSON error body yields CLI exit `3` with non-empty `code`,
  `message`, and `hint`.
- Method: parameterized tests over the finite contract table.
- Artefacts: `tests/unit/test_api_estate_errors.py` (resource rows with a fake
  port; length-overflow and conflict rows against the real service on
  `session_factory`, so PostgreSQL behaviour is exercised),
  `tests/unit/cli/test_estate_error_mapping.py::test_http_error_maps_to_exit_3`.
- Non-vacuity: each row asserts the exact status and code; mutation "map
  `EstateNotFoundError` to 500" must fail its row.

Obligation O5, size-limit agreement (D1).

- Statement: the CLI rejects exactly the bodies the server would reject.
- Method: parameterized boundary test at limit − 1, limit, and limit + 1
  bytes of serialized body, using a catalogue padded with multibyte characters
  and JSON-escaped newlines.
- Artefact: `tests/unit/test_api_estate_resources.py::test_body_limit_boundary`
  and
  `tests/unit/cli/test_estate_import_commands.py::test_import_body_limit_boundary`.
- Non-vacuity: the multibyte padding makes text length and byte length differ,
  so a check on characters instead of bytes fails.

Obligation O6, CLI import closure (`TDD-CLI-THIN`).

- Statement: importing `ghillie.cli.app` loads no module from the forbidden
  packages.
- Method: subprocess test with a clean environment, printing
  `sorted(sys.modules)`.
- Artefact: `tests/unit/cli/test_cli_import_closure.py`.
- Non-vacuity: the test also asserts that `ghillie.cli.commands.estate` is in
  the loaded set, proving the estate commands were imported.

Concurrency of adoption, removal, and insertion (D28): twelve tests cover the
boundary. Five live in `tests/unit/test_registry_service_sync_adoption.py`.
`test_claim_unowned_repository_is_atomic_under_a_stale_view` calls
`_claim_unowned_repository` directly, first with the winner's session and then
with a row loaded before that claim committed, and asserts the second call
claims nothing. `test_removal_path_leaves_a_row_another_estate_claimed` calls
`_deactivate_removed_repository` with a stale view of an unowned but linked
row, after another estate has claimed it, and asserts the row keeps its owner
and enabled flag and is not counted as deactivated.
`test_removal_path_does_not_count_a_row_an_operator_disabled` holds a stale
enabled view, disables the row from another transaction, and asserts the
removal write counts nothing and leaves `last_synced_at` alone.
`test_sync_reports_conflict_when_adoption_loses_a_race` drives one sync whose
claim matches no row and asserts the reported conflict.
`test_sync_continues_after_losing_a_claim_to_its_own_estate` has the winner
adopt and link the row, so the loser's reload must defeat the identity map: it
asserts the sync carries on without a conflict, keeps the operator's disabled
flag, and reports the row as left disabled.

The other seven live in `tests/unit/test_registry_service_sync_concurrency.py`,
a module split out of the first because the concurrency harness gave the
combined file low cohesion under CodeScene's critical-rule gate.
`test_lost_insert_reports_a_conflict_instead_of_aborting` drives one sync whose
loaded view misses a row another estate owns, and asserts the sync completes
with the slug in `repositories_conflicted` and the winner's row unchanged.
`test_insert_failure_without_a_surviving_row_still_aborts` forces a primary-key
collision that no racing insert explains and asserts the `IntegrityError` cause
is preserved for the 409 mapping. Those two are deterministic stale-view and
missed-read regressions. `test_overlapping_syncs_adopt_an_unowned_row_once` and
`test_overlapping_syncs_insert_each_slug_once` do run two syncs at once: a
barrier holds both Silver reads until each has finished, then both write. They
assert that one estate keeps the row, that the loser reports the conflict, and
that six slugs produce six rows and six conflicts rather than twelve inserts.
The fifth, `test_overlapping_syncs_across_both_phases_do_not_deadlock`, is
recorded with the sorted-write-order decision above.
`test_overlapping_syncs_of_one_estate_share_an_unowned_row` races one estate
against itself over an unowned, linked, disabled row: one claim wins, neither
sync reports a self-conflict, and neither reports an update, because the
loser's reload of the committed claim finds every compared field equal. A
reload that returned the cached pre-claim copy would rewrite `estate_id` and
report one update.
`test_a_concurrent_enable_is_not_reflected_in_the_left_disabled_report` pins
the D29 observation contract: a writer enables the row between the load and
completion, the result still reports it as left disabled, and the committed
toggle survives unchanged. These five need a backend with MVCC, so they skip
unless the session factory is bound to Postgres. The suite's default py-pglite
path cannot supply one on this host: the pinned asyncpg rejects PGlite's TLS
upgrade, and a connection that does succeed hangs in `engine.dispose()`.
`GHILLIE_TEST_DB` therefore also accepts a `postgresql+asyncpg://` URL, which
`tests/conftest.py` uses to reset the database's `public` schema per test and
initialize storage there. That reset needs a serial run, so the fixture raises
under `pytest-xdist` and the guides point at `uv run pytest` rather than
`make test`. Against Postgres 17 in a throwaway container, all 24 tests in the
three sync modules passed with no skips. The insert test fails with
`RegistrySyncError` when its repair is reverted, and the removal-count test
reports one deactivation when the enabled predicate is removed.

The disabled preview is asserted exactly, not by membership.
`test_sync_previews_only_disabled_linked_repositories` links four repositories,
disables two, and asserts the preview equals `["leynos/alpha", "leynos/beta"]`
in order with a count of two, while the two rows that were never disabled stay
enabled. `test_sync_bounds_the_left_disabled_preview` seeds 101 disabled rows
and four enabled ones, asserts the count is exactly 101, that the preview stops
at 100, and that no previewed slug belongs to an enabled repository. Mutation
check: reporting every `PRESERVE` decision instead of only disabled ones
(`if decision.transition is IngestionTransition.PRESERVE:`) fails both tests,
so neither can pass on a preview that echoes enabled rows. The mutation was
applied, observed to fail, and reverted; `ghillie/registry/sync.py` is
unchanged.

Startup bootstrap (D13, D29): `tests/e2e/test_runtime_bootstrap_e2e.py` starts
the packaged runtime with `GHILLIE_DB_BOOTSTRAP=create-all` on a fresh database
and asserts that one table from each layer exists and that `init_all_storage`'s
two log lines follow the runtime's start-up line. Together those show Granian's
ASGI interface delivered the lifespan event to
`StorageBootstrapMiddleware.process_startup`, and that the worker's application
logs reach the operator. The check is not vacuous: the fixture cannot answer
`GET /estates` without the tables, and the same assertions failed before D29
because the worker's log lines were discarded.

Residual gaps: the per-estate lock is in-process, so concurrent requests across
replicas are not serialized (single replica in MVP); adoption of an unowned row
and insertion of a new row are arbitrated atomically at the persistence
boundary (D28). OpenAPI conformance is structural only (paths, methods,
operation IDs, schema names and required properties) until Task 2.6.3.

## Plan of work

Stage A is this plan, the review, and approval. Each later milestone begins
with red tests (strict `xfail` with `raises=`), then the green change removes
the markers, then refactoring. Commit after each green step and each refactor,
gating every commit.

### EP-M1 (PR-A): sync preserves operator toggles and reports conflicts

Tests first. Add the named examples to
`tests/unit/test_registry_service_sync.py`; keep
`test_sync_updates_existing_silver_repository` (ad hoc adoption) unchanged.
`test_sync_disables_ingestion_for_inactive_catalogue_repository` keeps its
behaviour assertion and now also asserts that the inactive-row disable is
counted once in `repositories_updated`, never in `repositories_deactivated`,
and that the slug stays out of the left-disabled preview. Add
`tests/unit/test_registry_sync_policy.py` and
`tests/unit/test_registry_sync_state_machine.py` (O1).

Create `ghillie/registry/policy.py`, importing only `dataclasses` and `enum`,
and add `ghillie.registry.policy` to the `domain_ports` prefixes. The
`domain_ports` group is declared before `application`, so this prefix wins over
the generic `ghillie.registry` entry, exactly as `ghillie.registry.models` does
today; confirm with `make check-architecture`.

```python
class IngestionTransition(enum.StrEnum):
    ADOPT = "adopt"
    PRESERVE = "preserve"
    DISABLE_INACTIVE = "disable_inactive"
    DISABLE_REMOVED = "disable_removed"
    CONFLICT = "conflict"


@dataclasses.dataclass(frozen=True, slots=True)
class SilverIngestionState:
    is_linked: bool
    is_owned_by_estate: bool  # estate_id equals this estate, or is NULL
    ingestion_enabled: bool


@dataclasses.dataclass(frozen=True, slots=True)
class IngestionDecision:
    ingestion_enabled: bool
    transition: IngestionTransition


def decide_for_catalogue_repository(
    current: SilverIngestionState | None, *, catalogue_active: bool
) -> IngestionDecision: ...


def decide_for_removed_repository(
    current: SilverIngestionState,
) -> IngestionDecision: ...
```

In `ghillie/registry/sync.py`: load Silver rows for this estate, unowned rows,
and rows whose slug appears in the catalogue (so rows owned by other estates
are seen); remove `ingestion_enabled` from the field-update table; apply the
decisions, assigning `ingestion_enabled` only when it differs; drive
`repositories_created`, `repositories_updated`, `repositories_deactivated`, and
the new `SyncResult` fields `repositories_conflicted: list[str]` and
`repositories_left_disabled: list[str]` (capped at 100, with
`repositories_left_disabled_count: int`) from the transitions. Add keyword-only
`dry_run: bool = False` to `sync_from_catalogue` (roll back instead of
committing). Update module and service docstrings, including the incorrect
`enable_ingestion` and `disable_ingestion` return-value docs.

Write `docs/adrs/adr-0005-registry-sync-preserves-operator-ingestion-toggles.md`
(format of ADR-004) and amend
`docs/ghillie-bronze-silver-architecture-design.md` §9.2 and the users' guide's
"Enabling and disabling ingestion" section.

### EP-M2 (PR-B): estate port, service, and catalogue query

Create:

- `ghillie/estate/__init__.py`: docstring only.
- `ghillie/estate/models.py` (`domain_ports`): frozen, slotted dataclasses
  `EstateSummary`, `CatalogueImportSummary`, `RegistrySyncSummary`,
  `RepositoryQuery`, `RepositoryPage` (items are
  `ghillie.registry.models.RepositoryInfo`), `IngestionToggleOutcome`,
  `Page[T]`; constants `MAX_ESTATE_KEY_LENGTH = 64`, `MAX_PAGE_LIMIT = 500`,
  `DEFAULT_PAGE_LIMIT = 50`, `MAX_REQUEST_BODY_BYTES = 1_048_576`,
  `NEW_ESTATE_KEY_PATTERN`; pure `validate_new_estate_key` and
  `validate_estate_key_reference`.
- `ghillie/estate/errors.py` (`domain_ports`): `EstateError`,
  `EstateNotFoundError`, `InvalidEstateKeyError`, `InvalidPaginationError`,
  `CatalogueRejectedError(issues: tuple[Issue, ...])`,
  `RepositoryNotFoundError(owner, name)`, `EstateConflictError`,
  `StorageUnavailableError`, `RegistrySyncFailedError`.
- `ghillie/estate/ports.py` (`domain_ports`): the `EstateManagement`
  Protocol (see `Interfaces and dependencies`).
- `ghillie/catalogue/queries.py` (`outbound_adapter`):
  `list_estates(session_factory, *, limit, offset) -> list[EstateRow]` (estate
  plus latest import) and
  `get_estate_by_key(session_factory, key) -> EstateRow | None`.
- `ghillie/estate/service.py` (`application`, prefix `ghillie.estate` placed
  after the three `domain_ports` leaf prefixes):
  `EstateManagementService
  (session_factory, *, registry: RepositoryRegistryService)`.
  It parses text through a new `ghillie/catalogue/loader.py`
  `parse_catalogue_text(text)` (rejecting anchors and aliases, run in
  `asyncio.to_thread`; `load_catalogue` delegates to it), constructs a
  `CatalogueImporter` per call, passes the stored estate name when none is
  given (D18), holds a per-estate lock (D17), translates errors, logs each
  mutation (D21), and implements `dry_run` (D20).

Modify `ghillie/catalogue/importer.py`: keyword-only `dry_run` on
`import_catalogue` and `import_path`; `_ensure_estate` keeps the description.
Add `build_estate_service(session_factory)` to `ghillie/api/factory.py` so the
service has a production caller at this plateau.

Tests first: `tests/unit/test_estate_models.py` (O3),
`tests/unit/test_catalogue_parse_text.py` (empty, invalid YAML, duplicate keys,
anchors, aliases, alias bomb under 1 MiB, byte-order mark, schema failure,
happy path), `tests/unit/test_catalogue_queries.py`,
`tests/unit/test_estate_service.py` (each method's happy and unhappy paths,
translation of every underlying error, rename preservation, dry run leaves no
rows, lock serializes two concurrent imports),
`tests/unit/test_estate_pagination.py` (O2), and additions to
`tests/unit/test_catalogue_importer.py` (dry run, description kept).

### EP-M3 (PR-B): HTTP endpoints, error contract, bootstrap, and auth

Create `ghillie/api/estate/__init__.py` (docstring only),
`ghillie/api/estate/schemas.py` (request and response structs, D8), and
`ghillie/api/estate/resources.py` with `EstateCollectionResource.on_get`,
`CatalogueImportResource.on_post`, `RegistrySyncResource.on_post`,
`EstateRepositoryCollectionResource.on_get`, and
`RepositoryIngestionResource.on_patch`. The import resource reads at most
`MAX_REQUEST_BODY_BYTES + 1` bytes from `req.stream` (rejecting early on
`Content-Length`). Create `ghillie/api/auth.py` (D14) and
`ghillie/storage_bootstrap.py` (`composition_root` group, D13).

In `ghillie/api/errors.py` add `code` to the existing handlers and add handlers
for every `ghillie.estate.errors` type and `falcon.HTTPError` (D7). In
`ghillie/api/app.py` add `estate_service: EstateManagement | None = None`,
`api_token: str | None = None`, and
`bootstrap_engine: AsyncEngine | None = None` to `AppDependencies`; register
reporting routes and the session middleware only when both `session_factory` and
`reporting_service` are present (unchanged predicate), estate routes whenever
`estate_service` is present (no middleware needed: the service owns its units
of work), the auth middleware when `api_token` is set, and the lifespan
bootstrap when `bootstrap_engine` is set. In `ghillie/runtime.py` implement
D13's wiring and start-up log line, and read `GHILLIE_API_TOKEN` and
`GHILLIE_DB_BOOTSTRAP` (unknown values fail fast).

Update `specs/openapi.yml`: five operations (`listEstates`, `importCatalogue`,
`syncRegistry`, `listEstateRepositories`, `setRepositoryIngestion`), schemas,
`ErrorResponse` with optional `code`, `issues`, and `max_bytes`, and the bearer
security scheme.

Tests first: `tests/unit/test_api_estate_resources.py` (fake port; every
success shape; strict booleans; repeated query parameters; offset past end; O5
server half), `tests/unit/test_api_estate_errors.py` (O4 server half),
`tests/unit/test_api_auth.py` (no token configured; correct, wrong, and missing
token; health exempt), `tests/unit/test_storage_bootstrap.py` (creates every
table on an empty SQLite engine; idempotent), additions to
`tests/unit/test_api_app.py` (route families per dependency combination;
existing reporting tests unchanged), `tests/unit/test_runtime_wiring.py`
(estate-only, estate plus reporting, invalid bootstrap value), and
`tests/unit/test_openapi_estate_paths.py`.

End-to-end (D33). `tests/e2e/__init__.py`, `tests/e2e/conftest.py`, and
`tests/e2e/test_estate_management_e2e.py` prove this plateau over the wire,
without the CLI that lands in PR-C. The fixture builds the child environment
from `os.environ` minus every `PYTEST_*` variable, sets `GHILLIE_HOST`,
`GHILLIE_PORT`, `GHILLIE_DATABASE_URL` for a fresh SQLite file,
`GHILLIE_DB_BOOTSTRAP=create-all`, `GHILLIE_ALLOW_STUB_BROKER=1` and
`GHILLIE_API_TOKEN`, starts `[sys.executable, "-m", "ghillie.runtime"]` with
`start_new_session=True`, polls an authenticated `GET /estates` until it answers
`200 {"items": []}` for up to 20 seconds, retries on a fresh port when the
child exits early, and on teardown signals the process group with `SIGTERM` then
`SIGKILL`, printing the captured log when the test failed. The tests assert
that `/health` and `/ready` stay open without credentials, that `GET /estates`
answers `401` with `code: "unauthorized"`, and that an import, estate list,
registry sync and ingestion toggle each succeed under a bearer token and are
still visible to a later read in a separate client. Register the `e2e` marker in
`pyproject.toml` and put `pytest.mark.timeout(120)` on the module.

### EP-M4 (PR-C): CLI commands, rendering, and error mapping

In `ghillie/cli/control_plane.py` add
`ControlPlaneError(code, message, hint, status, issues)` with subclasses
`ControlPlaneHTTPError`, `ControlPlaneTransportError`, and
`ControlPlaneTimeoutError`, and
`request_json(method, path_segments, *, params=None, body=None)`, which quotes
each segment with `urllib.parse.quote(segment, safe="")`, serializes the body
once, and decodes leniently. In `ghillie/cli/output.py` add
`render_collection(items, *, columns, output, meta)` (aligned table; full
document for `json` and `yaml`) and `render_error(error, *, output)`.

Rewrite `ghillie/cli/commands/estate.py`: remove `_api_placeholder`; add a hint
table keyed by `code` (estate not found: run `ghillie estate list`; repository
not found: run `ghillie estate repo list --estate-key <key>`; catalogue
invalid: fix the listed issues; `not_found` with no specific code: the endpoint
is unavailable and the service may be in health-only mode (check
`GHILLIE_DATABASE_URL`); transport: check `--api-base-url`; timeout: the
operation may have completed and re-running is safe; `unauthorized`: set
`--auth-token` or `GHILLIE_AUTH_TOKEN`; otherwise see the service logs).
`estate import` reads the file as `utf-8-sig`, exits `2` with
`catalogue_file_unreadable` on I/O or decoding errors, `2` with
`invalid_estate_key` on a pattern mismatch, and `2` with `request_too_large`
when the serialized body exceeds the limit; it prints a prominent `SKIPPED`
line in table mode. Apply D2, D4, D5, D6, and D20. Keep
`ghillie/cli/commands/ingest.py` untouched.

Tests first: the estate CLI test modules (method, path, query, and body per
verb via `httpx.MockTransport`; local validation exits `2` with no request
recorded; O4 client half; O5 client half; pattern equality), split by concern
into `test_estate_import_commands.py`, `test_estate_sync_commands.py`,
`test_estate_list_commands.py`, `test_estate_repo_commands.py`, and
`test_estate_error_mapping.py`, `tests/unit/cli/test_output.py` additions,
`tests/unit/cli/test_estate_output_snapshots.py` (syrupy snapshots of `table`
and `yaml` output and of error output, from fixed fake responses; `json`
compared by parsed equality), `tests/unit/cli/test_estate_token_redaction.py`
(a distinctive token and an `--api-base-url` containing `user:pass@` never
appear in standard output, standard error, or logs captured with
`tests/helpers/femtologging_capture.py`, including for `500`, transport, and
non-JSON responses), and `tests/unit/cli/test_cli_import_closure.py` (O6).

### EP-M5 (PR-C): behavioural, snapshot, and end-to-end coverage

BDD harness. `tests/features/steps/test_estate_management_steps.py` uses a
synchronous fixture that owns one `asyncio.Runner`; inside it, it creates the
engine (`NullPool` for py-pglite, `StaticPool` for SQLite), runs
`init_all_storage`, builds the service and app, and wraps them in
`httpx.AsyncClient(transport=httpx.ASGITransport(app))`. A helper,
`tests/helpers/runner_transport.py` class
`RunnerTransport(httpx.BaseTransport)`, implements `handle_request` as
`runner.run(async_client.send(request))`. The fixture monkeypatches
`ghillie.cli.control_plane.httpx.Client` with a factory that adds
`transport=RunnerTransport(...)`, so the CLI's own client construction
(headers, timeout) still runs. All database access stays on the runner's loop.
Seed data through CLI steps; resolve catalogue paths against the repository
root.

`tests/features/estate_management.feature`:

```gherkin
Feature: Estate management through the operator CLI and HTTP API

  Background:
    Given a Ghillie service backed by an empty database

  Scenario: Operator imports a catalogue for a new estate
    When the operator imports "examples/wildside-catalogue.yaml" into estate "demo" at commit "c1"
    Then the command exits with code 0
    And the output reports at least 1 repository created
    And "estate list" lists the estate "demo"

  Scenario: Re-importing the same commit is skipped
    Given the operator has imported "examples/wildside-catalogue.yaml" into estate "demo" at commit "c1"
    When the operator imports "examples/wildside-catalogue.yaml" into estate "demo" at commit "c1" with JSON output
    Then the command exits with code 0
    And the JSON output field "skipped" is true
    And the JSON output field "skipped_reason" is "commit_already_imported"

  Scenario: A dry-run import changes nothing
    When the operator dry-run imports "examples/wildside-catalogue.yaml" into estate "demo" at commit "c1"
    Then the command exits with code 0
    And "estate list" lists no estates

  Scenario: Operator syncs the registry and lists repositories
    Given the operator has imported "examples/wildside-catalogue.yaml" into estate "demo" at commit "c1"
    When the operator runs "estate sync --estate-key demo"
    Then the command exits with code 0
    And "estate repo list --estate-key demo --active" lists "leynos/wildside"

  Scenario: Operator disables ingestion and it survives a re-sync
    Given estate "demo" has been imported at commit "c1" and synced
    When the operator runs "estate repo set --owner leynos --name wildside --ingestion-disabled"
    And the operator imports estate "demo" at commit "c2" and syncs it
    Then "estate repo list --estate-key demo --inactive" lists "leynos/wildside"
    And the last sync reported "leynos/wildside" as left disabled

  Scenario: Syncing an unknown estate fails with a structured error
    When the operator runs "--output json estate sync --estate-key missing"
    Then the command exits with code 3
    And the error code is "estate_not_found"
    And the error hint mentions "estate list"

  Scenario: Importing an invalid catalogue is rejected
    Given a catalogue file containing "projects: 42"
    When the operator imports that file into estate "demo" at commit "bad"
    Then the command exits with code 3
    And the error code is "catalogue_invalid"

  Scenario: Toggling an unknown repository fails
    When the operator runs "estate repo set --owner nobody --name nothing --ingestion-enabled"
    Then the command exits with code 3
    And the error code is "repository_not_found"

  Scenario: Invalid pagination is rejected before any request
    When the operator runs "estate repo list --estate-key demo --limit 0"
    Then the command exits with code 2
    And no HTTP request was sent
```

End-to-end. Extend the harness EP-M3 creates (D33) with the CLI, which cannot
exist before EP-M4. `run_cli` starts `[sys.executable, "-m", "ghillie.cli"]`
against the running server with the same child environment plus
`--api-base-url`, and the test drives import, estate list, sync, repository
list, disable ingestion, re-import `c2`, re-sync, and the inactive list; one
command also runs through the installed console script
(`Path(sys.executable).parent / "ghillie"`). Confirm the tests run in the CI
`generate-coverage` step; document `-m "not e2e"` as the opt-out. Regenerate
snapshots with `-p no:xdist`.

### EP-M6 (PR-C): documentation, roadmap, and final gates

- `docs/users-guide.md`: an "Estate management through the CLI and API"
  section (each command and endpoint with request and response examples, error
  codes, dry runs, the toggle rules including re-added and ad hoc repositories,
  `repositories_conflicted`, a bulk re-enable recipe using
  `ghillie --output json estate repo list` with `jq`, start-up variables
  `GHILLIE_DB_BOOTSTRAP`, `GHILLIE_API_TOKEN`, `GHILLIE_ALLOW_STUB_BROKER`);
  update the "Operator CLI scaffold" wording; retitle the Python snippets as
  programmatic alternatives.
- `docs/mvp-cli-specification.md`: apply D2, D4, D5, D6, D7, D16; add request
  and response shapes and the error-code table; replace the 2.5.1 placeholder
  note for estate verbs.
- `docs/ghillie-design.md`: new §8.5 "Estate-management control plane
  (Task 2.5.2)" recording D1, D2, D4–D10, D12–D21 and linking ADR-005; update
  §8.4's module tree and "Planned evolution" note to include
  `ghillie/api/estate/`; update §3.0 to say the estate verbs are live.
- `docs/developers-guide.md`: msgspec request and response structs (D8), the
  error-code convention (D7), the port-owned error vocabulary, the
  `RunnerTransport` BDD harness, running and opting out of `e2e` tests, and the
  docstring-only package-initializer rule for port packages.
- `docs/mvp-gap-analysis.md`: mark the estate-configuration gap closed.
- `docs/roadmap.md`: mark Task 2.5.2 done with an "Implemented" note, and add
  the D15 hand-off items to Task 2.5.5.

## Milestones and plateaus

- EP-M1. Outcome: syncs preserve operator toggles and report cross-estate
  conflicts instead of failing. Requirements: `RM-2.5.2-TOGGLE`, `TDD-REG-SYNC`
  amended by ADR-005. Acceptance: O1 discharged. Conformance: `SyncResult`
  gains fields (additive); no schema change; Hecate passes with the new
  `domain_ports` prefix. Recovery: revert PR-A. Remaining gaps: no endpoints.
  Compatibility decision: none.
- EP-M2. Outcome: the estate service is usable from Python with full tests and
  a production caller. Requirements: `RM-2.5.2-IMPORT`, `-SYNC`, `-LIST`,
  `-TOGGLE` at the application layer. Acceptance: O2 and O3 discharged; service
  tests pass. Conformance: new Hecate prefixes as specified; importer change is
  keyword-only and additive. Recovery: the package is additive. Remaining gaps:
  no HTTP or CLI exposure. Compatibility decision: none.
- EP-M3. Outcome: five endpoints, error contract, optional auth, and opt-in
  bootstrap. Requirements: `SPEC-EST-PATHS`, `TDD-API-LAYER`, `SPEC-SEC`.
  Acceptance: O4 and O5 server halves; existing API tests pass unmodified
  except for assertions that now also see `code`. Conformance: additive error
  field only; no trust-boundary change unless `GHILLIE_API_TOKEN` is set.
  Recovery: revert PR-B. Remaining gaps: CLI placeholders. Compatibility
  decision: none.
- EP-M4. Outcome: all estate verbs call the API. Requirements:
  `SPEC-EST-CMDS` (amended), `SPEC-EXIT`, `TDD-CLI-THIN`. Acceptance: O4, O5
  client halves and O6. Recovery: revert the CLI commits. Compatibility
  decision: none (pre-1.0; the verbs were placeholders).
- EP-M5. Outcome: the journey is proven in-process and across processes.
  Requirements: `RM-2.5.2-DONE`. Acceptance: nine scenarios and the e2e test
  pass in `make test` and in CI. Compatibility decision: none.
- EP-M6. Outcome: documentation and roadmap match behaviour. Acceptance: all
  gates pass. Compatibility decision: none.

## Concrete steps

Run from the repository root, sequentially:

```bash
set -o pipefail
BRANCH=$(git branch --show-current)
make check-fmt 2>&1 | tee "/tmp/check-fmt-ghillie-${BRANCH}.out"
make typecheck 2>&1 | tee "/tmp/typecheck-ghillie-${BRANCH}.out"
make lint 2>&1 | tee "/tmp/lint-ghillie-${BRANCH}.out"
make test 2>&1 | tee "/tmp/test-ghillie-${BRANCH}.out"
make markdownlint 2>&1 | tee "/tmp/markdownlint-ghillie-${BRANCH}.out"
make nixie 2>&1 | tee "/tmp/nixie-ghillie-${BRANCH}.out"
```

Focused loops, for example in EP-M1 (`--runxfail` shows the real failure behind
a strict `xfail`):

```bash
uv run pytest tests/unit/test_registry_service_sync.py -v -k preserves --runxfail
```

Expected red output:

```plaintext
FAILED tests/unit/test_registry_service_sync.py::test_sync_preserves_operator_disable - assert True is False
```

Manual check after EP-M3 (two terminals, repository root):

```bash
export GHILLIE_DATABASE_URL="sqlite+aiosqlite:///$PWD/.scratch-estate.db"
export GHILLIE_DB_BOOTSTRAP=create-all GHILLIE_ALLOW_STUB_BROKER=1
GHILLIE_HOST=127.0.0.1 GHILLIE_PORT=8089 uv run python -m ghillie.runtime
curl -s http://127.0.0.1:8089/estates
```

Expected:

```plaintext
{"items":[],"limit":50,"offset":0,"has_more":false,"next_offset":null}
```

Delete `.scratch-estate.db` afterwards.

## Validation and acceptance

- Tests: `make test` passes, including all new unit, property, state-machine,
  snapshot, BDD, and e2e tests; every red stage was observed and recorded in
  `Artefacts and notes`.
- Verification: O1–O6 discharged with their non-vacuity evidence and seeded
  mutations recorded.
- Lint and typecheck: `make check-fmt`, `make typecheck`, and `make lint`
  (Hecate, Ruff, Skylos) pass with no new suppressions beyond reasoned `noqa`
  comments of the kind already used for wide CLI commands.
- Documentation: `make markdownlint`, `make nixie`, and `make spelling` pass.
- Security: the token-redaction tests pass; the alias-bomb test completes
  within one second with `422`.

The end-to-end transcript in `Artefacts and notes` must show success criteria 1
to 5.

## Idempotence and recovery

Every step is re-runnable. Repeated imports of a `commit_sha` are skipped,
syncs are idempotent, toggles report `changed: false` when repeated, dry runs
roll back, and the bootstrap only creates missing tables. The e2e fixture uses
`tmp_path` and kills its process group. Roll back with `git revert` per pull
request.

## Artefacts and notes

### Red-stage failure lines

Each milestone's tests were written and observed failing before the
implementation. The observed lines were:

- PR-A, EP-M1: `test_sync_preserves_operator_disable` and
  `test_sync_keeps_readded_repository_disabled` failed with
  `assert True is False`; `test_sync_reports_cross_estate_conflict` raised
  `RegistrySyncError`; `test_sync_dry_run_leaves_registry_unchanged` raised
  `NotImplementedError`; and the O1 state machine failed with
  `sqlite3.IntegrityError: UNIQUE constraint failed:
  repositories.github_owner, repositories.github_name`,
  because the old loader could not see another estate's row.
- PR-B, EP-M2: `test_estate_service.py` raised `NotImplementedError` from the
  service stub, and the importer dry-run and rename tests exercised behaviour
  that did not exist.
- PR-C, EP-M4: the first CLI run failed at import because
  `ghillie.cli.commands.estate` had no `MAX_REQUEST_BODY_BYTES` or
  `NEW_ESTATE_KEY_PATTERN`.
- PR-C, EP-M5: the BDD feature, step definitions, `RunnerTransport`, and the
  e2e fixture were written before the harness that makes them runnable.

### O1 transition counter

The O1 state machine records every observed `IngestionTransition` in a
`collections.Counter` and asserts, in the same test, that the counter covers
every member. The witness seed produced all five transitions: `adopt`,
`preserve`, `disable_inactive`, `disable_removed`, and `conflict`. The
assertion is non-vacuous because a missing member fails the test rather than
merely reducing a statistic.

### O2 case count

The pagination walk enumerates 26 repository counts × 10 limits × 3 filter
values = 780 cases. It runs against `session_factory`, so the PostgreSQL
collation is exercised under py-pglite as well as SQLite.

### Seeded-mutation results

Each mutation was applied to the working tree, the focused suite was run, and
the file was restored; `git status` confirmed no residue. The O1 mutation was
run earlier on a disposable worktree at `2a56711`; the O2–O4 mutations were run
at `9bfc6ac`.

| Obligation | Mutation                                                                      | Observed failure                                                                                                                                           |
| ---------- | ----------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------- |
| O1         | Return `catalogue_active` for `PRESERVE` in `decide_for_catalogue_repository` | `test_sync_preserves_operator_disable` failed `assert True is False`; `test_sync_transitions_are_modelled` failed `AssertionError: leynos/wildside-mockup` |
| O2         | Fetch `limit` rows instead of `limit + 1` in `list_repositories`              | `test_walking_pages_visits_each_repository_exactly_once` failed `AssertionError: paging should cover the same repositories in order`                       |
| O3         | Drop the length bound from `validate_estate_key_reference`                    | The 65-character row failed `DID NOT RAISE InvalidEstateKeyError`                                                                                          |
| O4         | Map `EstateNotFoundError` to `500` instead of `404`                           | `test_estate_not_found` failed its status assertion                                                                                                        |

The field-update mutation the plan previously named, re-adding
`("ingestion_enabled", cat_repo.is_active)` to `sync.py`, was also run and both
O1 tests passed. The policy block reasserts the final flag, so the mutation is
not usable as non-vacuity evidence for the final-flag invariant.

O5's non-vacuity is structural rather than a seeded mutation: the boundary
bodies are padded with multibyte characters and JSON-escaped newlines, so a
check on characters instead of bytes cannot pass. O6's closure test fails if
any forbidden module is imported, which is the property itself.

### End-to-end transcript (success criteria 1–5)

The transcript below was produced by a scratch driver that imports
`tests.e2e.conftest._start_server`, `_stop`, and `run_cli`, starts the packaged
runtime on a free port, and drives the console script over real HTTP. The
tracked equivalent is `tests/e2e/test_estate_management_e2e.py`. JSON documents
are pretty-printed here for readability; the CLI emitted each as one line.

```text
== Criterion 1: empty database answers GET /estates ==
$ curl -s http://127.0.0.1:49575/estates
HTTP 200
{
  "items": [],
  "limit": 50,
  "offset": 0,
  "has_more": false,
  "next_offset": null
}

== Criterion 2: import the catalogue ==
$ ghillie --api-base-url <url> estate import --estate-key demo \
    --catalogue-path examples/wildside-catalogue.yaml --commit-sha abc123
exit=0
estate_key: demo
commit_sha: abc123
state: succeeded
dry_run: false
skipped: false
skipped_reason: -
registry_sync_required: true
projects.created: 2
projects.updated: 0
projects.deleted: 0
components.created: 7
components.updated: 0
components.deleted: 0
repositories.created: 6
repositories.updated: 0
repositories.deleted: 0
edges.created: 6
edges.updated: 0
edges.deleted: 0

== Criterion 3: sync the registry ==
$ ghillie --api-base-url <url> estate sync --estate-key demo
exit=0
estate_key: demo
state: succeeded
dry_run: false
repositories_created: 6
repositories_updated: 0
repositories_deactivated: 0
repositories_conflicted: []
repositories_left_disabled: []
repositories_left_disabled_count: 0

== Criterion 4: list repositories as JSON ==
$ ghillie --api-base-url <url> --output json estate repo list --estate-key demo
exit=0
{
  "estate_key": "demo",
  "has_more": false,
  "items": [
    {"default_branch": "main", "documentation_paths": [],
     "ingestion_enabled": true, "name": "ortho-config", "owner": "leynos"},
    {"default_branch": "main", "documentation_paths": [],
     "ingestion_enabled": true, "name": "pg-embedded-setup-unpriv",
     "owner": "leynos"},
    {"default_branch": "main", "documentation_paths": [],
     "ingestion_enabled": true, "name": "rstest-bdd", "owner": "leynos"},
    {"default_branch": "main",
     "documentation_paths": ["docs/roadmap.md", "docs/adrs/"],
     "ingestion_enabled": true, "name": "wildside", "owner": "leynos"},
    {"default_branch": "main", "documentation_paths": [],
     "ingestion_enabled": true, "name": "wildside-engine", "owner": "leynos"},
    {"default_branch": "main", "documentation_paths": [],
     "ingestion_enabled": true, "name": "wildside-mockup", "owner": "leynos"}
  ],
  "limit": 50,
  "next_offset": null,
  "offset": 0
}

== Criterion 5: disable ingestion, re-import, re-sync ==
$ ghillie --api-base-url <url> estate repo set --owner leynos --name wildside \
    --ingestion-disabled
exit=0
owner: leynos
name: wildside
ingestion_enabled: false
changed: true

$ ghillie --api-base-url <url> estate import --estate-key demo \
    --catalogue-path examples/wildside-catalogue.yaml --commit-sha def456
exit=0
estate_key: demo
commit_sha: def456
state: succeeded
dry_run: false
skipped: false
skipped_reason: -
registry_sync_required: true
projects.created: 0
projects.updated: 0
projects.deleted: 0
components.created: 0
components.updated: 0
components.deleted: 0
repositories.created: 0
repositories.updated: 0
repositories.deleted: 0
edges.created: 0
edges.updated: 0
edges.deleted: 0

$ ghillie --api-base-url <url> --output json estate sync --estate-key demo
exit=0
{
  "dry_run": false,
  "estate_key": "demo",
  "repositories_conflicted": [],
  "repositories_created": 0,
  "repositories_deactivated": 0,
  "repositories_left_disabled": ["leynos/wildside"],
  "repositories_left_disabled_count": 1,
  "repositories_updated": 0,
  "state": "succeeded"
}

$ ghillie --api-base-url <url> --output json estate repo list --estate-key demo \
    --inactive
exit=0
{
  "estate_key": "demo",
  "has_more": false,
  "items": [
    {"default_branch": "main",
     "documentation_paths": ["docs/roadmap.md", "docs/adrs/"],
     "ingestion_enabled": false, "name": "wildside", "owner": "leynos"}
  ],
  "limit": 50,
  "next_offset": null,
  "offset": 0
}
```

### Known limitation: `estate list` reads one page

`ghillie estate list` takes no `--limit` or `--offset`, so it always requests
the service default of 50 estates and renders only that first page. The
document is a page envelope, so `has_more` and `next_offset` are visible in
`json` and `yaml` output, but the command cannot follow them. This is a
deliberate scope boundary for Task 2.5.2: the estate catalogue is expected to
hold far fewer than 50 estates, and the repository listing — the collection
that can grow without bound — does expose paging. A future task that needs to
enumerate more estates must add the paging options rather than assume the
current command is complete.

### Known limitation: legacy estate keys cannot be re-imported through the CLI

D16 requires the CLI to pre-validate every import key against the creation
pattern `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`, and EP-M4 repeats that
requirement. The service applies the same pattern only when it creates an
estate, so an estate created earlier through Python may hold a key the CLI
rejects. `ghillie estate import` exits `2` with `invalid_estate_key` for such a
key and sends no request, while `POST /estates/{estate_key}/catalogue-import`
re-imports into the existing estate successfully.

The HTTP workaround needs a routable key. Falcon decodes `%2F` before routing,
so a key containing `/` misses the estate route and returns `404` with
`not_found`; such an estate cannot be re-imported through either interface.
`tests/unit/test_api_estate_errors.py::test_estate_key_with_encoded_slash_is_not_found`
pins that route miss.

The approved rule and legacy reachability conflict. Because D16 is an explicit
EP-M4 requirement, this plan keeps the CLI behaviour and records the limitation
rather than revising the rule without authorization. The limitation is
documented in the users' guide. A future task that needs legacy-key re-import
from the CLI must change D16 so that creation validation stays with the
service, which can determine whether the estate already exists, and add a
CLI-to-service regression test.

## Interfaces and dependencies

No new dependencies.

```python
# ghillie/estate/ports.py
class EstateManagement(typ.Protocol):
    async def list_estates(self, page: PageRequest) -> Page[EstateSummary]: ...
    async def import_catalogue(
        self, estate_key: str, request: CatalogueImportRequest
    ) -> CatalogueImportSummary: ...
    async def sync_registry(
        self, estate_key: str, *, dry_run: bool
    ) -> RegistrySyncSummary: ...
    async def list_repositories(
        self, estate_key: str, query: RepositoryQuery
    ) -> RepositoryPage: ...
    async def set_ingestion(
        self, owner: str, name: str, *, enabled: bool
    ) -> IngestionToggleOutcome: ...


# ghillie/catalogue/loader.py
def parse_catalogue_text(text: str) -> Catalogue: ...


# ghillie/storage_bootstrap.py
async def init_all_storage(engine: AsyncEngine) -> None: ...


# ghillie/cli/control_plane.py
import http  # under `if TYPE_CHECKING:`


class ControlPlaneClient:
    def request_json(
        self,
        method: http.HTTPMethod,
        path_segments: cabc.Sequence[str],
        *,
        params: cabc.Mapping[str, str] | None = None,
        body: cabc.Mapping[str, object] | None = None,
    ) -> dict[str, object]: ...
```

Endpoint contract (all success bodies JSON):

| Method and path                                | Request                                                                   | Success                                                                                                                                                                                                                |
| ---------------------------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /estates`                                 | query `limit?`, `offset?`                                                 | `200 {"items": [{"key", "name", "description", "last_import": {"commit_sha", "imported_at"} \| null}], "limit", "offset", "has_more", "next_offset"}`                                                                  |
| `POST /estates/{estate_key}/catalogue-import`  | query `dry_run?`; body `{"commit_sha", "estate_name"?, "catalogue_yaml"}` | `200 {"estate_key", "commit_sha", "state", "dry_run", "skipped", "skipped_reason", "registry_sync_required", "projects", "components", "repositories", "edges"}`, each count group `{"created", "updated", "deleted"}` |
| `POST /estates/{estate_key}/registry-sync`     | query `dry_run?`                                                          | `200 {"estate_key", "state", "dry_run", "repositories_created", "repositories_updated", "repositories_deactivated", "repositories_conflicted", "repositories_left_disabled", "repositories_left_disabled_count"}`      |
| `GET /estates/{estate_key}/repositories`       | query `ingestion_enabled?`, `limit?`, `offset?`                           | `200 {"estate_key", "items": [{"owner", "name", "default_branch", "ingestion_enabled", "documentation_paths"}], "limit", "offset", "has_more", "next_offset"}`                                                         |
| `PATCH /repositories/{owner}/{name}/ingestion` | body `{"ingestion_enabled": bool}`                                        | `200 {"owner", "name", "ingestion_enabled", "changed"}`                                                                                                                                                                |

Error contract:

| Endpoint              | Failure                                              | Status | `code`                   |
| --------------------- | ---------------------------------------------------- | ------ | ------------------------ |
| any non-health route  | token configured and missing or wrong                | 401    | `unauthorized`           |
| any                   | unroutable path (including keys containing `/`)      | 404    | `not_found`              |
| import                | key fails the creation pattern                       | 400    | `invalid_input`          |
| other estate routes   | key empty or longer than 64                          | 400    | `invalid_input`          |
| import, toggle        | not JSON, unknown, missing, null, or over-long field | 400    | `invalid_input`          |
| import, toggle        | unsupported media type                               | 415    | `unsupported_media_type` |
| import                | body over 1 MiB                                      | 413    | `payload_too_large`      |
| import                | YAML invalid, anchors or aliases, or schema failure  | 422    | `catalogue_invalid`      |
| sync, repository list | estate unknown                                       | 404    | `estate_not_found`       |
| list routes           | bad `limit`, `offset`, or `ingestion_enabled`        | 400    | `invalid_input`          |
| toggle                | repository unknown                                   | 404    | `repository_not_found`   |
| import, sync          | uniqueness conflict                                  | 409    | `conflict`               |
| any database route    | database unreachable                                 | 503    | `storage_unavailable`    |
| sync                  | other database failure                               | 500    | `registry_sync_failed`   |

## Revision note

- 2026-10-16: initial draft from Wyvern reconnaissance.
- 2026-10-16: revised after the expert-panel review (verdict: proceed with
  conditions). Changes: delivery split into three pull requests with
  per-request tolerances; port-owned error vocabulary and `domain_ports`
  placement for policy, models, errors, and ports; docstring-only package
  initializers; independent route-family predicates; cross-estate `CONFLICT`
  handling; corrected fail-closed claim; opt-in schema bootstrap and estate
  routes decoupled from reporting configuration (D13); optional bearer auth
  (D14); YAML anchor and alias rejection with threaded parsing; uniform
  `issues` shape and `code` on all errors including existing handlers and
  Falcon's own; paginated estate list with `next_offset`; strict booleans;
  `415`; request-body size semantics; timeout and route-miss CLI handling; dry
  runs (D20); estate rename fix (D18); concurrency and storage error mapping
  (D17); ADR-005 for D3; O1 re-targeted at the real sync code with an
  assertable transition counter; O2 made exhaustive; O3 corrected for Falcon's
  path decoding; new O5 (size agreement) and O6 (CLI import closure); a
  runner-owned event loop and a monkeypatched `httpx.Client` for the BDD
  harness; a hardened e2e fixture that strips `PYTEST_*` variables; expanded
  edge cases. Remaining work is unchanged in shape: approval, then EP-M1
  onwards.
- 2026-11-19: added D33, which moves the HTTP end-to-end suite from EP-M5 into
  EP-M3 so each pull request carries an end-to-end journey in its own range;
  EP-M5 now extends that harness with the CLI journey.
