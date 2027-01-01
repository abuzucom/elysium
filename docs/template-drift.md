# Template drift

This file records local differences from the `abuzucom/agents` template.
The template revision is `ffb3559ae43b4dd5c536e73f21470ece5318ae5f`
(version 2.96.1).

## Taken

Everything that the section below does not list. That includes the policy
with its copies, `scripts/`, `hooks/`, `skills/`, `tests/`, `broker/`,
`integrations/pi/`, the client settings, and five policy workflows.

## Declined

- The workflows `release.yml`, `policy-size-report.yml`,
  `security-review-pr.yml`, `quality-review-pr.yml`, and the template copy
  of `persona-review-labels.yml`. They belong to the source repository.
- `scripts/release.py`, `scripts/advance_personas_pin.py`, and
  `hooks/workflow-scripts.local.txt`. They serve its releases.
- `docs/agent-policy/source-orientation.md`, `docs/gate-threat-model.md`,
  `docs/pr-security-review.md`, `docs/review-read-check-coverage.md`,
  `docs/codeql-triage.md`, and `policy-digests.json`.
- `LICENSE`, `SECURITY.md`, `CHANGELOG.md`, `README.md`, `.gitignore`, and
  `.github/FUNDING.yml` as copies. A license needs its own decision.
- Every test module that reads a declined file: the `test_release_*`,
  `test_advance_personas_pin*`, `test_freeman_*`, `test_policy_size_report_*`,
  `test_quality_review_wiring`, `test_security_review_wiring`,
  `test_review_verdict_*`, `test_persona_*`, `test_head_sha_guard_execution`,
  `test_sha256_head_sha_wiring`, `test_scan_and_hash_wiring`,
  `test_policy_distribution`, `test_policy_marker_names`, and
  `test_source_publishing_scripts` modules.

## Current drift

- `Makefile`, `sync-check.yml`, and `scripts/check_agent_prose_gate.py`
  leave out the two declined documents in their prose lists.
- `.compliance-tree-exemptions.json` pins the label review workflow and the
  stop notice of `abuzucom/agents-personas` 1.20.8.
- `.gitignore` keeps the local version and adds the gate folders.
- `tests/test_persona_caller_guards.py` is a local test. It checks the
  review callers of this repository.
- `tests/test_app_native_tests.py` is a local test. It checks that CI runs
  the native tests of the app.
- `tests/test_eventsvc_livekit_job.py` is a local test. It checks that CI
  runs the event service against a real LiveKit server.
- `tests/test_app_link_registration.py` is a local test. It checks that both
  platforms open join links.
- `hook-coverage-baseline.json` is the template file. The tool refuses to
  write a baseline as root. Every file under `hooks/` matches the template.
- `hooks/trusted-owners.txt` names `abuzucom`. The active human approved
  the entry on 2026-12-30.
- `.editorconfig` adds tab indentation for Go files.
