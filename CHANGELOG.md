# Changelog

This file lists every notable change since the adoption of the
`abuzucom/agents` template. The Git history holds everything before it.

A version heading puts the UTC release date in parentheses. Each date has
one entry. A later change on the same day raises the version and joins
that entry.

## [0.8.0] (2026-12-31)

### Added

- Draft the device key contract for approval.
- Add the join link reader and the event service client to the app.
- Serve the venue authority certificate from the event service.
- Approve the join link contract and event API amendment A1.

### Changed

- Bind every device signature to the venue authority certificate.
- Require `-venue-ca-cert-file` for the listener API.
- Check for fork pull requests in every review caller of this repository.
- Pin the label review workflow with its own fork check.

## [0.2.0] (2026-12-30)

### Added

- Add the label reviewers adorno, generay, and havel and the stop notice.
- Adopt the `abuzucom/agents` template 2.96.1 with its policy, checkers,
  hooks, skills, tests, and policy workflows.

### Changed

- Refuse model reviews of fork pull requests in the callers.
