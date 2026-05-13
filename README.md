# hermes-patch-status

A small CLI that tells you the live state of every local patch carried on a Hermes-agent checkout — which PRs are still open upstream, which have merged, which can be dropped from your local stack.

When you carry local patches against an upstream repo (the `~/.hermes/hermes-agent` editable-install pattern), you accumulate cherry-picked commits ahead of `origin/main`. As upstream merges your PRs, those commits become redundant — but git won't tell you which ones. This tool does.

## Install

```bash
pip install --user .
# or for development
pip install --user -e '.[test]'
```

Requires Python 3.10+ and the `gh` CLI in `$PATH` (used to query PR state).

## Usage

```bash
# Default: looks at ~/.hermes/hermes-agent vs origin/main on NousResearch/hermes-agent
hermes-patch-status

# Custom repo / fork
hermes-patch-status --repo ~/projects/some-fork --upstream-slug owner/name

# Machine-readable
hermes-patch-status --json | jq '.[] | select(.can_drop_locally)'

# Include PR URLs
hermes-patch-status --urls
```

Example output:

```
SHA      PR     STATE     DROP?  SUBJECT
-------------------------------------------------------------------------------
904a6fa  #24361 OPEN      no     fix(auxiliary): treat aux <task>.model: auto...
390090c3 #24369 MERGED    yes    fix(compressor): reject provider error/refus...
c1d5f9e9 #24586 OPEN      no     fix(auxiliary_client): consult ProviderProfi...
b8b42eed #24599 OPEN      no     fix(auxiliary_client): _get_cached_client...

4 local patches; 1 safe to drop.
```

## How it works

1. `git log --reverse origin/main..HEAD` to enumerate local patches.
2. Regex out the first `#NNN` from each commit's subject line (falls back to body).
3. `gh pr view <N> --repo owner/name --json state,title,url` for each.
4. Render as table (default) or JSON (`--json`).

PR-state lookup failures (gh missing, network down, PR not found) are reported per-row as `UNKNOWN`/`PR_LOOKUP_FAILED` — never crash the whole run.

## Workflow integration

After upstream merges one of your patches:

```bash
hermes-patch-status                     # see what's safe to drop
cd ~/.hermes/hermes-agent
git pull --ff-only origin main          # patch-id dedup drops merged ones
hermes-patch-status                     # confirm it's gone
```

If `git pull --ff-only` refuses because local has diverged in non-trivial ways, restack via cherry-pick (see the `hermes-agent` skill's `references/upstream-pr-and-local-patches.md`).

## Development

```bash
pip install -e '.[test]'
pytest -q
```

15 tests covering:
- PR-number extraction (subject vs body, multiple matches, malformed)
- Git-log parsing (basic, empty, missing ref → GitError)
- `gh` invocation (mocked: OPEN/MERGED/missing-gh/non-zero exit)
- CLI mode dispatch (table, JSON, missing-repo, empty-patches)

## License

MIT
