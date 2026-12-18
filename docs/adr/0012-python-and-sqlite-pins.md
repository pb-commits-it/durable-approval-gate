# 0012 · Python and SQLite pins

Status: accepted for the build. It fills in detail the architecture leaves open and changes none of its decisions.

## Context

The architecture fixes Python 3.12 as a uv-managed standalone build, with its `libsqlite3` version and compile options checked at startup (platform ADR 008). It doesn't name the exact build.

## Decision

- **Interpreter:** CPython 3.12.16, python-build-standalone release `20261215`, `install_only_stripped` artifacts. `toolchain/python-downloads.json` lists the exact URLs and SHA-256 checksums for macOS arm64 and Linux x86_64 (all four micro-architecture variants), and `UV_PYTHON_DOWNLOADS_JSON_URL` points uv at it in CI, so uv can only install those artifacts. `pyproject.toml` sets `python-preference = "only-managed"` and pins uv 0.9.26.
- **SQLite:** whatever that build bundles. `approval_gate.runtime` refuses SQLite older than 3.37.0 (`STRICT` tables) and a build without thread safety, and prints the version and compile options. CI prints the same report on its runner, plus a WAL and `STRICT` check on the runner's own temporary filesystem.
- **Dependencies:** exact `==` pins in `pyproject.toml`, resolved into `uv.lock`; every install runs `uv sync --locked`.

## Consequences

The local macOS build reports SQLite 3.55.0. The CI runner's report is the record for Linux; until a CI run exists, its SQLite version there is **to be measured**.

## Amendment: 3.12.12 to 3.12.16 (2026-12-18)

The first pin was CPython 3.12.12 from release `20260114`. On Linux that build has no `os.pidfd_open`, `signal.pidfd_send_signal` or `os.P_PIDFD`: none of the three names appears in its `libpython3.12.so.1.0`, and the same holds for every release that ships 3.12.12 (`20260113` to `20260211`). The first Linux CI run showed it: `tests/unit/test_runtime.py::test_linux_reports_pidfd` failed with `pidfd_available` False on Ubuntu 22.04 (run 50334365208). The supervisor uses pidfd only, with no fallback, so that build could never kill or restart a worker on Linux.

Release `20261215`'s CPython 3.12.16 has all three names in its Linux `libpython`, and needs nothing newer than `GLIBC_2.17`. It is still Python 3.12 as a uv-managed standalone build, which is all the architecture fixes, so only this record's patch choice changes. Its macOS arm64 build bundles SQLite 3.55.0 and meets the runtime requirements. `test_linux_reports_pidfd` stays as the check that the pinned Linux build really has pidfd.
