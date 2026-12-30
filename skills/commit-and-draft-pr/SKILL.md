---
name: commit-and-draft-pr
description: Commit and validate work, then open a draft pull request. Use before any commit, push, or branch merge.
---

# Commit and draft PR

## Before the first commit

Follow the `git-identity-recovery` skill.

## Stage

- Stage explicit repository-relative paths only.
- Do not use `git add -f`, `git add -A`, or `git add .`.
- Do not stage anything under `.scratch/` or `.worktrees/`.

## Scan

Run these on the staged files. On a finding, stop all commits and posts.
Report the file and line without the value. Recommend rotation for a
secret.

- `python scripts/check_secrets_heuristic.py <files>`
- `python scripts/check_local_paths.py <files>`

## Commit

1. Write the message to a file in `.scratch/<id>/`.
2. Format the subject as `type: description`. Use imperative mood, at most
   50 characters, and no trailing period. The types are feat, fix, chore,
   docs, test, and ci.
3. Wrap the body at 72 characters.
4. Add the trailers `Co-authored-by: <tool>` and `Assisted-by: <model>`
   without an email. Name the true active model.
5. Run `git commit -F <message file>`.

Do not pass message text on the command line.

## Changelog

Advance the SemVer version in `CHANGELOG.md`. Keep one entry per UTC date.
Merge same-day changes into that entry under the new version.

## Validate

Finish every edit before the full suite run. A later edit invalidates the
result. Run each command alone:

1. `python scripts/sync.py --check`
2. `python scripts/check_gate_adoption.py`
3. `python scripts/lint_style.py`
4. `python scripts/check_changelog.py`
5. `python scripts/check_commit_message.py --base <revision> --head HEAD`
6. `python scripts/check_git_identity.py --strict --unpushed`
7. `python scripts/run_tests.py`, at most once per push

## Push

Ask before each push. Name the branch explicitly:
`git push -u origin <branch>`.

For a fix to an open pull request, the slow coverage check order depends on
the changed paths:

- A fix that adds, changes, moves, or deletes no file under `hooks/`,
  `scripts/`, or `tests/` runs coverage after the push.
- A fix that touches a file under those paths runs coverage before the push.

Every push still needs approval.

## Draft PR

1. Read the PR template when present. Fill its headings.
2. Write the body to `.comment-drafts/<file>`.
3. Ask once. Then run
   `python scripts/trusted_gh.py run pr create --draft --title <title> --body-file .comment-drafts/<file>`.
4. Do not set labels.

## Merge

Run each step alone and in order. Stop on the first failure.

1. Fetch the target with
   `python scripts/trusted_git.py fetch . origin <branch>:refs/remotes/origin/<branch>`.
   The first operand names the repository directory. The second names the
   remote. The shell gates deny every `git pull`, including `--ff-only`.
2. Resolve the target once with
   `git rev-parse --verify refs/remotes/origin/<branch>^{commit}`. Record
   the commit ID. Use only that ID in later steps. A ref can move between two
   commands. A commit ID cannot.
3. Run `python scripts/check_merge_safety.py <commit-id>`.
4. Write the merge commit message to `.scratch/<id>/merge-message.txt`.
   Follow the Commit section rules for the subject and trailers.
5. Run
   `python scripts/merge_checked.py <commit-id> --message-file .scratch/<id>/merge-message.txt`
   alone. The shell gates deny a direct `git merge`. The helper needs a
   branch HEAD and a clean tracked tree. It previews the merge. It refuses
   a conflict and names the paths. It commits the merge with
   `git commit-tree` after the pre-commit and commit-msg hooks pass in a
   temporary worktree. It moves the branch only while the branch still
   names the checked HEAD. Codex and Gemini offer no consent prompt for
   the helper. Agents in those clients cannot merge.
6. A refusal that names only regenerated files calls for a rebuild without a
   merge. The regenerated files are `shared-files.json`,
   `policy-digests.json`, and the policy and skill copies. Cut a new branch
   from the target. Apply the source changes again with the edit tools. Run
   `python scripts/sync.py --write-shared`, then `python scripts/sync.py`.
   Never resolve those files by hand.
7. After a clean merge, regenerate the same files:
   - `python scripts/sync.py --write-shared`
   - `python scripts/sync.py`
8. Verify:
   - `python scripts/sync.py --check`
   - `python scripts/check_gate_adoption.py`
   - `python scripts/check_conflict_markers.py`
9. Commit the regenerated files separately with the steps in the Commit
   section. The merge commit already exists.

When a pull, rebase, cherry-pick, or revert leaves the gate set incomplete,
the adoption gate routes the exact abort command to the active human. Run
it alone from the same working tree.

## Client map

- Claude asks with the structured question tool.
- Codex, Gemini, and Antigravity ask in chat.
- Claude, Codex, Gemini, Antigravity, and Pi receive the same merge preview
  through the shared shell gates.

## Enforcement

Tier 3 guidance for staging and drafting. `check_commit_message.py`,
`check_commit_attribution.py`, `check_changelog.py`, and the agent prose
gate run in CI.

Tier 1 for merges. `hooks/_gate_core.py` denies a direct `git merge`.
`scripts/merge_checked.py` moves the branch only by compare and swap from
the checked HEAD. `tests/test_merge_checked.py` covers a branch move before
the swap, a HEAD switch after the check, and a refusing hook. A pull,
rebase, cherry-pick, revert, or stash apply keeps the hook-time preview. A
chained command or another process can move HEAD after that preview. The
rebuild and regeneration steps stay tier 3 guidance.

Tiers: `docs/enforcement-matrix.md`.
