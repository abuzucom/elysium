# Gate internals

This file describes how the repository gates, checkers, and installers
work. The assembled agent policy does not include it. The imperative notes
below address hook authors, client configuration, and repository owners.
No agent rule lives here. Agent rules live in `AGENTS.md` and
`docs/agent-policy/`. A conflict resolves in favor of the policy.

## Threat model
Repository hooks provide defense in depth. They remain reviewable and
disableable. A repository writer can alter hooks and `.claude/settings.json`.
Tamper resistance requires an external harness, filesystem isolation, or
server-side controls.

The gates read command shape. They lack telemetry on event streams, rates,
volume, and login correlation.

Shell gates allow repeated `scripts/trusted_gh.py` calls and route
`-c agents.githubFallback=confirmed` commands to consent without cross-process
state. Repository hooks cannot force a tool call when a model refuses in prose.

The Claude file tool gate also denies protected file operations and broad
searches.

## Client lifecycle
Keep client output within the client limit.

Claude loads `CLAUDE.md` natively. Built-in Explore and Plan agents skip that
file. Preserve both agents. Inject numbered chunks through `SubagentStart`.

Codex loads `AGENTS.md` natively. Set `project_doc_max_bytes` above the
canonical limit. Set `additionalContextLimit` to zero when supported.

Gemini uses `SessionStart` and `BeforeModel`. Gemini project hooks require
fingerprint trust and permit disablement.

Antigravity uses an ephemeral `PreInvocation` message. Its `PreToolUse`
payload must match its schema. Do not emit unsupported `injectSteps` fields
from `PreToolUse`.

The reinjection hook states external hook precedence on every lifecycle
event.

Codex, Gemini, and Antigravity register `hooks/native_client_gate.py` on
every tool call. It maps native shell, file, patch, and multi-file read
tools onto the canonical shell, identity, infrastructure, and consent gates.
MCP names pass to `deny_mcp_github_writes.py`. Other unmapped tools deny. A
canonical ask denies on Codex and Gemini and becomes `force_ask` on
Antigravity. Every Codex, Gemini, and Antigravity command runs as
`python -I -c <launcher> <root mode> <hook>.py [args]`. Gemini passes
`"$GEMINI_PROJECT_DIR"` as its trusted root. Antigravity passes `parent`
and must start in the project's `.agents/` directory. Codex supplies no
trusted root. Its `search` mode takes the outermost ancestor that holds both
`.git` and `.codex/hooks.json`. A nested checkout with its own Codex hooks
cannot replace the outer project. The root's `hooks` entry must be a real
directory directly inside the resolved root. The launcher runs only a hook
that resolves directly inside that directory. That directory goes last on
`sys.path`. Isolated mode keeps the
working directory and user site out of `sys.path`. A missing root or hook
exits 2. `scripts/check_native_hook_launchers.py` requires that exact form
with each client's root mode. It launches each native gate command from the
client start directory and requires a destructive denial. Codex and Gemini
also launch from `hooks/`.

Claude Code, Codex, and Gemini pass `session_id` to hooks. Their
`SessionStart` creates `.scratch/<id>/` and `.worktrees/<id>/`. Codex has
no native consent prompt. Its zone deletes still deny. Antigravity
passes no session id. The zone helper stays denied there.

Every Claude Code `PreToolUse` handler sets `"onFailure": "block"`. A gate
that crashes, cannot launch, or times out then blocks the tool call. Claude
Code v2.1.295 or later honors the field. Earlier versions ignore it and let
the call run. `UserPromptSubmit` keeps the default, because a broken hook
there would block every prompt. `Stop` and `SubagentStop` ignore the field.

Skill-injected shell commands skip `PreToolUse`. Claude Code sends each one
to `PreSkillShellCommand` only. The registrations for that event run
`enforce_gate_adoption.py`, `enforce_branch_name.py`,
`block_destructive_bash.py`, `enforce_git_identity.py`, and
`block_destructive_powershell.py` with `"onFailure": "block"`. Both
`enforce_branch_name.py` and `enforce_git_identity.py` route the event to the
`PreToolUse` checks. No check validates the event payload against a schema of
its own. The gates read `tool_name` and `tool_input` as for a tool call. The
event can only block. Claude Code blocks an ask
there the same way as a deny. The event needs Claude Code v2.1.332 or later.
Earlier versions run injected commands with no gate and warn about an
unknown event. `requiredMinimumVersion` takes effect only in managed
settings. Organization administrators set it there to enforce the floor.
No repository check enforces it. Codex, Gemini, Antigravity, and Pi expose
no skill-injected command surface to hooks.

Claude Code hooks check the `AskUserQuestion` shape. A Stop hook flags prose
choices as advice. The Codex native gate sends `request_user_input` to the
same shape check. The Codex Stop hook reads `last_assistant_message` and flags
prose choices as advice. Codex rejects `request_user_input` outside Plan mode
unless `.codex/config.toml` enables `default_mode_request_user_input`. Gemini
and Antigravity expose neither to hooks.

## Pi
Run pi through its extension with `broker/pi_broker.py`. This repository
ships a pinned copy of the extension under `integrations/pi/`. The copy
comes from `abuzucom/pi-neapple-pizza` at commit
`65f441a5f3f872fddaee7dd72d06fe15bdcfc17b`. `integrations/pi/pin.json` names
that commit and the SHA-256 digest of each extension file.
`scripts/check_pi_extension_pin.py` fails when a file below
`integrations/pi/` is extra, missing, or changed. CI runs it and runs
`node --test integrations/pi/agents-gate.test.ts` on Linux, macOS, and
Windows. The pinned files keep the source text byte for byte. The pinned
README and docstring still say that the repository adopts no `.pi`
directory. That text predates `.pi/settings.json`.

The extension lives in both repositories. A change to it lands in both. A
change made here goes to `abuzucom/pi-neapple-pizza`. A change made there
comes back here. Each side then pins the commit that holds the change. The
pin check proves only that the copy here matches `pin.json`. No check
proves that the named commit holds the same change in
`abuzucom/pi-neapple-pizza`. Review covers that step.

`.pi/settings.json` lists `../integrations/pi/agents-gate.ts`. pi resolves
project settings paths from the `.pi` directory. pi loads project settings
only after project trust. `defaultProjectTrust` defaults to `ask`. The
first session in a checkout prompts for trust. A trusted checkout then loads the
gates without `-e`. `--no-approve` skips trust-gated project resources.
That session and an untrusted project load no project extension and run no
pi gate. `--no-extensions` turns discovered extensions off. Git hooks, CI,
and the `AGENTS.md` context file still apply in those sessions. A broker
deny at session start shows a notice and does not end the session. Every
broker failure on a tool call denies that call.

`hooks/pi_client_gate.py` follows the request and response format of the
pinned chain. A change to that format needs a matching change in both
repositories. `broker/` ships in this repository but sits outside the
shared file set. An adopter copies `broker/` with the extension. The broker
pin covers the gate closure, and `GATE_PATHS` includes `integrations/pi`.
The broker snapshot therefore holds the extension files. The extension
shows a consent dialog for an ask. The bare `hooks/pi_client_gate.py` command has
no consent channel. It turns every ask into a deny. That reason starts with
the missing consent prompt and then quotes the gate reason. Branch recovery,
pull request creation, comments, and other consent acts then stop.

pi MCP calls reach the MCP gate as `mcp__<server>__<tool>` or through the
`mcp` proxy tool with `server`, `tool`, and `args` fields. Any other tool
name denies and names both shapes.

A GitHub MCP read passes without consent only on a verified read server.
`READ_SERVERS` in `hooks/deny_mcp_github_writes.py` names `github` and
`plugin_engineering_github`. Add another exact server name, one per line,
to `hooks/mcp-read-servers.local.txt` through the gate transaction. The
file is optional and absent from a fresh checkout. A missing file adds no
server. A line that starts with `#` is a comment. A linked list, a list over
16384 bytes, or a list with a non-ASCII byte anywhere adds no server. The
read-server deny reason names these rules.

The broker records every decision with its tool name and reason in
`decisions.jsonl` below its state directory. The state directory is
`%LOCALAPPDATA%\agents-pi-broker` on Windows and
`$XDG_STATE_HOME/agents-pi-broker` or `~/.local/state/agents-pi-broker`
elsewhere. `PI_BROKER_STATE` overrides it. Read the log to find the denial
behind a stopped session.

A log of 4 MiB moves to a numbered archive beside it, such as
`decisions.000001.jsonl`. The next log continues the digest chain. A decision
reads the current log and the end of the newest archive. It denies when that
archive is missing or its end changed. Restore the archive to recover. The
`status` command reads every archive and reports a defect in
`archive_failure`. The broker removes no archive. Archives add up without
a limit. An operator can move old archives elsewhere. Keep the newest one in
place. `status` then reports the first missing number. A `decisions.jsonl`
that is a symbolic link stays in place and keeps growing. The broker writes a
warning to standard error. Use `PI_BROKER_STATE` in place of a link.

On Windows, `scripts/trusted_gh.py` reads `.comment-drafts/` files through
handles that open a reparse point itself. The drafts directory opens with
list access and stays open without delete sharing during the read. Windows
checks share modes only against a handle with data access.

A draft holds 1 to 262144 bytes of valid UTF-8. The wrapper refuses control
and bidi characters except tab, newline, and carriage return. It also refuses
invisible characters that no common text uses, such as U+200B. Joiners and
variation selectors pass. The restricted label check ignores both groups. A
title in a REST write form follows the same character rule and holds one line.

## Cloud sessions
A setup script running `pre-commit install --hook-type pre-push` restores the
pre-push check. Start each cloud session inside one repository. Its hooks
then load natively.

## Compaction events
Claude and Codex report compaction through the session payload `source`
field. The reinjection hook prepends a compaction directive to policy
context for those events.

Claude and Codex deliver policy through hook context. Gemini prepends a
system message. Antigravity uses an ephemeral message.

In Claude Code the `Stop` hook reads the transcript after the last compaction
boundary. It blocks the turn end until one response holds a fenced
`COMPACTION TEXT DISCLOSURE` block with an exact copy of the compaction
summary and of each `<tools-used-before-summary>` element. Only line endings
may differ. The block may add only whitespace and `<system-reminder>` tags. A
repeated failure in one turn ends the turn with a notice to the active human.
The check also reads the payload `last_assistant_message`. The `Stop` event
can fire before the final reply reaches the transcript file. A block reason
names the first mismatch by position only. It never quotes the compaction
text.

A manual compaction starts no model turn. In Claude Code the
`UserPromptSubmit` hook writes the exact expected block to
`.scratch/<session id>/compaction-disclosure.txt` on each human prompt until
a response passes the check. The added context names the file. It never
quotes the compaction text. An unreadable transcript gives the human a notice.
A failed write gives the human a notice and adds no context. Neither case
rejects the prompt. An automatic compaction inside a turn sends no prompt
event. A blocked `Stop` check writes the file in every case. No other client
writes it.

The Codex `Stop` hook applies the same exact-copy check to the rollout file
named by `transcript_path`. The last line with `type` `compacted` marks the
boundary. Its `payload.message` holds the text the model sees. Assistant
`response_item` messages with `output_text` blocks after it and the payload
`last_assistant_message` are the candidates. An empty compaction text, such
as one from remote compaction, and an unreadable or absent rollout pass with
a notice.

Gemini hooks receive no compaction text. `PreCompress` writes `pending` to
`.scratch/<session id>/compaction-pending` through link-refusing opens.
While the state stays pending, `BeforeModel` prepends the compaction
directive. `AfterAgent` denies a `prompt_response` without a closed,
non-empty `COMPACTION TEXT DISCLOSURE` block. A passing response sets the
state to `disclosed`. The Gemini check verifies structure only. It cannot
detect a paraphrase.

Antigravity and Pi expose no compaction event to repository hooks. No
repository hook can verify disclosure there. No repository hook in any
client can verify the stop, plan mode, or continuation claims. An external
harness must enforce them.

## Adoption transaction
`hooks/enforce_gate_adoption.py` calls `scripts/check_gate_adoption.py` before
ordinary work on Claude Code, Codex, Gemini, and Antigravity. The hook permits
only questions, fixed verification, read-only discovery, writes below
`.gate-staging/`, and a staged transaction when the check fails. Staging writes
must resolve below that directory. The installer verifies the staged candidate
before writing. It replaces every other artifact first. It replaces client
registrations last. An interrupted installation remains recoverable through
the same bounded command. A copy failure restores every prior target before
the installer returns failure.

Antigravity recovery accepts `view_file`, `list_dir`, `find_by_name`, and
`grep_search`. It accepts `write_to_file` and `replace_file_content` only when
`TargetFile` resolves below `.gate-staging/`.
`scripts/check_hook_launchers.py` launches the transaction hook through every
configured launcher. `scripts/check_hook_coverage.py` requires test reachability.

## Conflict preview
`conflict_preview_verdict` in `hooks/_gate_core.py` runs inside `git_verdict`.
It previews each conflict-capable Git operation with `git merge-tree
--write-tree`. A rebase replays its commits one at a time, at most 100. Every
preview run sets `GIT_OBJECT_DIRECTORY` to a scratch directory and lists the
repository's object store as an alternate. The preview therefore writes no
object into the repository. Each Git run has a 5 second timeout and a 256 KiB
output bound. One preview has a 10 second total deadline across its runs. A
stash preview models HEAD only. Uncommitted tracked changes and `--index`
therefore deny. A rebase in fork-point mode denies. Git uses that mode by
default without an upstream operand. Trusted Git comes from `scripts/trusted_git.py`. Fixed settings
override user `-c` values for `core.fsmonitor`, `core.hooksPath`, commit
signing, and identity. An unresolvable revision or a directory outside a
repository passes the earlier verdict through. Git fails on those inputs and
writes nothing.

## Adoption layout
Create `docs/project-orientation.md` for the adopter's own commands, protected
paths, architecture, entry points, and operational notes. Keep source repository
facts out of that file. The synchronization and reinjection tools append it to
the policy copies and adoptable output.

The source repository may provide
`docs/agent-policy/source-orientation.md`. Its content must use the
`source orientation:start` and `source orientation:end` markers. Content between those
markers reaches local policy copies but never adoptable output. An adopter may
lack that marked content. Missing adopter orientation content fails closed.

Supporting files must remain regular files within the repository. Keep them
ASCII and below the policy size limit. Synchronization rejects missing,
oversized, non-ASCII, or escaping supporting files.

The source repository uses `scripts/sync.py` for copies and digests of shared
files. `scripts/check_*.py` supplies portable checks. `hooks/` supplies
client enforcement. `tests/` covers checks, hooks, distribution, and wiring.
Client settings live under `.agents/`, `.claude/`, `.codex/`, and `.gemini/`.
Preserve checker flags, hook payloads, reusable workflows, and copied policy
files.

The `gate-adoption` skill holds the template upgrade merge order and the
source publishing tooling rule.

## Gate integrity CI
`gate-integrity.yml` runs on `pull_request_target` with a read-only token. The
default branch supplies the workflow file. A pull request cannot edit its own
check. The job checks out the exact base revision only. The checker fetches a
fork head as Git objects. The job executes no pull request code. Without a
base checker, the job requires the label. It runs the base branch copy of
`scripts/check_gate_pr_integrity.py` against the pull request diff. The same
job runs the base copy of `scripts/check_pr_base.py`. It fails a base outside
the stable branches. Configure GitHub branch protection to require this job.
Repository files cannot enforce the branch rule.

The approval counts only when a person applied it after the last push to the
head branch. The last push must name the head commit. The workflow reads the
push records from the GitHub repository activity endpoint. Unavailable records
reject the approval. A label names no commit. A push that lands seconds before
the click still gains that approval. Compare the head commit after approving.

## Windows test environment
Hooks must not label execution as elevated without a client runtime approval
result. Missing or contradictory approval metadata fails closed. Repository
hooks cannot inspect client prose when the client API hides it. An external
harness must enforce those claims.

## Checker scope
`scripts/check_banned_agents.py` checks commit authors, committers,
`Co-authored-by` trailers, `Assisted-by` trailers, pull request descriptions,
and pull request authors against blanket vendor denylists, specific models,
and wildcard patterns. The checker cannot identify hidden agent use under a
human identity. Platform controls apply separately.

The local identifier check has limits. Only the trusted CI scan blocks. CI
sees only profile paths. Accounts with placeholder names, double encoding, and
homoglyphs pass.

## Prose checkers
`scripts/check_us_spelling.py`, `scripts/check_english_only.py`,
`scripts/check_hedging.py`, and `scripts/check_pull_request_message.py`
stay advisory for human prose. `scripts/check_agent_prose_gate.py`
fails on the same findings for commits or pull requests that disclose
agent authorship through the Rule 14 `Assisted-by`/`Co-authored-by`
trailer (`check_commit_attribution.py::has_agent_label`) or a matching
pull request description line. Undisclosed agent authorship stays
invisible to this signal. `check_banned_agents.py` shares that gap. The
`pr-checks` job in `agents-compliance.yml` runs this gate. No repository
hook runs it.

In `scripts/prose_bans.txt`, each nonempty policy line defines one exact word
or phrase. Section headers define scope. Add entries without changing checker
logic. The denylist source receives the sole exemption from scanning itself. The
handoff exemption section skips matches only for `plan/HANDOFF.md.example`.

`check_us_spelling.py` flags British variants such as `-our`,
`-ise`/`-isation`, `-re`, and doubled consonants before a suffix.

`scripts/check_hedging.py` reports voice, sentence, discourse, escape sequence,
and vocabulary findings as warnings.
`scripts/check_hedging.py` prose findings always return exit code 0. Unreadable
policy data and unsafe metadata return exit code 1. Pattern checks provide
advisory coverage. Human review covers semantic paraphrases and complex
grammar.

## Trusted wrapper
The wrapper resolves `gh` outside the repository and verifies the authenticated
account through a fixed account request. Direct `gh` lookup remains denied
because shell lookup can select an executable inside the repository.

Commands bound to a repository receive a validated `--repo OWNER/REPOSITORY`
target. The wrapper resolves `origin` from the local checkout or worktree
metadata. The wrapper fails closed when that context is missing or unsafe. The
wrapper keeps `gh` execution in an external safe directory.

PR creation also receives a validated `--head OWNER:BRANCH` target
when no head option exists. Global options may precede the GitHub command.

The transport CLI rejects arbitrary Git options, shell expansion, and paths
outside the current workspace. Git receives only an allowlisted environment.

For comment posts the wrapper opens the draft once through a descriptor that
follows no link and reads only that descriptor. It sends the validated bytes
to `gh` on standard input. A later change or link swap cannot alter the posted
body.

## Pull request base
CI workflows run on every pull request base. Gate integrity runs the base
branch copy of `scripts/check_pr_base.py`. It fails a base outside the
stable branches. `forge_verdict` in
`hooks/_gate_core.py` denies `gh pr create` and `gh pr edit` with any other
`--base` or `-B` value. It reads `hooks/primary-branch.txt` and fails
closed on an unusable file. Coverage:
- `scripts/trusted_gh.py` runs the check on every call in every client.
  It exits 2. A `pr create` without a base gets `--base <primary>`, since
  gh otherwise targets the GitHub default branch.
- The Bash, PowerShell, and CMD gates run it for each client that
  registers them.
- `hooks/enforce_pr_base.py` checks the `base` of GitHub MCP
  `create_pull_request` and `update_pull_request` calls in Claude Code.
  Other clients expose no MCP tool calls to repository hooks.

## Checkout credentials
The default `true` writes `GITHUB_TOKEN` to the runner Git configuration. Any
later step or third-party action can read it.

## Policy loader
The loader rejects missing, malformed, non-ASCII, oversized, symlinked, and
special files. It rejects absolute paths and paths that escape the policy root.
It assembles deterministic output and fails closed.
