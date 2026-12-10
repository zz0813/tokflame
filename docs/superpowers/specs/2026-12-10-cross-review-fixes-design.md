# Cross-review fixes (da98aae..1cab849)

These fixes come from the agy Carbon and Claude cross-review. The numbers follow the merged review list. Items 1, 3, 4, 5, 7 and 8 each get a regression test that fails before the fix.

## Batch A: `src/tokflame/probe.py`

- **1. Hang on Windows when a launcher leaves a child running.**
  - Windows: kill the whole process tree with `taskkill /T /F /PID <pid>`. If that fails, fall back to `proc.kill()`.
  - POSIX: also send `SIGKILL` to the process group after the launcher exits.
  - In `finally`, join each reader thread first, and close its stream only if the thread has finished. A thread still blocked in `read` holds the buffer lock, so `close()` would hang. The thread is a daemon, so leaving the handle open is safe.
  - Regression test: a launcher that starts a child holding stdout open for 30s. The probe must return within `timeout + 5s`.
- **8. Paging.**
  - If a `nextCursor` repeats, return `ok=False` with the error `tools/list returned a repeated nextCursor`.
  - If page `_MAX_PAGES` still has a `nextCursor`, return `ok=False` with the error `tools/list exceeded 50 pages`.
- **10, terminal part.** Text that comes from the server (the stderr tail, error-response messages, tool names in `render_probe_text`) has every Unicode `Cc`/`Cf` character replaced with `?`. JSON output keeps the raw tool names.
- **11. Unbounded lines.** Read stdout with `readline(16 MiB)`; a line longer than that is dropped up to its newline. Read stderr with `readline(4096)`.
- **6, probe part.** New keyword `inherit_env: bool = True`. When it is `False`, the child gets only a small allowlist of variables plus `env`:
  - `PATH`, `HOME`, `USERPROFILE`, `SYSTEMROOT`, `SYSTEMDRIVE`, `WINDIR`, `COMSPEC`, `PATHEXT`
  - `TEMP`, `TMP`, `TMPDIR`
  - `APPDATA`, `LOCALAPPDATA`, `PROGRAMDATA`, `PROGRAMFILES`
  - `LANG`, `LC_ALL`

## Batch B: sessions and pricing

- **3 and 4. Per-request pricing.**
  - `SessionUsage` keeps `buckets: dict[tuple[str, bool], UsageBucket]`, keyed by `(model id, prompt > 100_000)`.
  - Claude: each request's model comes from `message.model`.
  - Codex: each request is the delta between two consecutive distinct `total_token_usage` snapshots, assigned to the current `turn_context` model.
  - `ModelProfile` gains optional long-prompt rates. Only `claude-haiku-5-5` has them: $0.50 input, $0.05 cache read, $2.50 output for prompts over 100K tokens (official pricing page, 2026-12-10).
  - `price_session()` prices each bucket on its own profile. An explicit `--model` prices every bucket on that profile.
  - Output:
    - text: `Pricing profile` lists every profile used;
    - JSON keeps `cost_usd`, `pricing_profile` (the profile with the most requests) and `pricing_warning`, and adds `cost_by_model`.
- **5. Walking up parent directories.** Check `cwd` first, then its parents, but:
  - stop after a directory that contains `.git`;
  - never check the home directory or anything above it, unless `cwd` is the home directory.
  - When the match is not `cwd`, print `note: using sessions started in <dir>` to stderr.
  - Text output shows a `Cwd:` line.
  - Codex rollouts are indexed once per command, and `_read_codex_cwd` reads at most 20 lines.
- **7. Model id normalisation.**
  - Strip the Bedrock `-v\d+(:\d+)?` suffix.
  - Accept dates written as `-YYYY-MM-DD`.
  - Aliases: `claude-sonnet-4`, `claude-sonnet-4-5` and `claude-3-7-sonnet` → `claude-4-sonnet`; `claude-opus-4-5` → `claude-opus-5`.

## Batch C: `scripts/leaderboard/run.py`

- **2.**
  - `measure` exits 3 when no server probed ok.
  - New subcommand `publish --in <json> --out-json --out-md`. It validates the artifact, refuses when ok is 0, and compares only the data: everything except `generated_at` and `runner`. It writes `changed=true|false` to `$GITHUB_OUTPUT` when that is set.
- **6.**
  - `publish` validates the artifact JSON against a strict schema (types, lengths, known keys only), rebuilds the JSON from the validated fields, and renders the Markdown itself.
  - `measure` uploads only the JSON, runs every third-party server with `inherit_env=False`, and uses a fresh temporary `cwd`. The `local` tokflame entry keeps the caller's environment and cwd, because it may need `PYTHONPATH` or a virtualenv to import.
- **9.** `--allow-local` is replaced by `--only-local`, which runs only `ecosystem: "local"` entries. Without GitHub Actions, `measure` refuses unless `--only-local` is given, so third-party packages never run locally.
- **10, Markdown part.** The error cell is rendered as a code span: `Cc`/`Cf` characters stripped, backticks replaced, `|` escaped, at most 160 characters. Code spans stop autolinks, mentions, math and HTML.
- **12. Pin checks at fixed positions.**
  - npm: `cmd[:3] == ["npx", "-y", "<pkg>@<ver>"]`.
  - pypi: `cmd[:3] == ["uvx", "--from", "<pkg>==<ver>"]`.
  - local: `package == "tokflame"` and `cmd[1:3] == ["-m", "tokflame"]`.

## Batch D (Claude): workflow, CLI and docs

- **2 and 6, workflow.**
  - `measure` uploads only `leaderboard.json`.
  - `publish` installs tokflame from the checkout, downloads the artifact to `$RUNNER_TEMP`, runs `run.py publish`, and continues only when `changed == 'true'`.
  - It pushes a fixed branch `leaderboard/update` with `--force` and opens a PR only if no open PR exists for that branch.
  - The docs say that "Allow GitHub Actions to create and approve pull requests" must be turned on.
- **13.** `tokflame badge --probe-mcp` is passed through to `scan_workspace`.
