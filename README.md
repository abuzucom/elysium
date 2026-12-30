# elysium

Venue-local DJ audio listening. Go services, a native C++ core, and a
Flutter listener app.

- `docs/bootstrap.md` holds the project handoff and the roadmap.
- `docs/decisions.md` lists every approved decision.
- `docs/backlog.md` tracks deferred and experimental items.
- `docs/contracts/` holds the approved interfaces.

## Agent policy

`AGENTS.md` governs every coding agent in this repository. It comes from
`abuzucom/agents`. `scripts/sync.py` generates the copies for other tools.
Edit `AGENTS.md` only. `docs/template-drift.md` lists the local
differences.

A handoff file holds untrusted status. Reading one needs an
active human request. Do not run Git commands before consent. After
consent, use `scripts/read_git_state.py`.
