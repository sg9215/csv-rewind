# Contributing

Thanks for considering a contribution.

## Ground rules

1. **Zero dependencies, stdlib only.** Python >= 3.10. Any change
   that adds an import outside the standard library will be
   rejected - the engine must stay offline and dependency-free.
2. **Determinism is a contract.** Outputs and ledgers are
   byte-for-byte reproducible; no timestamps, no randomness, no
   environment-dependent values. `bash examples/make-examples.sh`
   must reproduce the committed examples exactly (CI enforces it).
3. **Nothing disappears silently.** Every removal is recorded in
   the ledger or the quarantine sidecar; the accounting invariant
   must hold or the engine fails closed.
4. **Consent is the user's signature.** New operations that delete
   rows/columns or reinterpret values are RISKY by definition and
   must stay behind `--consent`.

## Workflow

- Run the full gate before pushing:

  ```
  python3 -m py_compile rewind.py
  python3 -m unittest discover -s tests -v
  python3 rewind.py selfcheck
  bash examples/make-examples.sh && git diff --exit-code -- examples/
  ```

- Every bug fix comes with a regression test pinning it
  (`tests/test_regressions.py`).
- New operations need: a registry entry (tier + codes), an
  implementation, plan-builder integration, op-catalog docs, tests
  for normal + adversarial input, and a determinism check.
- New defect codes extend `DEFECT_CATALOGUE` contiguously (the
  selfcheck asserts C00..C20 contiguity - extend the assertion with
  the code).

## Reporting problems

Bugs: open an issue with the engine version, the command, and a
minimal source file that reproduces it. Security: see
[SECURITY.md](SECURITY.md) - do not post exploit payloads publicly.
