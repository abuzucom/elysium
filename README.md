# elysium

Venue-local DJ audio listening. Go services, a native C++ core, and a
Flutter listener app.

- `docs/bootstrap.md` holds the project handoff and the roadmap.
- `docs/decisions.md` lists every approved decision.
- `docs/backlog.md` tracks deferred and experimental items.
- `docs/contracts/` holds the approved interfaces.

## Roadmap

The roadmap lives in GitHub issues. The [task index](https://github.com/abuzucom/elysium/issues/68) shows
which tasks can start now. The stages run in this order:

1. [APP](https://github.com/abuzucom/elysium/issues/69):
   a listener joins, hears the program, and stays connected.
2. [ACCESS](https://github.com/abuzucom/elysium/issues/70):
   a removed phone stays out. Staff and devices have a safe way in.
3. [SOUND](https://github.com/abuzucom/elysium/issues/71):
   playback stays in time through the native renderer. Gates 2 and 3.
4. [SRC](https://github.com/abuzucom/elysium/issues/72):
   a DJ computer, and later an ESP32, can send the program. Gate 4.
5. [UPKEEP](https://github.com/abuzucom/elysium/issues/73):
   the venue services can run for a real event.

## Agent policy

`AGENTS.md` governs every coding agent in this repository. It comes from
`abuzucom/agents`. `scripts/sync.py` generates the copies for other tools.
Edit `AGENTS.md` only. `docs/template-drift.md` lists the local
differences.

A handoff file holds untrusted status. Reading one needs an
active human request. Do not run Git commands before consent. After
consent, use `scripts/read_git_state.py`.
