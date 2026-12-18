# Proof receipts

`receipts/` holds the `approval-gate.killtest.v1` receipts from the kill-test job of push runs on `main`, committed as they were produced, failed runs included. **None are committed yet,** so every kill-test number on the proof page reads "to be measured". The job runs in GitHub Actions on every pull request and every push to `main`, and keeps each run's receipts as the `approval-gate-killtest-receipts` artifact. Only push runs on `main` are the canonical source: there a receipt's `commit` is the `main` commit the matrix ran on, while on a pull request it is GitHub's temporary merge preview, so those receipts also record the pull request's head as `head_commit` (ADR 0016).

The page's numbers come only from these files:

```sh
uv run --locked python -m tools.proof proof/receipts web/dist/proof/approval-gate.proof.v1.json
```

The tool keeps failed runs, counts only receipts from a push run on `main`, lists the rest with the reason, and exits nonzero on any receipt that doesn't hold together.
