# The console

**Demo · fictional client · synthetic data · example proposals.**

The durable approval gate's web console: an overview with an illustration of the steps, the console itself, and the planned crash tests. TypeScript, Preact and Vite (D11), built to a static bundle under `/support/durable-approval-gate/`. How it uses API v1, and why nothing on screen runs ahead of the service, is in [ADR 0018](../docs/adr/0018-console-on-the-real-api.md).

## Build and check

Node 24.8.0 (`.node-version`).

```sh
npm ci --ignore-scripts   # from the committed lockfile; no package runs install scripts
npm run lint        # ESLint
npm run typecheck   # tsc --noEmit
npm test            # vitest: the event fold, the store, the stream parser, the proof of work, the proof file,
                    # the vendored files' hashes, and the evidence tools' verdicts
npm run build       # web/dist
```

`seed/v1/initial.json` is committed in `public/` and checked against the seed export by the Python tests.

## Run it

```sh
scripts/walkthrough.sh   # from the repository root; see docs/walkthrough.md
```

On a system without Linux pidfd (macOS), the service runs and the console works, but the worker controls say they need Linux and nothing posts. For developing the console there, `tools/dev_backend.py` serves the same API with an in-process stand-in for the worker supervisor; it starts no processes, and every page it serves says "Development stand-in: no real processes". It is never shipped.

## Evidence tools

Each starts the server it checks (`--backend=real` for `python -m approval_gate.serve`, `--backend=dev` for the stand-in) on loopback with a fresh state directory, stops it afterwards, and exits 1 on any failure. They need Chrome (`CHROME_PATH` if it isn't in the usual place) and a build in `dist/`.

| Tool | Checks |
|---|---|
| `tools/axe.mjs [--reduced]` | axe-core, WCAG 2.2 A and AA plus best practice, on every screen and console state at 1440×900 and 390×844: zero violations |
| `tools/overflow.mjs` | no sideways scroll, text past the edge, cut text or overlapping text, from 320 to 1920 px |
| `tools/consistency.mjs` | the console's story, worker card, drawing labels, tags, ledger, balances, receipts and event log agree with each other and with `GET api/v1/ledger`, read every 250 ms down each path; the three labels on every screen, and no claim words |
| `tools/inputs.mjs` | unusual input in the ticket box and the console's link parameters; the words never leave the page |
| `tools/reduced.mjs` | with reduced motion: no WebGL, nothing moving; without it, WebGL only after an interaction |
| `tools/lighthouse.mjs` | Lighthouse mobile on the hero and the console; run it alone |

Lighthouse also runs in hosted CI, as the `lighthouse` job in `.github/workflows/ci.yml`: on `ubuntu-22.04`, after `npm run build`, `tools/lighthouse.mjs --backend=real --runs=5` with `CHROME_PATH=/usr/bin/google-chrome`, keeping every JSON and HTML report and the summary as the `console-lighthouse` artifact even when it fails. The job is advisory: it is not one of the branch rules' required checks, so a miss shows on the pull request without blocking the merge. Scores quoted anywhere come only from that artifact, never typed in by hand; until a run exists, the targets stay "to be measured".

## Licences

The code is MIT. The vendored fonts in `src/vendor/field-kit-design/fonts/` keep their own licence, the SIL Open Font License 1.1; their licence texts are kept beside them in `fonts/licenses/`, and `fonts/SOURCES.json` records where each face came from.
