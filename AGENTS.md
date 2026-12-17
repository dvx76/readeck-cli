# AGENTS.md

Notes for agents working on this repository.

## Project

`readeck-cli` is a CLI client for a self-hosted Readeck instance. It talks to the Readeck REST
API. Output is JSON when stdout is not a TTY (agents, pipes) and the colored `pretty` view on a
terminal; `-o/--output json|pretty` forces either.

Most commands only read. A command that writes to the user's library (today `dedup` and `delete`) must
first show exactly what it will change and ask `[y/N]` before writing anything, using
`commands.confirm`. `-f/--force` skips the question; without a terminal on stdin it writes
nothing unless `--force` is given (exit 2). A read-only token makes write commands fail with 403.

## Development

```sh
uv sync               # install dev dependencies
uv run pytest         # end-to-end tests against a stub Readeck API (tests/conftest.py)
uv run ruff check     # lint (fix with --fix)
uv run ruff format    # format
```

## Conventions

- Python 3.14+, **stdlib only at runtime** (no dependencies in `[project].dependencies`).
- Layout: `cli.py` (argument parsing/dispatch), `commands.py` (behavior), `api.py` (HTTP),
  `config.py` (credential resolution), `utils.py` (JSON shaping and helpers), `pretty.py`
  (terminal rendering for `-o pretty`), `reader.py` (the rendered `read` view), `images.py`
  (kitty graphics and the stdlib image decoders), `pager.py` (the built-in pager for `read` and
  `browse`'s ^R) and `tui.py` (the interactive `browse` picker); the last two use raw termios,
  POSIX only. Add new commands in
  `commands.py`, register them in `COMMANDS`, define their arguments in `cli.py`, and print
  results with `emit(args, payload, pretty.<renderer>)` so both output formats stay available.
- Exit codes: `1` API error, `2` usage error, `3` configuration error. Keep this contract
  stable; the skill and tests rely on it.
- Never print or log tokens unmasked (use `utils.mask_token`); the config file is written with
  mode `0600`.
- Tests run the CLI as a subprocess against the stub server with a non-TTY stdin; anything that
  prompts must fail cleanly without a terminal.
- When CLI behavior changes (flags, config, outputs, exit codes), update
  `skills/readeck/SKILL.md` in the same change so the distributed skill stays accurate.
