# Code review practice for agents

When reviewing a diff (e.g. the `code-review` skill, or a Copilot/PR review):

- **Verify before blocking.** Before reporting a *hard* violation, reproduce it with the
  repo's own toolchain (`uv run python ...`, `uv run pytest ...`, pre-commit). A claim that
  fails to reproduce under the repo's pinned Python (3.14, PEP 758) is a judgement call,
  not a blocker — label it as such. Example: PEP 758 bracketless `except A, B:` has been
  flagged as a SyntaxError by reviewers; it is valid on 3.14 and the pre-commit hook emits it.
- **Check the invariant's enforcing test.** When a doc (AGENTS.md / SPEC.md) states a
  behavioral invariant, find the test that pins it before claiming the invariant is
  broken. `retries=0` "no auto-retry" was documented but unenforced; `tests/test_client.py`
  now pins the real behavior.
