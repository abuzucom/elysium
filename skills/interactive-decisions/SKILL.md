---
name: interactive-decisions
description: Ask the active human one open choice at a time with one recommendation. Use for clarifying questions, option lists, and sign-off requests.
---

# Interactive decisions

`AGENTS.md` requires one recommendation with its reason for each open choice.
Ask once. Make no independent decision on an open choice.

## Steps

1. List the open choices that block the work. Settle facts by reading the
   code. A fact is not an open choice.
2. Ask one choice per prompt. Wait for the answer before the next prompt.
3. Give two to four options. Put the recommended option first. End its label
   with `(Recommended)`. State the true reason in its description. Name any
   gate or sign-off cost. Never recommend or omit an option to avoid a gate.
   Step 4 governs sign-off requests on gated acts.
4. For a sign-off request on a gated act, mark no option `(Recommended)`.
   End the gated option label with `(Requires sign-off)`. Name the rule and
   the artifact in that label. The gate requires Rule 2, 3, 6, 9, or 22 in
   that label.
5. Make each question stand alone. Name the files, commands, and findings it
   depends on.
6. Never present options in prose. Use the client's structured question tool
   when one exists.
7. Apply the answer as given. A new open choice starts a new prompt.

## Client map

- Claude Code asks through `AskUserQuestion`. A hook denies a call with more
  than one question, fewer than two or more than four options, or labels
  outside the open-choice and sign-off shapes. An advisory Stop hook blocks
  one stop when the final message offers choices in prose without a question
  call.
- Codex asks through `request_user_input`. `.codex/config.toml` enables
  `default_mode_request_user_input`. That setting lets the tool work outside
  Plan mode. The native gate denies a call that breaks the Claude Code shape
  rules. An advisory Stop hook blocks one stop when the final message offers
  choices in prose.
- Gemini and Antigravity expose no question tool to hooks. Ask in chat with
  the same shape. Number the options and mark the recommended one.

## Enforcement

Tier 2 for the Claude Code and Codex question shape. The prose Stop hooks
are advisory. Tier 3 guidance for Gemini and Antigravity.

Tiers: `docs/enforcement-matrix.md`.
