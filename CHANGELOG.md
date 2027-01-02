# Changelog

This file lists every notable change since the adoption of the
`abuzucom/agents` template. The Git history holds everything before it.

A version heading puts the UTC release date in parentheses. Each date has
one entry. A later change on the same day raises the version and joins
that entry.

## [0.19.1] (2027-01-02)

### Added

- Renew the listener token during a session and join again after an
  interruption of up to 30 minutes.
- Add a Roadmap section to the README. It links the task index in the GitHub
  issues.

### Fixed

- End an attempt to join again that outlasts the 30 minutes.

## [0.17.0] (2027-01-01)

### Added

- Remove room guests without an admission every 15 seconds.
- Let phones reach LiveKit only through the event service.
- Approve a guarded LiveKit entrance and a room check for revoked access.
- Record the decisions on listening in the app.

### Changed

- Require `-livekit-entrance-addr` for the listener API.

## [0.14.0] (2026-12-31)

### Added

- Play the program in the app after the approval.
- Add the join screens and open join links on iOS and Android.
- Add the device key in the secure hardware of iOS and Android phones.
- Approve the device key contract.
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
