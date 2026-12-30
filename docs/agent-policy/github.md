# GitHub operations
Run hosted GitHub operations through:

`python scripts/trusted_gh.py run <gh arguments>`

Read-only repo inspection, checks, workflow reads, and pull request
diffs remain available through the wrapper. GitHub clone and fetch use the
fixed commands `python scripts/trusted_git.py clone <github-url> <directory>`
and `python scripts/trusted_git.py fetch <repository> [refspec...]`. A fetch
remote must be a GitHub URL or a remote name.

PR creation, issue creation, comments, reviews, reactions, forks,
stars, watches, releases, and hosted state changes require active human
consent when the operation is outbound or mutating.

Repository, release, run, secret, variable, and hosted resource deletions are
denied. Administrative merges, visibility changes, authentication changes,
token output, GraphQL mutations, and mutating API methods require the
applicable denial or consent path.

Agents never create, push, move, or delete Git tags. Agents never create,
edit, publish, or delete releases.

Tag auto-follow writes local tags during a fetch. The shell gates deny every
`git fetch` and `git pull` without `--no-tags`. Fetch also needs
`--no-prune-tags`. Pull needs `--no-prune`. The gates also deny `--tags`,
`--prune-tags`, a `tag` operand, a refspec destination in `refs/tags/`, and a
`-c` or `--config-env` override of `tagOpt`. `scripts/trusted_git.py fetch` always passes
`--no-tags` and rejects a tag destination. Read a tag tree into a
remote-tracking ref with this form:

`python scripts/trusted_git.py fetch <repository> <remote> refs/tags/<tag>:refs/remotes/<name>/<tag>`

Managed sandboxes may hide host credentials or block outbound sockets by
default. Closed loopback proxy placeholders include `127.0.0.1:9`,
`localhost:9`, and `[::1]:9`. `scripts/trusted_gh.py` strips loopback discard
proxies on port 9. Exit code 2 marks policy denial. Exit code 1 marks runtime,
timeout, proxy placeholder, or network failure. Exit code 1 never proves
an authentication failure.

For network or unclassified failures, report proxy variable names and retry
the wrapper once before the Git fallback. Do not change user proxy settings
to bypass policy.

## Comments
Use the fixed REST wrapper forms for issue and pull request comments.

- `python scripts/trusted_gh.py comments <issue|pr> <number> [--page <n>]`
- `python scripts/trusted_gh.py comment <issue|pr> <number> --body-file
  .comment-drafts/<file>`

The read form fetches one page of 100 comments. `--page` accepts 1 to 1000
and defaults to 1. A full page prints the next page number.

Both forms target only `origin`. The command gate allows reads on any branch
state, including detached HEAD. Posting requires active human consent. The
gate denies posting on detached HEAD. The wrapper accepts only a regular
UTF-8 draft file directly in the git-ignored `.comment-drafts/` directory.
Use real newlines for line breaks.

POSIX reads drafts with `dir_fd` and `O_NOFOLLOW`. Windows uses no-follow
handles. Other platforms exit 2. Reads still work.

Comments have no Git equivalent or fallback. After a failed comment operation,
report the blocker to the active human and stop.

GitHub MCP `add_issue_comment` and `update_issue_comment` bypass the wrapper.
`deny_mcp_github_writes.py` asks for consent on each call in Claude Code and
Antigravity. Codex, Gemini, and unattended sessions deny both calls. Other
MCP comment and review tools deny. Rule 17 limits every comment to an active
human request.

## REST write forms
Sessions without GraphQL run these wrapper forms over REST. Each asks:
- `run issue edit <n> --body-file <draft> [--title <text>]`
- `run issue create --title <text> --body-file <draft> [--repo <core repository>]`
- `run issue close <n> [--reason completed|not_planned]`
- `run issue reopen <n>`
- `run pr create --draft --title <text> --body-file <draft> [--base <b>]`
- `run pr edit <n> --body-file <draft> [--title <text>]`
`<draft>` names `.comment-drafts/<file>`. Other options reach `gh`
unchanged only with stdin or an absolute `<draft>` on a system with a
no-follow draft read. Other bodies and refused drafts exit 2. The PR base defaults
to the primary branch.

## Git fallback
After a failed wrapper operation, one semantically equivalent Git fallback may
run after active human confirmation. Mark it with
`-c agents.githubFallback=confirmed`. The shell gate routes the marked command
to consent. The gate does not retain cross-process state. Human review enforces
the limit of one use.

## Checkout credentials
The four allowed exceptions permit persistence when the job:

- Pushes commits or tags.
- Pushes to another repository.
- Calls `gh` or a tool that uses the Git credential helper.
- Fetches private submodules or LFS objects.

Check this rule before creating or modifying checkout steps. Do not refactor
unrelated workflows. For an allowed exception, retain `true` or omit the
setting. Add:

`# persist-credentials: true: this job <reason> (Rule 11 exception).`

Flag unrelated violations instead of fixing them under Rule 4.
`scripts/check_persist_credentials.py` checks the rule.

For external repositories, mentions of external accounts also require consent.

`scripts/check_external_pr_refs.py` and the pre-push hook block external
autolinks. The GitHub gate routes outbound commands to consent. Unreadable
origin ownership asks and does not pass. Other client APIs may not observe
every hosted surface.

## Labels
Rule 23 covers these surfaces:

- `--add-label` and `--remove-label` on `gh pr edit` and `gh issue edit`
- `--label` on `gh pr create` and `gh issue create`
- `gh label` commands
- GitHub MCP tools that carry a `labels` field
- REST and GraphQL label writes

The GitHub gate denies the `gh` label options, `gh label`, and `gh api`
mutating requests. In Claude Code, Codex, Gemini, and Antigravity
`hooks/deny_mcp_github_writes.py` denies MCP label fields. The rule binds
every client without that coverage.

The wrapper refuses deny verdicts. It runs ask verdicts without confirming
consent. Clients without shell hooks receive no consent prompt.

`CI_REQUIRED_LABELS` in `hooks/_gate_core.py` lists the labels that required
CI reads. These gates refuse text that names one:

- `scripts/trusted_gh.py` comment, issue, and pull request bodies and titles
- `hooks/deny_mcp_github_writes.py` MCP `body` and `title` fields
- the Claude Code `Stop` check in `hooks/reinject_agents_policy.py`

A branch diff that adds or removes a line naming the label passes only when
that line sits in a path from `scripts/check_gate_pr_integrity.py`
`PROTECTED_PREFIXES` or `PROTECTED_FILES`. The gates read that list from the
committed checker. Only changes pushed to the branch on `origin` count. A
`Stop` reply that names the label blocks once. The repeat `Stop` only warns.
The MCP and `Stop` exemptions read the payload `cwd`. Other clients have no
`Stop` text check.
