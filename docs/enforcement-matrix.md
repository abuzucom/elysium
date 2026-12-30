# Enforcement matrix

Each skill names its tier. A rule claims enforcement only in tier 1 or
tier 2. Tier 3 states its limitation.

## Tier 1 (blocking in CI and pre-commit)

| Rule | Check |
| --- | --- |
| Skill frontmatter allows only `name` and `description` | `scripts/check_gate_adoption.py` full mode |
| Each skill copy matches the canonical file | `scripts/sync.py --check`, `scripts/check_gate_adoption.py` |
| Every skill and copy exists | `scripts/check_gate_adoption.py` |
| Skills use file-based command forms | `tests/test_skill_command_forms.py` through `scripts/run_tests.py` |
| No `.scratch/` path enters a commit or PR diff | `scripts/check_forbidden_paths.py` |
| Shared skills and policy name no specific owner | `scripts/check_shared_neutrality.py` |
| Skill edits need the `gate-change-approved` label | `scripts/check_gate_pr_integrity.py` |

`tests/test_new_checker_wiring.py` fails when CI or pre-commit stops
calling a tier 1 checker.

## Tier 2 (Claude hooks in single-repository sessions)

| Rule | Hook |
| --- | --- |
| Writes below `skills/` route to consent | `hooks/require_consent.py`, `hooks/_gate_core.py` |
| Replies outside label-check work name no CI-required label | `hooks/reinject_agents_policy.py` `Stop` check, `hooks/deny_mcp_github_writes.py`, `scripts/trusted_gh.py` |
| Adoption stays complete on every tool call | `hooks/enforce_gate_adoption.py` with `--fast` |
| One question with one recommendation per call | `hooks/enforce_single_question.py` |
| GitHub MCP review comments, merges, labels, and non-draft PRs deny. Issue comments ask | `hooks/deny_mcp_github_writes.py` |
| Prose choices without a question call block one stop (advisory) | `hooks/detect_prose_options.py` |
| Codex `request_user_input` calls follow the same question shape | `hooks/native_client_gate.py`, `hooks/enforce_single_question.py` |
| Codex prose choices block one stop (advisory) | `hooks/detect_prose_options.py --client codex` |
| A conflicting or unpreviewable merge, pull, rebase, cherry-pick, revert, am, stash apply, or merge checkout denies. Codex, Gemini, and Antigravity reach it through `hooks/native_client_gate.py`. Pi reaches it through `hooks/pi_client_gate.py` | `hooks/_gate_core.py` through the Bash, PowerShell, and CMD gates |
| A `PreToolUse` gate that crashes, cannot launch, or times out blocks the tool call | `"onFailure": "block"` on every `PreToolUse` handler, checked by `tests/test_hook_failure_policy.py` |
| Skill-injected shell commands pass the branch, gate adoption, destructive, and identity gates. Claude Code v2.1.332 or later only | `PreSkillShellCommand` registrations, checked by `tests/test_hook_failure_policy.py` and `tests/test_skill_shell_gate.py` |
| A direct `git merge` denies. Merges run through the checked helper. It moves the branch only by compare and swap from the checked HEAD | `hooks/_gate_core.py`, `scripts/merge_checked.py` |

Multi-repository cloud sessions load no repository hooks.

## Tier 3 (guidance only)

No repository check observes these. Each skill states the limitation.

- Steward acts outside the hooks above
- Explicit `git add` paths
- No raw command or CI output in drafts or handoffs
- Branch recovery, compaction replan, test defect, dependency, and policy
  change procedures
- Handoff content. `scripts/check_handoff_content.py` runs locally only.
- The `mkdir` fallback for session folders
