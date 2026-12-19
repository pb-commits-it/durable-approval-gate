# Proof receipts

`receipts/` holds the `approval-gate.killtest.v1` receipts from the kill-test job of push runs on `main`, committed as they were produced, failed runs included. They are the 21 receipts of one push run on `main`, [CI run 50402207362](https://github.com/pb-commits-it/durable-approval-gate/actions/runs/50402207362) at commit `1dfad84456fbd6da12b044af4da09ecc9ad9cc6d`, on a GitHub-hosted Ubuntu 22.04 runner with ext4, copied byte for byte from its `approval-gate-killtest-receipts` artifact. From them, `tools.proof` counts 21 receipts, 0 not counted and 0 invalid: 21 of 21 cases passed. The job runs in GitHub Actions on every pull request and every push to `main`, and keeps each run's receipts as the `approval-gate-killtest-receipts` artifact. Only push runs on `main` are the canonical source: there a receipt's `commit` is the `main` commit the matrix ran on, while on a pull request it is GitHub's temporary merge preview, so those receipts also record the pull request's head as `head_commit` (ADR 0016).

The page's numbers come only from these files:

```sh
uv run --locked python -m tools.proof proof/receipts web/dist/proof/approval-gate.proof.v1.json
```

The tool keeps failed runs, counts only receipts from a push run on `main`, lists the rest with the reason, and exits nonzero on any receipt that doesn't hold together. With no counted receipts the page reads "to be measured". `scripts/walkthrough.sh` runs the same command when it builds the console, so the local Proof screen shows these numbers.
