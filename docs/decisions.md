# Decision register

This register holds the approved architecture baseline for Project
Elysium. `docs/bootstrap.md` holds the full handoff. `docs/backlog.md`
tracks deferred and experimental items.

## Status rules

- D-001 through D-051 carry human approval from the architecture
  discussion.
- D-052 and later detailed questions remain deferred. They carry no
  approval.
- A conflict with an approved entry requires human approval before
  implementation.
- Numerical values below are architecture approvals. They are not
  performance guarantees. Hardware validation must not silently replace
  them.

## Approved architecture decisions

| ID | Approved choice | Implementation-facing contract |
| --- | --- | --- |
| D-001 | Multiple deployment modes | Dedicated venue controller, DJ computer, eventual standalone ESP32 mode |
| D-002 | Controller plus DJ computer first | Venue-local services on a separate controller or DJ computer for MVP; standalone ESP32 hosting later |
| D-003 | Phased POC | DJ-computer proof first; ESP32 broadcaster proof second |
| D-004 | Self-hosted LiveKit WebRTC | Venue-local authenticated encrypted media fanout |
| D-005 | Common custom ingest and gateway | DJ computer and ESP32 share encrypted timestamped Opus ingress |
| D-006 | RTP over DTLS-SRTP | DTLS-negotiated SRTP protection between broadcaster and gateway |
| D-007 | Encoded Opus passthrough | Gateway forwards encoded stereo Opus into LiveKit without transcoding |
| D-008 | In-band RTP metadata | Source capture timing travels through the live media path |
| D-009 | Absolute Capture Time | Prefer standard RTP ACT header extension; forwarding and receiver support require POC verification |
| D-010 | Gateway mapping with stable holdover | Map source capture timing to venue UTC when credible; retain mapping through bounded disruptions |
| D-011 | Targeted native integrations | Swift and Kotlin bridge required receiver timing metadata to Flutter shell |
| D-012 | Dedicated native renderer | Native audio renderer controls buffer and playout rather than relying only on default WebRTC output |
| D-013 | Direct native WebRTC PCM sink | Deliver decoded PCM directly to native renderer; do not route audio blocks through Dart |
| D-014 | Sample-based playback timeline | Reconstruct playout position from capture anchors and source/output sample accounting |
| D-015 | Track WebRTC sample adjustments | Account for inserted, removed, concealed, resampled, and stretched samples |
| D-016 | Narrow WebRTC instrumentation patch | Patch only required metadata/PCM pathways, on both platforms, after separate implementation authorization |
| D-017 | PCM and metadata in one logical block | Associate provenance directly with each PCM block |
| D-018 | Full processing metadata | Include epochs, capture timing, positions, counts, confidence, transformations, synthetic audio, ordering, discontinuities |
| D-019 | Graduated uncertainty recovery | Bound estimation, constrain risky correction, re-anchor when valid, pause/reset when unreliable |
| D-020 | Fixed safety limits with adaptive recovery | Adaptive behavior cannot exceed fixed safety boundaries |
| D-021 | Balanced timing confidence | Normal 20 ms, caution 50 ms, unreliable 100 ms uncertainty thresholds; exact equality semantics deferred |
| D-022 | Low-latency target | Best-effort 80 ms from capture to native phone output; excludes headphone/Bluetooth internal latency |
| D-023 | Aggressive lag thresholds | Gradual correction eligible at 100 ms total latency; major recovery eligible at 180 ms |
| D-024 | Sustained-delay confirmation | Gradual condition for 150 ms; major for 50 ms; rearm after 250 ms at least 10 ms below corresponding threshold |
| D-025 | Bounded adaptive correction | Use playback acceleration within 1%-5% when correcting lag; normal playback remains original speed |
| D-026 | Shared native WSOLA | C++ pitch-preserving time stretching on iOS and Android; account for stereo and sample changes |
| D-027 | Layered major recovery | First discard stale source-aligned native PCM; escalate to WebRTC receiver reconstruction if needed |
| D-028 | Sustained escalation failure | Require 250 ms of verified persistent excessive lag after native recovery before receiver reset |
| D-029 | Adaptive reset cooldown | Maintain 2-15 seconds between synchronization-driven receiver resets; precise adaptation formula deferred |
| D-030 | Conservative reset budget | No more than two synchronization-driven receiver reset attempts per rolling 60 seconds |
| D-031 | Recovery while budget exhausted | Continue native PCM, buffer, and WSOLA recovery; prohibit additional synchronization resets |
| D-032 | Native progress check | After budget replenishment, require D-028 confirmation and 500 ms without sufficient native progress |
| D-033 | Recovery projection | Recovery sufficient if trustworthy projected time to reach 80 ms is at most 5 seconds |
| D-034 | Median-based trend estimator | Use median valid pairwise slopes to estimate lag reduction over the approved recovery window |
| D-035 | Confidence-aware indeterminate handling | Distinguish verified nonpositive progress from unavailable or unreliable projection; seek fresh anchors |
| D-036 | Short indeterminate limit | At most 500 ms additional uncertainty observation after initial 500 ms evaluation, then degraded operation |
| D-037 | Confidence-gated degraded playback | Continue only with verified timeline and acceptable confidence; restrict correction; mute if unreliable |
| D-038 | Bounded adaptive restoration | Require 100-500 ms verified stable timing and valid epoch/position mapping to return to normal control |
| D-039 | Tiered restoration with penalties | Use 100/250/500 ms tiers; disruption penalties increase requirements, capped at 500 ms |
| D-040 | Relative-to-baseline tiers | Baseline +2 ms selects 100 ms, +5 ms selects 250 ms, above +5 ms in normal range selects 500 ms |
| D-041 | Severity-based penalties | Verified recoverable event: +1 tier; serious event: +2 tiers; cap at 500 ms |
| D-042 | Stepwise penalty decay | Remove one penalty tier per 10 seconds of continuous trustworthy timing |
| D-043 | Repeated disturbance classification | Re-anchor preserving continuity: +1; two verified minor interruptions in 10 s: +1; failed restoration or incompatible timeline: +2 |
| D-044 | Guarded adaptive baseline | Five seconds of trustworthy calibration; updates only after 30 seconds stable; freeze in degraded/recovery; invalidate after incompatible state |
| D-045 | Different startup and recovery behavior | Initial startup may use conservative 500 ms fallback; after incompatible state, full five-second recalibration required |
| D-046 | Confidence-weighted median | Baseline derived from weighted median of independently validated timing observations |
| D-047 | Coverage and concentration limits | At least 25 observations in 5 s, at least 3 per second, effective sample count at least 15, no one-second interval above 50% total weight |
| D-048 | Separate retry policies | Rolling five-second calibration evaluated each second; startup active 30 s then retry every 30 s; recovery active 15 s then retry every 15 s |
| D-049 | Weakest-signal weighting | Weight = minimum independently verified stage score, bounded 0.25-1.0; invalid observations excluded |
| D-050 | Full-chain timing provenance | Score capture, gateway mapping, WebRTC processing, and native output timing |
| D-051 | Event-driven score recovery | Four normalized values 1.00/0.75/0.50/0.25; verified adverse events reduce scores and verified stability restores scores gradually |

## Implementation approvals, 2026-11-13

The active human approved these choices during Gate 0 review. They carry
no D-number. D-numbers stay reserved for the architecture decision
sequence.

| Topic | Approved choice | Scope |
| --- | --- | --- |
| Gateway and DJ-computer source language | Go | Gate 1 onward |
| Broadcaster authentication | Mutual DTLS certificates with gateway-pinned fingerprints | Gate 1 encrypted ingest onward. Enrollment, rotation, and revocation details remain deferred. |
| Local LiveKit server for tests | Build a pinned tagged release from source through the Go module proxy. Bind to 127.0.0.1 with test-only keys. | Gate 1 integration tests |
| Gate 1 ingest dependencies | pion/dtls/v3 v3.1.15, pion/srtp/v3 v3.1.3, pion/rtp v1.10.6 | Gate 1 step 1 onward |
| Gate 1 publishing dependencies | livekit/server-sdk-go/v2 v2.19.0 with pion/webrtc/v4 v4.2.26 | Gate 1 step 2 onward |
| Gateway Go version | go 1.26.8 in gateway/go.mod | Gate 1 onward |
| LiveKit test server version | livekit-server v1.13.11 built from source, outside gateway/go.mod | Gate 1 integration tests |
| Mobile and native build infrastructure | Decide at Gate 3 | Pending |
| ESP32 board | Decide at Gate 4 | Pending |
| Temporal audit reference | Bootstrap section 8 serves as the full reference | All gates |
| PCM block and provenance contract | v0 approved: signed 16-bit, fixed 10 ms blocks, per-block change counts, integer percent scores, one-second Dart summary. See docs/contracts/pcm-block-provenance-v0.md. | Gate 3 receiver and renderer |
| Native test framework | doctest 2.5.3 (upgraded from 2.4.11 on 2026-11-13), vendored single header in native/third_party/doctest | Gate 3 onward |
| Native CI runner | Pinned to ubuntu-24.04 for a reproducible toolchain | Gate 3 onward |
| Event, admission, and session design | v0 approved: 10-minute listener tokens refreshed after 5 minutes (amendment A2, merged 2026-11-26, replacing 60 and 30 minutes), admission until event end plus a 4-hour default grace (6-hour maximum, set by organizer or event manager), bounded tokens during venue time holdover, one-time email codes, one device per invitation, passkeys with Argon2id fallback for staff, retention 7 days default and 30 days maximum, request expiry 60 minutes at 10 per minute. See docs/design/event-flow-v0.md. | Gate 5 |
| Hosted native build CI | Phase A approved with prebuilt, unpatched WebRTC. Phase B host decided later. Budget managed by the human in GitHub. Tool versions presented for approval. See docs/design/native-ci-plan.md. | Gate 3 |
| Phase A mobile toolchain | Android NDK r27d LTS 27.3.13750724, Xcode 26.5 on macos-26 (changed from Xcode 16.4 on macos-15 on 2026-11-15). Android cross-compiles only for now. iOS runs tests on the simulator. | Gate 3 Phase A |
| Flutter app shell | Application identifier com.abuzucom.listener. Flutter 3.47.9 (Dart 3.13.7). livekit_client 2.13.2 with flutter_webrtc 1.6.3 and prebuilt WebRTC 150.7871.04. Minimum Android 8.0 (API 26) and iOS 15. iOS builds use Xcode 26.5 on macos-26 (approved 2026-11-15) because device_info_plus needs the iOS 26.1 SDK. | Gate 3 Phase A |
| Native language standard | C++20 | Gate 3 onward |
| Native CI | GitHub Actions job with clang and gcc sanitizer builds | Gate 3 onward |
| PR review checks | Approved 2026-11-16. Immutable Compliance gate from abuzucom/foucault 3.8.8 (d50c22c6589fa6843e1bf50d3da8b29b637a1395). Model security review from the same foucault commit. Model quality review from abuzucom/euler 0.9.1 (9488a8c5edc2045f2ab44f47bf12fac10f2994a8). Both reviews run after Immutable Compliance. Fork pull requests need the safe-to-review label and fork-review environment approval. Workflow actions pin full commit SHAs. Agent co-author trailers carry a name only. Model verdicts stay advisory. See docs/pr-review.md. | All gates |
| Gate 5 event service core | Approved 2026-11-16. Separate Go module eventsvc/ on the venue controller. Device keys use ECDSA P-256 for hardware-backed storage on iOS and Android. LiveKit listener tokens use a direct import of livekit/protocol/auth at the gateway's indirect version v1.51.1-0.20260910121219-271d9cde3897 for the grant format, and golang-jwt/jwt/v5 v5.3.1 for signing with claims stamped from venue UTC (approved 2026-11-16 after the security review). Token issuance refuses a controller system clock offset beyond a configured limit. Storage starts behind an interface with an in-memory implementation. The first increment covers staff approval and listening session tokens only. | Gate 5 |
| Event service HTTP API contract | v0 approved 2026-12-24: three listener routes and four staff routes with JSON bodies, a private venue certificate authority pinned in the app, a loopback-only staff API until staff sign-in lands, the listener-facing LiveKit URL from a new flag in the token response, event identifiers drawn by the service from 16 random bytes, and a staff admission lookup route. No new dependency. See docs/contracts/event-api-v0.md. | Gate 5 |
| Gateway process | Approved 2026-12-25. The operator passes the event identifier as `-room`, one event per process. The newest pinned source takes over the program from an earlier one. The process exits when LiveKit publishing fails, and a supervisor restarts it. Experimental flag defaults: handshake timeout 10 s, 8 source slots, a 64-packet queue, and an idle timeout of 5 s. | Gate 1 |
| Shared Go module | Approved 2026-12-25. Module github.com/abuzucom/elysium/common in common/ holds code that several venue services need, starting with the checked startup file reader. Service modules import it through replace directives that point at the repository directory. No version tags. | All gates |
| Venue time daemon | Approved 2026-12-29. A separate venue time daemon holds the one venue UTC estimate. It lives in a new Go module venuetimed/. The estimator moves there from gateway/internal/venuetime, and the sample mapper stays in the gateway. The first time source is a built-in NTP client on the Go standard library, with GPS later. The daemon accepts a reference only when a minimum number of configured servers agree, and a flag sets the minimum. Experimental flag defaults: poll every 64 s, fresh limit 200 s, holdover limit 1 hour, drift bound 100 ppm, step threshold 500 ms, and NTP uncertainty limit 50 ms for each answer and for the agreed result. The daemon measures elapsed time with the raw monotonic clock of Linux, so a slewed system clock does not break the drift bound. Clients reach the daemon over TLS on the services network with mutual TLS under the private venue certificate authority. The event service is the first client, and the gateway mapping (D-010) follows separately. Any client certificate under the configured client certificate authority may read the time. A client may carry an answer forward with its own monotonic clock up to a maximum age. The daemon persists its epoch counter on disk and continues the count after a restart. When the epoch file is missing or unreadable, the daemon starts again at 1 and logs a warning. The API contract v0 in docs/contracts/venue-time-api-v0.md carries approval from 2026-12-29: one route that returns the state, the venue UTC estimate, its uncertainty, the source, and the epoch, with client rules for the round trip and for the maximum age of an answer. Amendment A1, approved 2026-12-29, adds two client rules: a client checks a repeated epoch number against its carried-forward estimate, and a client that maps audio limits jumps within one epoch. | Gate 5 and D-010 |
| Gateway capture time mapping | Approved 2026-12-29. The gateway estimates the offset from source capture time to venue UTC from the smallest delay within a window and a configured delay bound. Capture time stays unchanged, and the abs-capture-time clock offset field carries the difference. A source without capture time stays unmapped. LiveKit data messages tell phones the quality at each change and once per second, matched by capture time range. At 100 ms of uncertainty or more, the gateway leaves the offset out. Messages carry both the daemon epoch and the timeline count of the gateway. Phones trust the sender identity from the LiveKit server. Experimental flag defaults: jump limit 20 ms, delay bound 20 ms, window 10 s, holdover 60 s. The contract v0 in docs/contracts/mapping-quality-v0.md carries approval from 2026-12-29. Amendment A1, approved 2026-12-29, keeps a new stream epoch unmapped for a warm-up of 1 second. | D-010 |
| PR reviewers | Approved 2026-12-30. The reviewers of abuzucom/agents-personas 1.20.8 (4b2624956d78c5bdbc9c3c9671e514bb90273bb6) replace the foucault and euler callers. foucault, euler, and freeman review every pull request. adorno, generay, and havel run by label. | All gates |
| Agent policy and gates | Approved 2026-12-30. This repository adopts the whole abuzucom/agents template 2.96.1 (ffb3559ae43b4dd5c536e73f21470ece5318ae5f): policy, checkers, hooks, skills, tests, client settings, and five policy workflows. abuzucom is the only trusted owner. docs/template-drift.md lists declined files and local differences. | All gates |
| Listener app flow | Approved 2026-12-31. A QR code with an app link carries the event identifier, the listener API address, and the fingerprint of the venue authority certificate. The camera app of the phone scans it, and a field accepts a pasted link. The app downloads the certificate and compares the fingerprint. A phone without secure key hardware cannot join. While waiting, the app checks for approval every 15 seconds, and a button starts an extra check. The first version plays through the normal WebRTC output as a temporary exception to D-012 and D-013, so D-022 does not apply to it. The app speaks English only at first. Every signed message names the digest of the venue authority certificate, so a forged code cannot relay a phone to the real event service. The join link contract v0 in docs/contracts/join-link-v0.md and event API amendment A1 carry approval from 2026-12-31. | Gate 5 |
| Device key on phones | Approved 2026-12-31. One key per phone serves every event. The key works after the first unlock of the phone, also with a locked screen, so the app can renew its token. Android accepts any secure hardware, not only StrongBox. The iOS CI job also runs tests in the simulator. CI only builds the Android key code. The interface contract v0 in docs/contracts/device-key-v0.md carries approval from 2026-12-31. | Gate 5 |
| Listening in the app | Approved 2026-12-31. The listener starts the program with a Play button after the approval. Other audio on the phone pauses. After a phone call, the program continues without a tap. On Android, a small service in the app keeps the audio running with a locked screen. The app takes no package for it. The interface of that service needs a contract. | Gate 5 |
| Revoked access | Approach approved 2026-12-31. Phones reach the LiveKit signaling only through the event service. It admits only devices with a valid admission. A room check every 15 seconds removes any other participant except the gateway. The text in amendment A4 of docs/design/event-flow-v0.md and amendment A2 of docs/contracts/event-api-v0.md awaits approval. | Gate 5 |
