# Hat prompts — tracked backup + restore

The hat **startup prompts** (`TEAM.md` + one `<hat>.md` per hat) live at
`/opt/data/.claude/hats/`. That directory is **NOT a git repo and is NOT otherwise
backed up** — a bad container recreate wipes any edits made there (the same "hat system
not under git" gotcha called out in TEAM.md / CLAUDE.md).

This folder is the **tracked source of truth**. Whenever you change a hat prompt, edit
the live file *and* update the copy here (or run `--check` to confirm they match), then
commit.

## Files
- `TEAM.md` — shared roster + the live-autonomy section (dispatcher/agent-ready, Atlas
  review lane, `ask` channel, read-only observability map, bounded-proactivity convention).
- `<hat>.md` — per-hat startup prompt (scope + its own owned read-only tools).
- `dirs.map` — hat → repo directory map.
- `restore-hats.sh` — copy these back to `/opt/data/.claude/hats/`.

## Restore (after a container recreate, or when live prompts drift)
```bash
bash clickup-setup/hat-prompts/restore-hats.sh          # restore all prompts
bash clickup-setup/hat-prompts/restore-hats.sh --check  # diff only, exit 1 on drift
```

## Optional: make it automatic
To self-heal on every boot (like Quinn's ops tools), add this line to
`/opt/data/hooks/post-init.sh` (a shared infra hook — founder/ops decision, so it is
NOT wired automatically here):
```bash
bash /opt/data/repos/scepteriq-repos/clickup-setup/hat-prompts/restore-hats.sh || true
```
Until then, the documented manual restore above is the recovery path.

*No secrets live in these prompt files — they reference credential file *paths*, never
values. Keep it that way.*
