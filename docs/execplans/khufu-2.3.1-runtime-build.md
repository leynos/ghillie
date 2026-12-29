# Khufu 2.3.1. Make Ghillie's image build reproducible without runtime Git

This ExecPlan is a living document. Keep `Constraints`, `Tolerances`, `Risks`,
`Progress`, `Surprises & discoveries`, `Decision log`,
`Outcomes & retrospective`, `Conformance basis`, and `Verification plan`
current.

Status: IN PROGRESS. The revised loopback and recipe controls passed. Repeat
the warm operator test and repository gates for this revision. Earlier warm
results apply only to their recorded candidates. Cold qualification remains
open.

Branch: `khufu-2.3.1-runtime-build`

Roadmap item: Khufu 2.3.1 image-build witness; Ghillie application task 4.2.2
remains separate.

## Purpose / big picture

Khufu's frozen build path must be able to build the actual Ghillie source
revision `bbdfa6177783d620ec905c1f3171669bdb07c6a1`. The observed image build
fails during the final dependency installation because a VCS dependency needs
Git and the final stage does not contain it. Use locked, non-editable,
no-development dependency installation in the builder with `uv.lock`, then
transfer only runtime artefacts into the final stage. Keep Git in the builder
for VCS resolution and keep the final runtime free of Git and build tooling.

The outcome is a reproducible rootless Podman image build using the exact
immutable Khufu candidate `02606b9` as the orchestration witness. This
candidate identity must be resolved to a full commit and recorded before
implementation. Any local overlay used to exercise the candidate is separate
evidence: record its exact content and limitation, and do not claim that an
overlay proves a merged Khufu release or consumer adoption.

## Conformance basis

- Khufu roadmap 2.3.1 covers frozen build contexts, drift detection, qualified
  image identity, and real consumer build witnesses. Khufu 2.3.2 owns archive
  export and kind import.
- Ghillie roadmap 4.2.2 separately owns promoting `asyncpg` to runtime
  dependencies and proving it in the built image. This plan does not implement
  or close 4.2.2.
- Ghillie design and packaging contracts in `docs/`, the rootless Podman
  substrate, and the locked dependency workflow govern this image change.
- Current source baseline is `bbdfa6177783d620ec905c1f3171669bdb07c6a1`.
  Verify the branch head and relevant Dockerfile/dependency lock inputs before
  implementation.
- Khufu build candidate is `02606b9` as supplied by the parent task. Resolve
  and record its full immutable commit ID and exact base. Do not fetch a moving
  branch tip as a substitute.

## Constraints

- Keep Git and any required build-only tools in the builder stage. The final
  runtime stage must not contain Git, compilers, package managers beyond what
  the application needs, or source-control credentials.
- Install dependencies in the builder with
  `uv sync --locked --no-editable --no-dev` using the repository `uv.lock`. Use
  the identical absolute virtual environment path and identical pinned Python
  base image digest in builder and runtime stages. Keep resolution locked.
  Ghillie's builder alone provides Rust 1.93.1 for the existing native
  dependency. Neither the Ghillie runtime nor an end user installing the Khufu
  wheel needs a Rust toolchain. This changes no Khufu dependency.
- Do not promote `asyncpg` or change the runtime dependency group in this task.
  Keep that application correction and its packaged-driver test for Ghillie
  task 4.2.2.
- Keep image stages and dependency flow explicit. Copy only the installed
  runtime environment or built wheel artefacts needed for the app. No Git
  repository or credential material enters the final image. The final image
  inspection must prove Git, Cargo, Rust, and C compiler executables are absent.
- Build with the direct immutable Khufu candidate 02606b9 where feasible and
  record any overlay needed to bridge missing candidate functionality. An
  overlay's diff and digest are evidence of a test limitation, not of candidate
  or release adoption.
- Use rootless Podman for the real build. Do not add Docker or k3d compatibility
  and do not use rootful fallback.
- Do not make Ghillie runtime behaviour or report-domain smoke claims from image
  build success alone.

## Tolerances

Compare against Ghillie baseline `bbdfa6177783d620ec905c1f3171669bdb07c6a1`.
Count changed non-ExecPlan files using `git diff --name-only BASE...HEAD` and
net lines using `git diff --numstat`. Dockerfile and dependency configuration
are configuration; tests and executable scripts are code; prose outside
ExecPlans is documentation. Exclude all ExecPlan files from every size budget.

- Files: stop above 8 changed non-ExecPlan files.
- Code: stop above 290 net lines.
- Configuration: stop above 150 net lines.
- Documentation: stop above 100 net lines, excluding ExecPlans.
- Dependencies: stop if a new runtime or development dependency is needed.
- Architecture: stop if Git must be present in the final runtime or dependency
  resolution cannot use pinned inputs.
- Interface: stop if the app entrypoint or external runtime contract must
  change for this packaging repair.
- Iterations: stop after three focused build-repair rounds.
- Ambiguity: stop if the VCS dependency cannot be materialized as a locked
  builder artefact without altering its accepted version/source.

The lead approved the revised file and test budgets for PR 271. A separate
operator test exercises the real image without assuming the ordinary suite has
a prepared cache. Design corrections and targeted mutations account for the
remaining increase. Configuration and prose budgets remain unchanged.

## Risks

- Risk: a builder-produced environment includes unintended build tools or
  credentials. Severity: high. Likelihood: medium. Mitigation: inspect the
  final image filesystem and installed distributions, and use only build-stage
  credentials if they are genuinely required.
- Risk: the fix masks the separate asyncpg runtime omission. Severity: high.
  Likelihood: medium. Mitigation: test only the Git-dependent dependency
  installation and explicitly record asyncpg as unresolved under 4.2.2.
- Risk: an overlay creates false confidence in the immutable Khufu candidate.
  Severity: medium. Likelihood: medium. Mitigation: record candidate commit,
  overlay diff digest, commands, and exact capability supplied by the overlay.

## Progress

- [x] Read Ghillie `AGENTS.md`.
- [x] Confirm worktree head `bbdfa6177783d620ec905c1f3171669bdb07c6a1`.
- [x] Confirm CodeGraph finds the Ghillie image build path and runtime entry
  point.
- [x] Review plan before implementation.
- [x] Reproduce the final-stage Git failure with the pinned Khufu candidate.
- [x] Fix locked dependency installation in the builder and clean runtime
  stage.
- [x] Build and inspect the resulting rootless Podman image.

- [x] Qualify `d87c539cf6be2fc90ef90c223dc119b73de15528` with fmt, check-fmt,
  typecheck, lint, test (1,747 passed and 17 skipped with a precomputed
  Hypothesis Unicode cache), markdownlint, nixie and helm-lint. GitHub run
  52132005072 and CodeScene passed on that revision.
- [x] Repair builder prerequisites and exercise both image controls.
- [x] Qualify `2a11d890b2d257edf3108777a4333a5e214ae3ea` with formatting,
  typecheck, lint, test, workflow contracts, Markdown, Mermaid and Helm lint.
  After precomputing the Hypothesis Unicode tables, 1,754 tests passed, 17
  skipped and 12 snapshots passed. Hosted lint-test 52136036291 and CodeScene
  passed. The separate image check ran without a skip.
- [x] Exercise the missing-Git installation control and repeat the warm
  operator check for review 8125020498.
- [ ] Renew repository gates and hosted review after the test and guide edits.
- [ ] Obtain cold source build evidence under compiler admission.

## Surprises & discoveries

- Two test runs with cold Hypothesis Unicode tables failed the input
  generation health check. Precomputing the tables preserved the health check.
  These were test setup failures, separate from a cold image build.
- The locked FemtoLogging source uses Rust edition 2024. The builder needs
  a compatible Cargo and compiler, plus Perl FindBin for vendored OpenSSL.

- The observed failure is specifically the final dependency install requiring
  Git. Separately, design §3.2 records `asyncpg` in the development dependency
  group while the Dockerfile installs without that group. That second issue is
  deliberately deferred to Ghillie 4.2.2.
- The direct Khufu candidate may need an overlay to expose the 2.3.1 build path.
  Record the overlay's exact scope and digest. The image result then witnesses
  the candidate plus overlay, not the unmodified candidate.

## Decision log

- Pin Rust 1.93.1 slim trixie to the image manifest
  `sha256:c0a38f5662afdb298898da1d70b909af4bda4e0acff2dc52aea6360a9b9c6956`.
  Select that toolchain explicitly to avoid following the checkout's floating
  stable channel.
- Pin Git `1:2.47.3-0+deb13u1`, build-essential `12.12`, Perl
  `5.40.1-6+deb13u1` and `uv==0.13.2` in build-tools. Review these pins with
  the Python base. Debian repository availability can still change.
- Use only a disposable copy of a private wheel cache prepared under host
  compiler admission. Exclude Maturin, force uv offline and disable the
  container network. Treat this as warm evidence only.

- Resolve the VCS dependency and install pinned artefacts during image build
  using builder-stage tooling. Keep Git and build-only tools out of final image.
- Keep `asyncpg` promotion and Ghillie report-domain smoke work in their
  separate 4.2.2 and 4.2.3 tasks.
- No runtime API or application configuration change is authorized by this
  plan.

## Outcomes & retrospective

### EP-M1. Frozen baseline

On 27 December 2026 the Khufu planning commit
`02606b95789ce7417c0d851c300dacf4ece6e0bd` had parent
`9e1870a73a09bdc25eb525ed2fceb40e45d6948e` and Git tree
`804d423de9c8a8b5c5fb918125cf0849a1fa3efa`. It lacks the build adapter. The
installed development wheel incorporated the 2.3.1 implementation and
predecessor integration with `e4dab8efceac3b82c6cceb0fc730908219c2ebf7`. The
leased experiment retained `khufu-runtime.patch`, the binary Git diff from that
planning commit over khufu, pyproject.toml and uv.lock. This adds frozen
staging, the Podman adapter and durable intent and outcome recording. No
Ghillie input was changed by the overlay.

- Runtime patch SHA-256
  `1c4a969cb656793c55ca41dac3929c9f6fdaea9598959d55e9171ab84cdad3f5`.
- Installed Khufu wheel SHA-256
  `fc4ef8cb17498b56b6321f3765a1fa0d18d7acbd7e8e91b4ea719cf90338816a`.
- Ghillie baseline fingerprint
  `c5fae0b3194417b66a230b10c67ef862ac45ba1ac472a80e88eae8772b62db6e`.

The first attempt correctly refused an in-repository ledger. The external
private workspace then recorded failure with exit 7 and no image. A separate
rootless Podman 5.8.2 build exited 1 in the runtime wheel install. Git version
lookup failed with errno 2. Both reservations were absent afterwards.

### EP-M2. Installation and negative controls

The original recipe failed the new installation check because it had no builder
sync. The corrected recipe passed all six checks under
`uv run --locked --offline pytest -q tests/test_runtime_image.py`. Removing the
lock flag, lock input or Git, relocating the virtual environment and injecting
a runtime pip install each triggered its own rejection. Focused Ruff and ty
checks passed. The root lock file was unchanged.

### EP-M3. Warm rootless build

The context was a clean export of Ghillie planning checkpoint
`99bd6af55e20d3cb0e210d16c5204c845a76aceb` plus the revised Dockerfile, two
guides and focused test, before this evidence update. The Dockerfile SHA-256 was
`f3c15145e443ad0d15dd79edfe2ab6506bcfe471661ef86b2769f2c26fa69be9`. The frozen
fingerprint was
`2928675f3f4689921574cff7496abe8992dc3f2bb1913d2c57363fbb51557f9d`.

The managed host's cached CPython 3.14 wheel for FemtoLogging came from the
locked Git revision `691a73962df8f99308a82348d99c4f707c245e63`. uv rejects a
Git requirement under UV_NO_BUILD_PACKAGE even with this wheel present.
Instead, a private uv cache held the matching wheel and its unpacked entry. A
locked host sync populated the remaining inputs. After preparing the tools
stage, the offline rootless build from the developer guide installed 27
packages without container network access. A separate offline replay of the
frozen stage reused that installation. The installed Khufu probe then built
from the same layers with `--pull=never --platform linux/amd64`, verified the
staged inputs and reopened the ledger. Both builds exited zero and produced the
same ID.

- FemtoLogging wheel SHA-256
  `6d4cac119a07111d7c2918a9a3a8d7747338bd5b91e1d1798cac4b400eacb3aa`.
- Native extension SHA-256 in both the wheel and the image
  `a5f996cd235d3a08ab60edbe627c90a30d568027ec1c0e2b2e9dd59b42f2c9cd`.
- Image ID
  `d8e69ff8945b7f3374a0701d238a81c243a08e72423cfdea483e0edfc8c56f8b`.
- Manifest digest
  `sha256:e5295f533a54da4f25de0ef191d2c3ac063e0512c9f24f8d99182a00b05e78ca`.

The installed Ghillie 1.0.0 and FemtoLogging 0.1.0 imports ran as UID 1000 from
/app/.venv. The direct URL metadata matched the full Git pin. Checks found no
Git, Cargo, rustc, C compiler or uv executable, Git checkout or credential file
under the inspected application, home and system paths. The base includes
/usr/share/gcc data. The runtime correctly refused a missing broker. With
GHILLIE_ALLOW_STUB_BROKER=1 the default command served HTTP 200 on /health
inside the isolated container. The driver asyncpg was absent. No report
operation, cold build or published Khufu was qualified.

The owned container was stopped and removed. The harness removed its private
stages. After ID verification both the local build tag and the Khufu tag were
removed without pruning shared layers. Both absence checks exited 1.

## Verification plan

Model the image as two stages. The builder receives the source revision, locked
dependency inputs, Git, and any explicitly required build tools. It produces
pinned wheels or an installed runtime environment. The final stage receives
only runtime artefacts and runtime libraries. It has no Git executable and no
VCS credentials. The builder may resolve a VCS dependency only at its locked
immutable revision.

Verify these obligations:

1. The unmodified baseline reproduces the final install failure because Git is
   unavailable at that stage. Classify it by the specific executable-not-found
   evidence and distinguish it from registry resolution, DNS, TLS, or other
   network failures. Capture bounded error classification and exit status only,
   without credentials or unrestricted build logs.
2. The repaired build runs `uv sync --locked --no-editable --no-dev` from
   `uv.lock` with builder-stage Git. Builder and runtime stages use the same
   absolute virtual environment path and pinned Python base image digest. The
   resulting runtime imports the FemtoLogging distribution at the locked Git
   revision without Git, Cargo, Rust, or C compiler executables in the final
   image.
3. The final image starts its configured Ghillie runtime process and has the
   expected installed application distribution. This check is packaging
   evidence only; full report-domain behaviour remains 4.2.3.
4. The asyncpg dependency state is unchanged by this PR and remains explicitly
   pending 4.2.2. Do not treat successful Git dependency installation as driver
   qualification.
5. The Khufu candidate is the resolved full commit for `02606b9`. If an overlay
   is used, record its diff and digest, verify no consumer Dockerfile or
   dependency behaviour is hidden, and state exactly what the candidate could
   not do without it.
6. Retry and cleanup are bounded. Remove only images and build artefacts
   created by this task, identified by their recorded digest/tag.

Use the Ghillie focused image-build test and rootless Podman. First run the
baseline and capture the expected final-stage failure. Verify the failure says
Git executable is unavailable; classify any registry, name resolution, TLS, or
connectivity failure separately and do not call it the target defect. Then
apply the minimal Dockerfile change and rerun. Add an intentional negative
control that removes Git from the builder stage or routes final install through
the old path and proves the exact failure returns. Add another assertion that
fails if Git is present in the final image. Restore the correct Dockerfile
before the final green run. Verify both the process-level `git` availability
during builder installation and absence of Git from the runtime image.

## Interfaces and dependencies

Keep the Ghillie container entrypoint, environment variable names, chart,
application API, and runtime dependencies unchanged. Limit the implementation
to the Dockerfile and focused image-build assertions unless evidence requires a
small build helper update. No new dependency is planned.

## Plan of work

### EP-M1. Reproduce the pinned-candidate failure

Resolve the full commit for Khufu candidate `02606b9`, verify its base, and
record the exact Khufu source tree digest separately from any overlay diff
digest. Record an overlay as a separate tree/input, never as part of the
immutable candidate ID. Build Ghillie baseline
`bbdfa6177783d620ec905c1f3171669bdb07c6a1` with rootless Podman using that
candidate. Reproduce the final dependency install failure due to missing Git.
Ensure failed image layers and staging objects created by this test are cleaned
up by exact identity.

### EP-M2. Separate builder installation from runtime contents

Write a failing test that identifies the builder-stage requirement and
final-image prohibition. Adjust only the build stages so locked dependencies
are materialized while Git is available during build and only runtime artefacts
reach the clean final stage. Do not change asyncpg dependency groups. Rebuild
the image and inspect its contents and runtime entrypoint.

### EP-M3. Qualify through the pinned Khufu build path

Use the direct immutable Khufu candidate and the real Ghillie source revision
to perform the rootless image build. Record the resulting image digest and the
candidate/overlay limitation. Run the exact negative controls, restore the
correct implementation, and confirm the final image excludes Git. Stop short of
chart deployment, asyncpg qualification, and report-domain parity.

## Concrete steps

Working directory: this Ghillie worktree. Confirm the full current base and the
exact candidate/overlay before any build. Run focused tests red first, then the
same tests green. Run the repository's relevant image contract and Dockerfile
lint checks after implementation. Repeat full gates before committing.

## Validation and acceptance

- Pinned baseline reproduces the Git-missing final dependency installation
  failure.
- Pinned build candidate can build the corrected image from locked dependency
  inputs using rootless Podman.
- Git is available only in the build stage and absent from the final runtime.
  Cargo, Rust, and C compiler executables are absent as well.
- Builder and runtime use the same absolute virtual environment path and the
  identical pinned Python base image digest.
  `uv sync --locked --no-editable --no-dev` succeeds from `uv.lock`, and
  FemtoLogging imports from its locked revision.
- `asyncpg` remains unchanged and is recorded as pending Ghillie 4.2.2.
- Candidate identity and overlay limitation are explicit; no release or
  unmodified-candidate claim is made when an overlay is used.
- Image build evidence does not claim Ghillie application or report-domain
  parity.

## Idempotence and recovery

The build is repeatable for identical source, lock, and candidate inputs. If
the build fails, retain the bounded failure summary and remove only the
task-owned failed image/tag and layers that the builder can safely remove. If
the Khufu overlay changes, record a new digest and rerun the candidate build.
Do not silently rebase, update the source revision, or claim the old build
still applies.

## Artefacts and notes

Record full Ghillie source revision, full Khufu candidate revision and base,
Khufu source tree digest, overlay digest and scope if any, repaired Ghillie
image ID/digest, Podman version, locked dependency identity, failure and
success exit codes, image ID/digest, final image Git check, cleanup result, and
unresolved asyncpg limitation. Do not store credentials or unbounded logs.

## Milestones and plateaus

- EP-M1: exact baseline failure and candidate identity recorded.
- EP-M2: minimal builder/runtime stage fix with focused red/green evidence.
- EP-M3: rootless Podman image qualification and cleanup.

## Revision note

- 2026-12-27: Initial plan drafted from Ghillie source revision
  `bbdfa6177783d620ec905c1f3171669bdb07c6a1` and the Khufu 2.3.1 build witness.
  The distinct asyncpg correction remains Ghillie 4.2.2.

- 2026-12-27: Review fixed builder installation to locked `uv sync` with
  `--no-editable --no-dev`, identical absolute venv path and pinned Python base
  digest across stages. Added FemtoLogging locked-revision import and final
  image checks for Git, Cargo, Rust, and C compiler absence. Distinguished
  missing-Git failure from registry/network errors and separated Khufu source,
  overlay, and repaired Ghillie image identities. Approved for implementation
  after the requested independent plan review.

- 2026-12-27. Recorded the warm offline installation, installed candidate
  overlay and verified teardown. Keep full gates and cold-build evidence
  distinct from the successful warm probe.

- 2026-12-27. Addressed PR 271 review on builder tools, environment guards,
  operational verification and stale design examples. The earlier image
  receipts apply only to the earlier recipe.

## Review qualification

FemtoLogging `691a73962df8f99308a82348d99c4f707c245e63` uses Maturin, edition
2024, PyO3 0.28.0 and vendored OpenSSL. Pin the builder toolchain rather than
following the checkout's moving stable channel. The new pin test failed on the
old recipe. All 15 recipe cases then passed. Disabling only the PATH and
working-directory assertions in an isolated copy failed exactly three
regression cases and left 12 passing.

The revised Dockerfile SHA-256 was
`d66f06a0189c392e6ff28050b736ff39cc48c4d649e12fc18c383776a8e7fa29`. The
rootless build reported Git 2.47.3 and Cargo 1.93.1, located executable rustc
and loaded Perl FindBin. Disabling networking alone left uv trying to refresh
stale metadata. Mounting `offline = true` at `/etc/uv/uv.toml` allowed the
private managed wheel cache to serve the build. Follow the
[operator procedure](../developers-guide.md#building-the-runtime-environment)
to repeat it. The explicit test passed once with no skips.

- Moving Git out of PATH before the builder probe failed with exit 127 and
  produced no image.
- Copying Git into the runtime produced image
  `07f2a1570f3bc65a39b6c60ca23da7638cf2640cf6f1ea18fba0db8965172bb9`. The
  installed probe exited 1 with `forbidden tool: git`.
- The same probe passed on image
  `44c047a51e3c636bc309f4d83056ad72dc7e7439a9eb830adadc4b712319fa85`, manifest
  digest
  `sha256:d2b653deb575d75b53b5a4c14f5a60973f85067891f66a0343431f233b9160ee`.
  UID 1000, imports, locked Git revision and native extension digest matched
  the earlier warm evidence. The default command served HTTP 200 on loopback
  with the stub broker. A manual ten-second stop required a forced kill. The
  operator test allows 25 seconds. Task containers and tags were removed by
  verified identity without pruning shared layers.

This exercise did not compile Rust inside Podman. Cold compilation requires an
admitted build environment. The warm check proves neither a refreshed Khufu
integration nor deployed report behaviour.

## Installation evidence for review 8125020498

At `2a11d890b2d257edf3108777a4333a5e214ae3ea`, direct rootless Podman and the
installed Khufu development wheel with SHA-256
`25794ed62852ad0ce34fe996417cc22f1c7db3caaafe2689020d8b3df8c2d0b5` produced the
same warm image ID,
`7e661d7320381251a065b05fd824f6b7a6638fad3e1d1b133247b648e519858b`. The native
logging import, absence of build tools, HTTP 200 with a stub broker and
teardown passed. The Dockerfile remains unchanged in this repair.

Use the intermediate image immediately after the successful tool probes and
before dependency installation. Its ID was
`861cc3ed295e01bc979e560a7fbfb3f7747d5e63d48882ff9c65c4af9bd3da39`. The project
and lock hashes matched the checkout. The layer had no virtual environment. The
following control runs inside a disposable container only.

```sh
podman run --pull=never --rm --network=none --entrypoint /bin/sh "$builder" -ec '
  git --version
  uv --version
  mv /usr/bin/git /usr/bin/git-disabled
  hash -r
  export UV_CONCURRENT_DOWNLOADS=1 UV_CONCURRENT_BUILDS=1 UV_NO_PROGRESS=1
  ! command -v git || exit 44
  uv sync --locked --no-editable --no-dev'
```

Git reported 2.47.3 before removal. The install itself exited 1 for the locked
FemtoLogging revision with `Git executable not found`. The control did not stop
at the earlier tool probe. In a separate fresh container from the same layer,
use the private prepared cache described above.

```sh
podman run --pull=never --rm --network=none --volume "$cache:/root/.cache/uv:Z" \
  --env UV_OFFLINE=true --entrypoint /bin/sh "$builder" -ec '
  git --version
  uv sync --locked --no-editable --no-dev
  /app/.venv/bin/python -I -c "import femtologging, ghillie"'
```

Git 2.47.3 was available at installation. The warm sync installed 27 packages
and the import check exited zero. The required pre-merge operator gate used the
same prepared wheel input with offline mode and no container network.

```sh
GHILLIE_IMAGE_UV_CACHE="$cache" uv run --offline --locked pytest -q -m e2e tests/e2e/runtime_image.py
```

The operator result was `1 passed in 19.10s`. Both disposable builder
containers and the private cache copy were removed. The operator test verified
image ownership before removing its tag. No cold native compilation, report
operation or consumer adoption is established by this receipt.

The recipe guards initially missed all five new mutations. Bypassing the
Git-bearing stage, removing the selected Rust version, unpinning uv and
dropping either the rustc or Perl probe each failed its regression case before
the guards changed. All 20 recipe cases then passed. Ruff and ty passed.
CodeScene scored the recipe test 10.00.

### Managed-host guide verification

At `c4740cb`, hosted lint and tests passed in run `52139253213` and CodeScene
passed. Review 8125540825 identified that the operator test removes its tag.
The developer guide now provides a separate offline build and both guides use a
fresh tag for the local check.

The documented rootless Linux amd64 build used a private copy of the prepared
cache without Maturin, no network and no pulls. The resulting image was
`2a1c47d2dfdcf80c0a4aa1b034b486b86f8a0b0d7ad587c4d5dd8c1f18b58f49`. Isolated
Python imported Ghillie and FemtoLogging and found no Git, Cargo, rustc, uv or
GCC on the runtime path. An immediate request reset during startup. Repeating
the launch with the documented retry returned healthy and ready JSON on the
allocated loopback port. Podman ignored the OCI health instruction, so both
checks used HTTP directly. Both containers, the verified temporary tag and the
disposable cache copy were removed. Cold qualification remains outstanding.

### Startup reset handling

Review 8126192061 identified a retry gap on `10e73130`. Injecting a connection
reset into each of the request and response phases failed both tests with probe
exit 1. The revised in-container probe returns zero with empty output for
either reset so the existing 20-second loop retries. Only HTTP 200 ends the
wait successfully. Each isolated interpreter test requires a diagnostic from
the injected failure to prove the selected phase ran.

The warm operator command above passed all three cases in 29.87 seconds with no
skips. It used a disposable copy of the prepared cache and removed its
container and tag. This proves the injected resets and the healthy image
separately. No reset was observed on the real in-container path. Ruff, ty and
CodeScene passed for the operator test. Cold qualification remains open.

## Reviewed amendment for PR 271

The review of head `fcd348bb52c7dd934aeca7973ce43e4a443657ae` found that the
Dockerfile recipe guards and packaged-image probe do not establish the
startup-retry contract. The previous `test_startup_reset` was not collected by
the default suite and exercised an inline probe with mocked HTTP calls rather
than the readiness loop. The implementation and evidence must be revised before
this plan can be complete.

### Scope and limits

Use the integrated Ghillie main revision
`c5ef8f02139440b57bda5f9dcd87271016dcc667` as the implementation base after
this plan checkpoint is integrated. Verify that exact base and recount the diff
before implementation. The lead authorizes at most 500 net code and test lines,
10 changed non-plan files, 130 net documentation lines, and the existing 150
net configuration lines. These are independent ceilings. Add no dependencies.
Keep the review repair inside this runtime-build task. Do not add a k3d path or
change the approved substrate.

### Required implementation and evidence

- Extract or share one standard-library HTTP readiness probe used by both the
  installed-image check and default-collected tests. Test the same probe at a
  real loopback socket boundary; do not substitute patched HTTP methods or a
  duplicate inline script for this contract.
- Exercise a transient connection reset at both request and response-read
  phases, followed by a successful HTTP 200 response. Exercise `TimeoutError`
  in both phases with the same recovery expectation. Assert that the readiness
  loop retries and then succeeds.
- Exercise persistent resets and persistent timeouts. Assert failure at the
  monotonic deadline, a positive bounded attempt count, and the expected
  failure diagnostic. The tests must fail if the outer retry is removed, if a
  timeout is not retried, or if persistent failures are reported as success.
- Add non-200 response controls. Assert that an unacceptable HTTP status does
  not pass as readiness and that an eventual HTTP 200 is required for success.
- Keep the recipe mutation tests substantive. Include the Dockerfile in the
  mutmut sandbox inputs so collection can read it. Each mutation must reach its
  own assertion and produce its explicit diagnostic. Use `HTTPMethod.GET` and
  derive the successful status comparison from `HTTPStatus.OK` in the shared
  probe. Assertion messages must identify the violated image or probe contract.
- Reconcile the developer and user guide examples with the unique preview tag
  and cleanup behaviour. Keep the existing k3d material explicitly separate; do
  not imply that Podman builds are importable by k3d or add another k3d build
  route.
- Requalify the warm rootless Podman operator check against the revised exact
  source and candidate. Record the consumer revision, Khufu candidate or
  overlay identity, image and manifest digests, commands, assertions, failed
  attempts, and teardown. Keep the warm result distinct from cold-build
  qualification and do not claim a cold build unless it actually runs.

### Acceptance and recovery

The reset and timeout tests must run in the default repository test suite and
must exercise the same standard-library probe used by the installed-image
check. Negative controls must fail for each omitted retry, deadline, status,
mutation input, and diagnostic assertion they cover. The warm operator test
must finish with its owned image and containers removed by verified identity.
If the exact main base, a required receipt, or the real loopback boundary is
unavailable, record that evidence as blocked and do not claim acceptance.

After the plan checkpoint is integrated, recount all changed files and net
lines against `c5ef8f02139440b57bda5f9dcd87271016dcc667`. Run the repository's
complete gates sequentially, including formatting, format check, typecheck,
lint, tests, workflow contracts, audit, Markdown, Mermaid, and the applicable
Helm checks. Record each command and result. This amendment itself is a plan
checkpoint only; implementation and gate results remain pending.

### Review repair and focused evidence

The merge of `c5ef8f02139440b57bda5f9dcd87271016dcc667` into `a8008bc5`
preserves the independent simulator changes. Before the review repair, the
delta against that main revision included 288 Python lines across two files.
After the repair, the same comparison covers nine non-plan files. It adds 453
net Python lines, 77 net guide and design lines and one configuration line in
`pyproject.toml`. The Dockerfile removes eight net lines.

The operator check passes the complete `tests/runtime_readiness.py` source to
the isolated container interpreter. The default tests exercise that module with
unmodified HTTP methods. Linux loopback sockets reset before the request or
after receipt of its headers. Filling the listener queue stalls connection
during the request. Withholding a reply stalls the response read. Each fault
must raise its own socket exception, then permit a new request to succeed. HTTP
503 exercises status handling separately. Persistent cases require a bounded
positive retry count, elapsed deadline and precise failure message.

The new module initially failed collection. With only reset handling in place,
all four timeout cases failed. Adding timeout handling restored them. The
following command passed 30 cases with no skips, failures or errors in the
JUnit report. The explicit operator command collected one case without
executing an image build.

```sh
.venv/bin/python -m pytest -q tests/test_runtime_image.py tests/test_runtime_readiness.py --tb=line
.venv/bin/python -m pytest --collect-only -q tests/e2e/runtime_image.py
```

The leased `271runtime.KnzB85Lw/controls.py` ran individual mutations against a
private export. Removing the loop failed five transient cases. Removing timeout
or reset handling failed four cases each. Treating deadline expiry as success
failed five cases. Accepting HTTP 503 failed both status cases. Shortening the
deadline and changing the failure diagnostic each failed the selected
persistent reset case. The first log matcher expected a generic regular
expression error. Pytest displayed the changed message directly. Matching that
evidence and repeating the controls confirmed the failure.

Copying the configured mutmut assets without the Dockerfile caused a collection
error at the missing file. Including it passed all 20 recipe cases. Removing a
mutation input and substituting an incorrect expected diagnostic each failed
one case with the other 19 passing. This verifies sandbox inputs without
claiming a full mutation campaign. Scoped Ruff, ty, Pyright with the project
interpreter and CodeScene checks passed. The four Python modules each scored
10. Repository gates remain pending.

### Offline image recheck

On exported tree `f6efa71b3d07ecca2648c4a4ffab0b64127a2da2`, the private warm
cache contained the locked CPython 3.14 wheel with SHA-256
`6d4cac119a07111d7c2918a9a3a8d7747338bd5b91e1d1798cac4b400eacb3aa`. With the
cache variable set, the operator ran
`uv run --offline --locked --no-sync pytest -q -m e2e tests/e2e/runtime_image.py`.
One test passed with no skips. Rootless Podman used no build network or pulls.
Image `512815b5864489044960ee0e498736f4a3b1de639aa66ab8aa6a80baf43297a3` passed
the virtual environment, import, entry point and absent build tool checks. With
the broker stub, loopback health returned HTTP 200. Both containers, the test
tag and the image were removed. The builder remained. Cold compilation,
database access and report generation remain unqualified.

### Review gate recovery

Tree `b0d8577d` passed type checking after the locked dependency build.
Formatting corrected two documents. Interrogate found an undocumented test
server constructor. Document it and repeat lint. The estate import service key
property stopped during input generation after a 1.07 second draw. The run had
1,788 passes, nine skips and that single failure. Repeat the property and then
the suite with the same health checks and one worker.

### Integrated runtime verification

The candidate at `62adde1e588ef9b5da38778b4a39614de2c0b9f2` passed 1,789
ordinary cases with nine skips, 12 snapshots and two warnings. The estate key
property passed without a change to health checks. Formatting, type checking,
lint, Markdown, diagrams and Helm checks passed.

Installed
[Khufu candidate](https://github.com/leynos/khufu/commit/93e80e50bdf6c058693886cfdcbdbf00115ea37f)
wheel `b50e7b9f13a7472c7224a2f1e47c0359efba01eacf4cf6e250ea0dba1ea35942`
matched all 86 package members on CPython 3.14.7. Its supervised warm build of
the same Ghillie candidate produced image ID
`3e80a31cd6e586f783ee34f09b3eda21c519cd2cc2d7bbe01def9e6f16339a65` and manifest
digest
`sha256:cc08c5a3a5fe67eeb7571bcc3c284594b53062f2e937ea72c953d95de7acb457`. The
process ran as UID 1000. The native dependency matched the expected hash and no
build tools were present. Stub health returned HTTP 200. The container, tag and
image were removed. Receipt SHA-256
`e484da63c225bbe65c021b24e8ec8fba6b48475f3123d195bef4e69807e5537b`. The image
still lacks `asyncpg`. Database and report acceptance remain open.

### Review follow-up on late startup responses

[Review of the repaired probe](https://github.com/leynos/ghillie/pull/271#issuecomment-8194703741)
confirmed the reset and timeout checks. A socket inactivity timeout does not
limit total header delivery time. A late HTTP 200 must not satisfy the startup
check. Require an observed success strictly before the monotonic deadline,
including when a response begins in time but finishes late. Keep the existing
per-attempt inactivity limit and sleep bound. Bound the whole response read
without leaving background activity or disturbing a process-wide alarm.
Preserve ordinary test and in-image behaviour.

- [x] Demonstrate late success on the old probe. Use a real loopback response
  with header fragments delivered within each inactivity timeout but over the
  overall deadline. Require bounded elapsed time and the specific timeout
  diagnostic. Exercise a refused connection followed by success and persistent
  refusal. Verify cleanup independently of assertion success.
- [x] Check the timestamp when the complete response headers arrive.
  Prove the tests fail if late success is accepted or refusal retry removed.
  Keep the shared in-image and ordinary test path. Revert the change if it
  masks an error, leaks a socket or weakens an earlier assertion.
- [x] Repeat the ordinary gates and the warm operator procedure above.
  Record results before reassessment. Keep cold qualification separate.

```sh
uv run --locked pytest -q tests/test_runtime_readiness.py tests/test_runtime_image.py
for gate in fmt check-fmt typecheck lint test markdownlint nixie helm-lint
do
    PYTEST_XDIST_AUTO_NUM_WORKERS=1 make "$gate" || exit 1
done
```

Review identified a race between expiry and receipt of complete headers. Use a
scoped timer for the remaining window after sending the request. Interrupt only
the captured socket and mark expiry before shutdown. Cancel and join the timer
on every exit. Check the clock independently after receiving headers. Preserve
unrelated protocol errors. Verify a blocked reader wakes and no timer or server
thread remains after the test.

### Late response verification

The original probe accepted a trickled HTTP 200 after the deadline. The new
test failed while 12 other cases passed. A first repair swallowed an expiry
during the last persistent read. Reporting that expiry as a timeout preserves
the socket diagnostic. On Python tree
`ccec025b48bf5ecff16d77596a8faebe29b3367a`, the focused command above passed 33
cases using the worktree interpreter. Scoped Ruff and ty passed.

Three independent mutations in a private export exited 1. Removing the clock
comparison accepted the partial HTTP 200 after socket shutdown. Delaying the
timer by four seconds broke the elapsed-time bound. Removing connection refusal
handling broke both refusal cases. Restoring the source passed all 13 readiness
cases.

The warm offline operator replay on that tree passed one case in 13.36 seconds
without skips. Both containers, the tag and image
`387a8652e866b0465e552f93608319a73e3a46aade078eedb74825342e73de8a` were absent
after teardown. The pre-existing builder remained intact. The operator receipt
has SHA-256 `206b42ee484fcdd2a7748f363d37549bfefad23ae7eded9b5745970f11e244a1`.

All eight sequential gates above exited zero on tree
`6dae43aed5622a3f3fcd771204fd900e24510960`. Only this plan changed since the
operator replay. The suite passed 1,792 tests and 12 snapshots with nine skips
and two warnings. Cold compilation, database access and report generation
remain separate qualification steps.

### Response status refactor

CodeScene flagged the complexity of `_ready` on `99bca69c`. Extract only
response classification and its exception mapping into `_read_status`. Timer
creation, shutdown, cancellation and joining remain in `_ready`.

On tree `803884350aeeaed288a18b4df05cce78529a6eda`, scoped CodeScene reported
the complexity issue fixed and a score of 10.00, up from 9.68. Ruff,
formatting, ty and all 33 focused cases passed. The three mutations above each
exited 1 again. Restoring the probe passed 13 readiness cases.

All eight gates passed again on tree `40caa108fcdc81061f1fc2bbbaf1dce0a3eafca0`
with 1,792 tests, nine skips, 12 snapshots and two warnings. The warm offline
operator test passed one case in 16.33 seconds without skips. Both containers,
the tag and image
`4e94d1fc6df4e4246e056200ab0a8f2b9b895e7ea9e9caa828034c439dc81e9b` were absent
after teardown. The builder remained intact. The receipt SHA-256 was
`a9d7b4e9e7fe7ee432d918f096f84478cff16a02ba0ef34c9c060f1576d43215`.
