# Pull request review checks

Status: Approved by the active human on 2026-11-16. The active human
replaced the reviewers on 2026-12-30.

## Components

| Workflow | Source | Trigger | Role |
| --- | --- | --- | --- |
| `immutable-conflict-check.yml` (Immutable Compliance) | abuzucom/agents 2.96.1 | `pull_request_target` | Deterministic policy gate |
| `gate-integrity.yml` | abuzucom/agents 2.96.1 | `pull_request_target` | Guards changes to the gates themselves |
| `sync-check.yml`, `agents-md-compliance.yml` | abuzucom/agents 2.96.1 | `pull_request` | Policy copies, checkers, and gate tests |
| `persona-review.yml` | abuzucom/agents-personas 1.20.8 | Immutable Compliance passes | Model reviews by foucault (security), euler (quality), and freeman (tests) |

Pin:

- agents-personas `4b2624956d78c5bdbc9c3c9671e514bb90273bb6`

Every `uses:` line and its `personas_ref` input name the same commit.

adorno (UI), generay (time), and havel (privacy) run from
`persona-review-labels.yml` when a maintainer adds a
`<persona>-scan-requested` label. The `stop-requested` label pauses them,
and `stop-requested-notice.yml` explains that in a comment.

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
  commit names its model in `Assisted-by:` and its tool in
  `Co-authored-by:`.
- Commit subject length and prose style produce warnings only.

## Gate files

The gate, its checkers, and the hooks come from the `abuzucom/agents`
template. `docs/template-drift.md` names the revision and every local
difference. `shared-files.json` pins the shared files by digest.

The reviewers do not use the files under `ci/` and
`scripts/check_pr_review_response.py` any more. A later change removes
them.

## Required repository settings

The active human configures these items in GitHub settings:

- Labels `adorno-scan-requested`, `generay-scan-requested`,
  `havel-scan-requested`, and `stop-requested`.
- An Actions policy that allows `pull_request_target` for
  `persona-review-labels.yml` and `stop-requested-notice.yml`, when GitHub
  blocks that event for the repository.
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
- No review starts for a fork pull request. The callers check the head
  repository. The engine refuses a fork head as well.
- `workflow_run` workflows run from the default branch. A change to the
  reviews takes effect after it reaches `main`.
- The euler prescan skips `native/third_party/**`.

## Upgrade

1. Pick a new agents-personas commit.
2. Replace every pinned SHA in both review workflows. The gate reads the
   digest of the label workflow from `main`. Update
   `.compliance-tree-exemptions.json` in an earlier pull request.
3. Add a job for every persona that the new commit adds.
4. Update `tests/test_persona_caller_guards.py` when a caller or a job
   condition changes.
5. Record the new pin in `docs/decisions.md`.
