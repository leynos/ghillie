# Shared database test qualification

[Ghillie issue 273](https://github.com/leynos/ghillie/issues/273) tracks the
test infrastructure shared with Episodic. Production database selection,
migrations and persistence are outside this change.

## Candidate and dependency order

The common candidate is
[Phlump commit `f23d35e`](https://github.com/leynos/phlump/commit/f23d35eb2a38f6a29eb482f2f1bd4e8a6316da38).
Check the resolved commit in both `uv.lock` files before comparing results.
Repeat qualification when changing the pin, including after review fixes.
Phlump retains the `py-pglite` distribution name and `py_pglite` imports.

| Change                                                            | Dependency                                                                        | Evidence                                                        |
| ----------------------------------------------------------------- | --------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| [Listener and reconnect](https://github.com/leynos/phlump/pull/1) | Upstream fork                                                                     | Per-client results and bounded startup probes                   |
| [Wire conformance](https://github.com/leynos/phlump/pull/6)       | Listener                                                                          | Unix and TCP framing, ownership and disconnects                 |
| [Provisioning](https://github.com/leynos/phlump/pull/7)           | Pinned runtime                                                                    | Verified modules, offline misses and concurrent installation    |
| [Worker lifetime](https://github.com/leynos/phlump/pull/8)        | Conformance and provisioning                                                      | Schema resets, peer survival and planned replacement            |
| [Ghillie](https://github.com/leynos/ghillie/pull/275)             | Worker lifetime and [worker fixtures](https://github.com/leynos/ghillie/pull/265) | Strict xdist, schema reconstruction and external PostgreSQL     |
| [Episodic](https://github.com/leynos/episodic/pull/508)           | Worker lifetime                                                                   | Wire parity, Alembic migrations, subprocess and live PostgreSQL |

The two consumer changes can land independently after the common prerequisites.
Keep this tracker open until the reviewed baseline and both consumer
qualifications have landed. The
[Bun experiment](https://github.com/leynos/phlump/pull/10) is optional and does
not change that order.

## Client contract

Use Node.js and npm with the locked runtime. The engine is PGlite 0.5.17. The
socket bridge is 0.2.20 and pgvector is 0.0.18. Load the actual generated
server from the candidate. A process backed by a previously staged script
cannot demonstrate parity.

- Ghillie uses SQLAlchemy and asyncpg. Keep engines local to each event loop
  and use `NullPool` with statement caches disabled. Rebuild the public schema
  before yielding the session factory. See the
  [worker guide](developers-guide.md#worker-lifetime-and-offline-reuse).
- Episodic uses psycopg with automatic preparation disabled. Keep migration
  policy and ephemeral subprocess databases in the consumer. Retain the
  [original regression evidence](https://github.com/leynos/episodic/pull/503)
  when retiring the staged server.
- Share only verified Node modules. Give each worker a private socket and
  database. Close clients and dispose engines before ending the lease. Recycle
  after 400 setups, between leases. Propagate a failed test once. Do not retry
  its body or switch databases after checkout.

## Evidence for the common candidate

The
[Ghillie measurements](developers-guide.md#worker-qualification-measurements)
cover four workers with an empty cache, four offline and eight offline. Each
strict run passed 1,763 tests with 19 skips. All 22 processes exited. In 401
setups the worker recycled once and peak resident memory reached 1,129,574,400
bytes. The separate PostgreSQL run passed 37 tests with one skip.

[Episodic](https://github.com/leynos/episodic/pull/508) removed its staged
server after parity testing. Its strict run passed 3,249 tests with 16 skips,
94 snapshots and one existing unawaited-coroutine warning. A two-worker subset
passed 20 tests. Keep the full suite at one worker until it has equivalent
parallel evidence. The PostgreSQL tier passed 23 tests.

The baseline hit two workflow-test failures because act 0.2.84 rejected the
artefact action's `mime_type` input. The qualification runs used
[a scoped build of act](https://github.com/nektos/act/pull/6115) at
`2834267ec10b259fceca9b1e0e51213b928affea` on the test process path.

Keep npm for provisioning and Node.js for serving. In the optional
[comparison](https://github.com/leynos/phlump/pull/10), both Node.js pairs
passed 57 checks with four expected failures. The Bun server admitted only 31
of 32 immediate clients on both Unix and TCP and used more memory. Faster
installation alone did not reduce end-to-end time.

## Interpretation

The socket limit of 32 permits connection handover. Extended queries share one
backend. A competing Bind must wait until the owner reaches Sync or
disconnects. Keep the regression that deliberately interleaves distinct bound
values. A batch of identical queries cannot detect swapped results.

Temporary tables and named prepared statements can outlive a client. Neither a
new socket nor a public schema reset guarantees session isolation. Keep
disposable PostgreSQL for independent sessions, row locks, concurrent writers
and multiversion concurrency control. Require the explicit PGlite backend when
collecting bridge evidence. A successful SQLite run answers a different
question.
