# Hooks

No automatic hooks are enabled in the baseline. Add lifecycle hooks only when the repository has stable commands and the team has reviewed their behavior.

Suggested future hooks:
- PostToolUse formatter for changed Python/TypeScript files.
- Pre-commit targeted lint/type checks.
- Stop hook that reminds the agent to update progress/docs when implementation files changed.

Keep hooks fast, deterministic, non-destructive, and safe to run repeatedly. Configure project hooks in `.claude/settings.json`; scripts may live here.
