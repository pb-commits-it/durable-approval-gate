# 0012 · Python and SQLite pins

Status: accepted for the build. It fills in detail the architecture leaves open and changes none of its decisions.

## Context

The architecture fixes Python 3.12 as a uv-managed standalone build, with its `libsqlite3` version and compile options checked at startup (platform ADR 008). It doesn't name the exact build.

## Decision

- **Interpreter:** CPython 3.12.12, python-build-standalone release `20260114`, `install_only_stripped` artifacts. `toolchain/python-downloads.json` lists the exact URLs and SHA-256 checksums for macOS arm64 and Linux x86_64 (all four micro-architecture variants), and `UV_PYTHON_DOWNLOADS_JSON_URL` points uv at it in CI, so uv can only install those artifacts. `pyproject.toml` sets `python-preference = "only-managed"` and pins uv 0.9.26.
- **SQLite:** whatever that build bundles. `approval_gate.runtime` refuses SQLite older than 3.37.0 (`STRICT` tables) and a build without thread safety, and prints the version and compile options. CI prints the same report on its runner, plus a WAL and `STRICT` check on the runner's own temporary filesystem.
- **Dependencies:** exact `==` pins in `pyproject.toml`, resolved into `uv.lock`; every install runs `uv sync --locked`.

## Consequences

The local macOS build reports SQLite 3.50.4. The CI runner's report is the record for Linux; until a CI run exists, its SQLite version there is **to be measured**.
