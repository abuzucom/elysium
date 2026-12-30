# Pull request review checks

Status: Approved by the active human on 2026-11-16. The active human
replaced the reviewers on 2026-12-30.

## Components

| Workflow | Source | Trigger | Role |
| --- | --- | --- | --- |
| `immutable-conflict-check.yml` (Immutable Compliance) | abuzucom/foucault 3.8.8 | `pull_request_target` on `main` | Deterministic policy gate |
| `persona-review.yml` | abuzucom/agents-personas 1.20.8 | Immutable Compliance passes | Model reviews by foucault (security), euler (quality), and freeman (tests) |

Pin:

- agents-personas `4b2624956d78c5bdbc9c3c9671e514bb90273bb6`

Every `uses:` line and its `personas_ref` input name the same commit.

The personas adorno (UI), generay (time), and havel (privacy) follow in a
later change. A maintainer will request each one with a label. Their
workflow needs the `pull_request_target` trigger, and the current
compliance gate refuses new workflows with it.

The reviewers replace the callers of `abuzucom/foucault` and
`abuzucom/euler`. Anonymous reads of both repositories fail since they
moved into agents-personas, and every review run failed at startup.

## Immutable Compliance

The gate checks out the trusted base and the pull request head. It runs
`scripts/check_compliance_tree.py` from the base checkout. A pull request
cannot weaken the checker it runs under. The gate enforces these rules:

- No secrets, weak hashes, conflict markers, or root containers.
- Every workflow action pins a full commit SHA.
- Every checkout sets `persist-credentials: false`.
- Branch names follow `<type>/<kebab-description>` with the prefixes
  `feat`, `fix`, `chore`, `docs`, and `test`.
- A branch name must not end with an opaque mixed letter and digit token.
- Commit authors resolve to GitHub accounts.
- A co-author trailer with an email address fails the gate. An agent
  label uses a name only, for example `Co-Authored-By: Claude Opus 5.5`.
- Commit subject length and prose style produce warnings only.

## Copied files

These files match foucault `d50c22c` byte for byte:

- `requirements-checkers.txt`
- `.github/workflows/immutable-conflict-check.yml`
- `scripts/check_compliance_tree.py` and the ten checkers it loads
- `scripts/trusted_git.py`, `scripts/trusted_gh.py`,
  `scripts/prose_policy.py`, `scripts/handoff_policy.py`,
  `scripts/branch_name_bans.txt`, and `scripts/prose_bans.txt`
- `scripts/check_pr_review_response.py`
- `ci/build_pr_case.py`, `ci/build_retry_case.py`,
  `ci/run_model_command.py`, `ci/call_model.py`, and
  `ci/model_providers.json`

The reviewers do not use the files under `ci/` and
`scripts/check_pr_review_response.py` any more. A later change removes
them.

## Required repository settings

The active human configures these items in GitHub settings:

- Repository secret `OLLAMA_API_KEY`. The reviews map it to
  `MODEL_API_KEY`.
- Branch protection on `main`. Require Immutable Compliance and the build
  checks. The reviews publish `foucault / security`, `euler / quality`,
  and `freeman / tests`. Never configure one of them as the only required
  status. Model verdicts stay advisory.

## Behavior

- A review starts when Immutable Compliance passes. It starts again when
  that workflow runs again, for example after an edit of the title.
- A `BLOCK` verdict fails the check. `NEEDS-HUMAN` warns and ends neutral.
- A fork pull request gets a skipped check. No review runs for it, and no
  key leaves the repository.
- `workflow_run` workflows run from the default branch. A change to the
  reviews takes effect after it reaches `main`.
- The euler prescan skips `native/third_party/**`.

## Upgrade

1. Pick a new agents-personas commit.
2. Replace every pinned SHA in `persona-review.yml`.
3. Add a job for every persona that the new commit adds.
4. Record the new pin in `docs/decisions.md`.
