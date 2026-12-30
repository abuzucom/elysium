---
name: destructive-act-authorization
description: Ask for and record authorization before any Rule 2 destructive act. Use before deleting files, dropping data, resetting, or rewriting history.
---

# Destructive act authorization

Rule 2 gates every target, including scratch folders and clones from the
current session.

## Steps

1. Restate the exact command.
2. List every target path or ref.
3. Ask once for that command and those targets.
4. After approval, run only that command.
5. Record the authorization, the command, and the UTC execution time in
   the session report.

## Zone deletes

Delete inside the session's own `.scratch/<id>/` or `.worktrees/<id>/` only
with `python scripts/delete_zone_path.py --session <id> <path>`. The command
gate asks for consent.

## Refused targets

The hooks refuse some targets and command families despite approval. Do not
ask for approval of a refused act. Report it and stop.

## Client map

- In a Claude single-repository session, the destructive gates route the
  act to a prompt.
- Other clients ask in chat.

## Enforcement

Tier 3 guidance for the record. The destructive gates give tier 2
coverage where hooks load.

Tiers: `docs/enforcement-matrix.md`.
