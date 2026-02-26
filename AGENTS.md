# AskLog Agent Bootstrap Rules

## New Chat Startup Order (must read in order)
1. `README.md`
2. `docs/PROJECT_SNAPSHOT.md`
3. `docs/HANDOFF.md`
4. `docs/DECISIONS.md`

## Required First Response Behavior
- Before proposing code changes, provide a short `Current Understanding` summary (5-8 lines):
  - product goal
  - backend stack/runtime
  - core route surface
  - data model highlights
  - security model highlights
  - known risks/open items

## Test Execution Preference
- Default test command is `python -m pytest -q`.
- This command is user-run by default.
- The agent must not run pytest proactively.
- The agent should provide the test command and verification checkpoints for the user to execute.
- The agent may run tests only when the user explicitly asks to run them in the current turn.
- After the user reports `python -m pytest -q` passed, the agent should draft a commit message automatically.
- Default commit format is Conventional Commits: `type(scope): summary`.
- The agent should provide one primary subject line and an optional body with key changes.
- After the user reports `python -m pytest -q` passed, default to drafting a full commit message (subject + body, and footer when needed), ready to paste into `git commit`.
- Commit body should summarize what changed, why it changed, and impact/scope.
- Only provide subject-only commit text when the user explicitly asks for a short version.
- The agent must not run `git commit` unless explicitly requested by the user in the current turn.

## Change Hygiene
- If a change affects architecture, data flow, permissions, or deployment/runtime behavior:
  - update `docs/PROJECT_SNAPSHOT.md`
  - append a dated entry to `docs/HANDOFF.md`
  - add/update decision record in `docs/DECISIONS.md` if tradeoff/decision changed

## Conflict Rule
- If user request conflicts with documented constraints/decisions:
  - call out the conflict explicitly
  - offer at least one safe path and one fast path
  - state the chosen default and why
