# Proof receipts

`receipts/` holds the `approval-gate.killtest.v1` receipts from the Linux CI kill-test job, committed as they were produced, failed runs included. **There are none yet:** the matrix runs only in GitHub Actions, and the repository isn't published, so every kill-test number on the proof page reads "to be measured".

The page's numbers come only from these files:

```sh
uv run --locked python -m tools.proof proof/receipts web/dist/proof/approval-gate.proof.v1.json
```

The tool keeps failed runs, counts only receipts from a CI run, and exits nonzero on any receipt that doesn't hold together.
