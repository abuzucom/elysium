# Deferred decision backlog

Items here carry no approval. Experimental values stay labeled as
experimental until a human approves them. Approved choices live in
`docs/decisions.md`.

## Timing and synchronization

- Timing score event classifications, score recovery timing and evidence,
  effective sample-count formula, and baseline adjustment-rate limits.
- Minor timing-interruption classification, event deduplication, and
  overlap semantics.
- Exact threshold equality and uncertainty hysteresis semantics for D-021.
- Precise cooldown adaptation for D-029.
- Epoch re-anchoring semantics.

## Gateway RTP timing (experimental configuration)

- RTP timestamp reorder window. The `rtptime` package takes it as caller
  configuration with no default value.
- Forward jump limit that opens a new stream epoch. The `rtptime` package
  takes it as caller configuration with no default value.
- Boundary semantics. The `rtptime` package keeps the current epoch for a
  forward jump equal to the limit. It treats a backward step equal to the
  reorder window as a late packet.
- Treatment of repeated RTP timestamps such as duplicates and
  retransmissions.
- Gateway values for the abs-capture-time clock offset field. The gateway
  acts as the RTP sender toward LiveKit. The D-010 mapping of source
  capture time to venue UTC determines the field values.

## Gateway ingest (experimental configuration)

- Handshake timeout, maximum concurrent sources, and per-session RTP queue
  depth. The `ingest` package takes them as caller configuration with no
  default values.
- Per-peer DTLS datagram queue depth of 64 and SRTP replay window of 64
  packets. Both live as package constants.
- SRTP protection profile order: AEAD_AES_128_GCM first, then
  AES128_CM_HMAC_SHA1_80 as a fallback for constrained broadcasters.
- Handshake slot exhaustion. Any address that sends a ClientHello can
  hold one of the limited source slots until the handshake timeout.
  Rate limiting and network segmentation (VLAN 20) remain open.
- Only a ClientHello in epoch zero opens a peer. Any other DTLS record
  from an unknown address takes no slot. A source answers a gateway
  close with an encrypted alert. Before this rule, that alert held a
  slot until the handshake timeout.
- SRTCP from sources is dropped. Sender reports and feedback handling
  remain open.
- Idle timeout. A session with no authenticated RTP for the configured
  time closes and frees its source slot. The `ingest` package takes it
  as caller configuration. Zero turns it off, and existing callers stay
  unchanged. The approved gateway process default is 5 seconds
  (`docs/decisions.md`).
- Only RTP that passes SRTP authentication counts as activity. RTP
  with a spoofed source address cannot hold a slot.
- A source that completes the handshake and never sends RTP also goes
  idle. `Session.EndedIdle` tells an idle close from a clean close.
- A session that waits unaccepted still holds its place in the accept
  queue after an idle close. A process that always accepts is not
  affected.

## Gateway publishing (Gate 1 step 2 findings)

- The LiveKit v1.13.11 SFU injects Opus silence frames on a downtrack when
  a subscriber attaches before media flows, on publisher mute, and on
  close (`pkg/sfu/downtrack.go`). The integration test observed 2 such
  frames before the program started. D-018 provenance must mark them as
  synthetic audio. The receiver needs a rule to detect them.
- The published track carries no LiveKit track source. Setting one needs
  a direct `livekit/protocol` import, which awaits dependency approval.
- The `livekit-integration` CI job builds livekit-server v1.13.11 from the
  Go module proxy and runs the `-tags livekit` integration tests on pull
  requests that touch `gateway/`.
- Publisher reconnection after a LiveKit restart stays out of the
  process by decision. The gateway exits on the first loss, and a
  supervisor restarts it (`docs/decisions.md`).

## Gateway process (experimental configuration and findings)

- `gateway/cmd/gateway` serves one event. `-room` takes the event
  identifier from the event service. Listener tokens name the same
  room.
- Flag defaults: handshake timeout 10 seconds, 8 source slots, a
  64-packet queue, and an idle timeout of 5 seconds. The process
  refuses an idle timeout of zero.
- The gateway joins the room as identity `gateway` and publishes the
  track `program`. LiveKit keeps one session per identity, so a second
  gateway for the same room replaces the first.
- The newest pinned source takes the program over. The gateway closes
  the earlier session, which frees its slot. RTP sequence numbers and
  timestamps then jump to those of the new source. Subscribers see a
  new stream epoch.
- The LiveKit SDK reports a lost server as reconnecting at once. It
  then retries for 61 seconds before it reports the final disconnect.
  The process exits on the first report. A short signaling loss that
  the SDK could have survived also costs a restart.
- Measured with LiveKit v1.13.11 on loopback: the process exits
  within one second of a killed server. A LiveKit server that
  receives SIGTERM drains first and keeps the gateway connected.
- `-livekit-url` must use `wss`. Plain `ws` works only on a loopback
  host, because the join token travels over this connection.
- `-allowed-source` takes SHA-256 certificate fingerprints as hex.
  The start line logs the gateway's own fingerprint for sources to
  pin. Certificate enrollment, rotation, and revocation remain open.
- The log records the fingerprint and the UDP address of each source.
  It records no payload and no secret.
- The LiveKit SDK writes its own lines to stderr through the standard
  `log` package. A sample held no secret and no token. Routing them
  into the structured log needs a direct `livekit/protocol` import,
  which awaits dependency approval.
- A failed LiveKit connect reports the room name in its error. The
  room name is the event identifier. The retention question for event
  identifiers in logs covers it.
- A source finishes its handshake a moment before the gateway
  registers the session. The gateway drops RTP that arrives in
  between. A source that sends at once can lose its first packets.
- Without a venue time daemon, the gateway forwards abs-capture-time
  from the source unchanged.
- `gateway/cmd/testsource` is a test-only source. It sends one numbered
  filler packet per 10 ms over DTLS-SRTP, with abs-capture-time from
  the system clock on request. The payloads are not encoded Opus. A
  listener cannot decode them.
- The test source pins the gateway by the fingerprint from the gateway
  start line. It exits with an error when the gateway ends its
  session, for example after a takeover. It does not reconnect.
- A source learns about the end of its session from the DTLS close
  alert. A gateway process that dies sends none. The source then keeps
  sending into nothing. Detection of a dead gateway remains open.
- The DTLS library marks a connection closed before it writes the
  close alert. The gateway holds the datagram path open until that
  write is done. About one close in ten lost its alert before.
- Measured with LiveKit v1.13.11 on loopback and both built programs:
  a listener hears 200 of 200 packets with payloads unchanged. After a
  takeover, the listener hears the new source in order. LiveKit
  forwards the packets despite the jump in sequence numbers.
- abs-capture-time carries 32 bits of NTP seconds. They wrap on
  2036-02-07. `rtptime.EncodeNTPTime` wraps with them. A receiver must
  resolve the era from its own clock.
- A DJ-computer source program and its Opus encoder remain open.

## Capture time mapping (experimental configuration and findings)

- `gateway/internal/capturemap` implements the offset rule and the
  states of `docs/contracts/mapping-quality-v0.md`. The gateway process
  uses it with `-venue-time-addr`. Without that flag, capture time
  passes through unchanged and no message goes out.
- Flag defaults: jump limit 20 ms, delay bound 20 ms, window 10
  seconds, and holdover 60 seconds. Constants: warm-up 1 second, RTP
  reorder window 100 ms, forward jump 1 second, source drift 100 ppm,
  and uncertainty limit 100 ms.
- The gateway uses the raw clock for arrivals and venue time. It then
  needs Linux.
- Quality messages wait in a queue of 32 and never delay audio. A full
  queue drops a message. The next repetition covers it.
- A takeover sends a short `no_source` message between both sources.
- The gateway sends no last message when it stops. A phone learns it
  from the end of the participant.
- Ingest stamps the arrival when it takes a packet from the socket.
  Time in the socket buffer counts as network delay.
- Each stream epoch stays unmapped for a warm-up of 1 second. When no
  packet of that second arrives within the delay bound, the stated
  uncertainty is still too small until a faster packet arrives.
- A correction of the estimate above the jump limit starts a timeline,
  like a jump of venue time does.
- A source clock that steps against RTP time by more than the jump
  limit starts a stream epoch. A smaller step stays unnoticed. After a
  small step back, the mapping is wrong by that step for up to one
  window, and the uncertainty does not cover it.
- The holdover limit of the mapping covers missing packets only. When
  the venue time daemon is in holdover, its own limit and the 100 ms
  uncertainty limit apply.
- A packet without capture time carries no offset. It does not change
  the state while other packets of the source carry capture time.
- `gateway/internal/venuetime`, the earlier sample mapper, has no user.
  The contract maps capture time directly. Removal needs a decision.

## Venue time and sample mapping (experimental configuration)

- Fresh limit, holdover limit, maximum oscillator drift, and step
  threshold for the venue time service. The estimator package takes
  them as caller configuration with no default values.
- The estimator lives in `venuetimed/internal/venuetime`, in the venue
  time daemon module (decision of 2026-12-29). The sample mapper stays
  in `gateway/internal/venuetime`. The daemon runs the estimator.
- Both packages keep their own copy of three small helpers for drift
  scaling, UTC checks, and absolute durations. The daemon client has
  its own drift scaling, because it rounds up. A shared home for the
  helpers remains open.
- Source priority: GPS above NTP. NTP may replace GPS only after GPS
  leaves the fresh window. A correction beyond the step threshold starts
  a new venue epoch instead of silently rewriting the timeline.
- Small corrections within the step threshold apply immediately. Slewing
  remains open.
- Sample mapping uses the nominal sample rate from the latest anchor.
  Source clock rate estimation remains open. Uncertainty grows with the
  configured source drift bound.
- Anchor derivation from abs-capture-time and gateway receive time, and
  network delay estimation, remain open.
- A GPS adapter and RouterOS feasibility remain open.

## NTP client (experimental configuration and findings)

- `venuetimed/internal/ntp` asks every configured server once per round
  and returns one reference.
- The uncertainty limit is 50 ms (decision of 2026-12-29), the caution
  level of D-021. It bounds each answer and the agreed result. A
  server whose network delay alone reaches 100 ms never passes it.
- Servers agree when their uncertainty intervals share an instant. The
  largest agreeing group wins. When groups tie, the result spans all of
  them. A span beyond the uncertainty limit fails the round.
- With a minimum of 1, one server that agrees with no other can still
  fail the round or widen the result. It cannot win a far split alone.
- The client never reads the system clock. It resolves the 32-bit NTP
  seconds against 2026-01-01 and accepts instants for 50 years from
  then. A server at the Unix epoch falls outside that window.
- Plain NTP carries no authentication. A random cookie rejects forgers
  that do not see the request. An attacker on the path to enough
  servers can still shift venue time.
- After DENY or RSTR, the client never asks that server again. A
  daemon restart clears this. After RATE, the client skips rounds. The
  gap grows with each RATE answer up to 15 rounds and never shrinks.
- Behavior around a leap second remains open. Servers that smear the
  leap can disagree with servers that step.

## Venue time daemon (experimental configuration and findings)

- `venuetimed/cmd/venuetimed` serves `GET /v0/time` over mutual TLS.
  `-min-agreeing` has no default, because the decision of 2026-12-29
  names none.
- Flag defaults: poll 64 seconds, fresh 200 seconds, holdover 1 hour,
  drift bound 100 ppm, step threshold 500 ms, NTP uncertainty limit
  50 ms, and NTP round timeout 5 seconds.
- Server limits: 8192 header bytes, 5 seconds for a header and for a
  request, and 90 seconds for an idle connection.
- A failed round waits for the next poll. A daemon that starts before
  the network is up stays unsynchronized for up to 64 seconds more.
- The daemon measures elapsed time with the raw monotonic clock of
  Linux (decision of 2026-12-29). A time daemon that slews the system
  clock does not change its rate. The daemon does not start on another
  operating system.
- The raw clock stops while the host sleeps, and the uncertainty does
  not cover that. The controller must not sleep.
- The Go runtime clock still drives timers and timeouts.
- The daemon refuses to start when others can write the epoch file. It
  keeps the count in that case. It also refuses to start when it cannot
  create a missing epoch file.
- Two daemons must not share one epoch file. Nothing prevents it yet.
- The certificate validity check reads the system clock. A controller
  with a wrong system clock can refuse valid client certificates.
- A certificate that names no usage at all passes the standard Go
  check. The daemon refuses it, as the contract requires.

## Venue time client (experimental configuration and findings)

- `common/venueclient` applies client rules 1 to 9 of the contract.
  Rule 10 stays with the gateway increment, because only a client that
  maps audio needs it.
- Client values: one request per second, 2 seconds request timeout,
  100 ms maximum round trip, 5 seconds maximum age, and a 100 ppm drift
  bound. They are constants. No flag changes them.
- The event service reads the daemon with `-venue-time-addr` and three
  certificate files. It uses the raw clock and then needs Linux.
- The certificates are read at start. A rotation needs a restart.
- The event service starts without waiting for the daemon. Approvals
  and tokens answer `venue_time_unavailable` until the first answer.
- The event service still compares venue time with the system clock
  (`-max-clock-offset`).

## Native lag detection (experimental behavior)

- Threshold equality is caller configuration in `ThresholdEquality`. The
  D-021 equality decision remains deferred.
- A condition counts as continuous between consecutive observations that
  each meet it. Observation cadence follows the 10 ms playout pull.
- Major recovery disarms gradual correction when it fires. Gradual
  correction then needs its own rearm hold.
- A monotonic clock regression discards pending confirmation and rearm
  timers and restarts from the regressed observation.
- The native CI job stays pinned to `ubuntu-24.04` by human decision.
  A move to a newer runner image needs a deliberate toolchain upgrade.

## Native timeline accounting (experimental behavior)

- Source frames per block equal output frames minus inserted, concealed,
  comfort noise, and SFU synthetic frames, plus removed frames. The
  categories count as disjoint. Whether NetEq expand overlaps
  concealment needs confirmation against the libwebrtc patch (D-016).
- A new stream epoch or a declared discontinuity restarts source
  position prediction. Any other mismatch reports a source jump.
- Contract validation also requires venue mapping to imply capture time,
  holdover to imply venue mapping, and synthetic frame counts to imply
  the synthetic flag.
- The receiver and renderer sides of the contract still wait for Gate 3
  native build infrastructure. The C++ definition and validation exist
  in `native/include/elysium/pcm/v0/block.hpp`.

## WSOLA prototype (experimental configuration and findings)

- Window 960 frames (20 ms), hop 480 frames, search +/-240 frames
  (5 ms), periodic Hann window, mono-mix normalized cross-correlation.
  All remain experimental values.
- Allowed speeds: exactly 1.00, or 1.01 to 1.05 (D-025). The stretcher
  rejects other values and keeps its current speed.
- Normal speed bypasses the stretcher with no buffering. While a
  correction runs, the stretcher buffers 16 to 24 ms and needs 1200
  frames of look-ahead from the renderer backlog. The one-hop (10 ms)
  crossfade at each mode change is experimental.
- At 1.03 the click test lost 2 of 100 transients. Transient-aware
  segment selection remains open.
- Speed changes between accelerated speeds apply at the next segment.
  The audible effect of mode changes and speed steps remains unmeasured
  by listening tests.
- See `docs/poc/wsola-offline-2026-11-13.md` and
  `docs/poc/wsola-bypass-2026-11-14.md` for the measurements.

## DSP and audio rendering

- WSOLA window and search parameters.
- DSP audio transitions.
- Fade and unmute behavior.
- User notification.

## WebRTC and LiveKit feasibility

These Gate 0 findings remain unverified.

- Resolved at Gate 1 step 3 for a Go subscriber: LiveKit v1.13.11
  negotiates abs-capture-time on audio in both directions and forwards it
  byte-identical, signed clock offset included. The source used extension
  ID 14. The subscriber negotiated ID 2. The publisher translates the ID
  through the SDK LocalTrack.
- LiveKit rewrites abs-capture-time to the SFU clock and drops the clock
  offset when a subscriber has sender report pass-through disabled. The
  default keeps pass-through. Venue deployment configuration must keep it.
- The abs-capture-time content of SFU-injected silence frames is
  unverified.
- LiveKit may rewrite RTP sequence numbers and timestamps per subscriber.
  Receiver sample positions must therefore derive from ACT rather than
  raw RTP timestamps.
- libwebrtc receivers may leave abs-capture-time disabled in default
  negotiation. A client-side change may precede the D-016 patch.
- libwebrtc delivers decoded audio only when the audio device module pulls
  playout data. The native renderer likely needs a custom audio device
  module that drives the 10 ms pull from its own output clock. This
  finding affects the scope of D-012, D-013, and D-016.
- `AudioTrackSinkInterface::OnData` exposes capture time in milliseconds
  only. Millisecond precision alone does not satisfy D-018 provenance.
- Native WebRTC patch and version feasibility.

## Security and admission

- The event design in `docs/design/event-flow-v0.md` is approved v0.
  The device replacement procedure for the one-device invitation limit
  remains open.

- Broadcaster certificate enrollment, rotation, and revocation procedure.
- Shared listener tokens: a phone hotspot or tethering puts other phones
  behind an admitted phone's address. Those phones still need their own
  admission, because challenges and tokens require the admitted device
  key. An admitted listener who extracts its token can still hand it
  on. The token is a bearer JWT that LiveKit does not bind to the device
  key. LiveKit v1.13.11 disconnects the earlier session when a second
  participant joins with the same identity, so a shared token admits one
  listener at a time (`gateway/internal/publish/identity_test.go`).
  The same rule lets a holder of a shared token disconnect the admitted
  listener and take its place. Admission is one session at a time, not
  bound to the device key.
  Relaying the audio itself stays outside access control.
- Revoked access holds only behind the LiveKit entrance. LiveKit renews the
  token of every participant and accepts it after a removal. A phone that
  reaches the LiveKit signaling port itself can therefore return. The
  LiveKit setting `bind_addresses` must close that port to phones.
- A connection that passes the entrance just before a revocation can reach
  the room just after the removal. The room check ends that session within
  one sweep interval.

## Event service core (experimental configuration and findings)

- Challenge lifetime of 60 seconds, at most 4096 outstanding challenges,
  and a minimum token lifetime of 60 seconds. All three live as package
  constants in `eventsvc/internal/admission`.
- The rate limiter sweeps idle source addresses once it tracks more than
  1024 of them.
- Each rate limiter tracks at most 4096 source addresses with activity
  inside its window. A new address past that cap is rejected until idle
  addresses age out. Tracked addresses keep their own limit.
- Challenges carry a per-device quota of 10 per 60-second window,
  equal to the challenge lifetime. One admitted device therefore holds
  at most 10 outstanding challenges. The quota tracks at most 4096
  devices. `Challenge` takes the source address and a signed
  `ChallengeRequest` (design amendment A1).
- Each source address may send at most 10 failed challenge requests
  per 60-second window. Bad signatures, bad nonces, replays, and
  missing or revoked admissions count. Valid requests, device quota
  rejections, pool cap rejections, and unknown or malformed events do
  not count. An address past the budget is refused before signature
  verification.
- A device over its quota is refused before signature verification. The
  check reads the quota without charging it. The device quota and the
  nonce are charged only once a challenge is issued. A pool cap
  rejection costs the device nothing and leaves the signed request
  valid for a retry.
- Challenge request nonces hold 16 bytes. The service rejects a reused
  nonce for 60 seconds after first use. A replay captured from the
  transport after that window spends one slot of the device quota. The
  replayer cannot answer the resulting challenge without the device
  key.
- Residual risk: a sender flooding invalid challenge requests can
  exhaust the failure budget of a shared address. Per-client
  addressing and client isolation on VLAN 10 remain the mitigation.
- Challenge issuance checks admission existence and revocation only.
  Token issuance still enforces admission expiry.
- One event holds at most 2048 outstanding challenges, half of the
  4096 pool. One event cannot lock out listeners of another event.
- One event holds at most 1000 open admission requests. Requests past
  the cap are rejected. A device with an open request still receives
  it. The cap bounds store growth and keeps the six-digit code space
  sparse.
- The LiveKit API secret must hold at least 32 bytes, the HS256 key
  size.
- Request expiry, challenge expiry, and rate windows use a monotonic
  clock. Admission validity and token lifetime use venue UTC.
- Staff approval needs a usable venue UTC estimate to record the
  approval instant. An unsynchronized venue clock refuses approval.
- A device with an open request receives that request again instead of a
  new code. The repeat still counts toward the rate limit.
- The service signs listener tokens itself and stamps the JWT issue,
  not-before, and expiry claims from venue UTC. LiveKit checks the
  claims against the controller system clock. Every claim moves back by
  the full `MaxClockOffset`. A system clock lagging by up to that bound
  at any time during the token lifetime still rejects the token by the
  venue expiry. A system clock ahead only ends the token early. A gap
  beyond `MaxClockOffset` at issue refuses tokens.
- Deployment requirement: the controller system clock must stay within
  `MaxClockOffset` of venue UTC for every token lifetime. The value must
  stay below the 60-second minimum token lifetime. The deployment value
  and how the controller disciplines its system clock remain open.
- Decided by the active human (2026-11-16): the event service removes a
  participant from the LiveKit room when its admission ends or is
  revoked. Room removal enforces the admission end even when the
  controller clock leaves its bound.
- `Revoke` takes the admission ID and refuses with `ErrAdmissionChanged`
  when the device holds a different admission, so a stale decision
  cannot revoke a replacement. It removes the device from the event room
  through the LiveKit room service API and records the removal on the
  admission. The admission stays revoked when removal fails, and a
  repeated `Revoke` retries it. A repeated `Revoke` after a successful
  removal makes no room call. After a failed revocation removal, approval
  of the device waits with `ErrRemovalPending` until the removal
  succeeds. The sweep retries it. `ExpireAdmissions` removes devices
  whose admission ended by the latest possible venue time and records
  the removal on the admission. A failed removal is retried on the next
  call. A replacement admission approved during the call stays
  unmarked, so a later sweep still handles it. Each admission carries a
  random 16-byte ID that tells replacements apart. The sweep skips an
  admission replaced before its call. LiveKit removes by identity only,
  so approval of a device waits with `ErrRemovalPending` while a
  removal call for it runs, from `Revoke` or the sweep. The request
  stays open, and staff approve it once the call ends.
- A `Revoke` whose room removal fails returns an error that matches
  `ErrRoomRemovalFailed` and wraps the cause. The admission stays
  revoked. Every other `Revoke` error means nothing was revoked. The
  HTTP layer answers 202 for it (`docs/contracts/event-api-v0.md`).
- `LookupAdmission` returns a device's current admission for an event
  under the service lock. A replacement hides the admission it
  replaced. The staff lookup route reads it.
- A failed expiry removal is recorded on the admission (`RemovalDue`).
  Like a failed revocation removal, it holds approval of the device
  back with `ErrRemovalPending` until a removal succeeds, even if the
  venue clock steps back before the admission end.
- A sweep also removes revoked devices, and devices with a due removal,
  whose room removal has not succeeded. It first handles a retry list of at most 128 devices, then
  continues from its cursor. A device stays on the retry list until its
  current admission is removed from the room, also when staff approve
  it again in between. A valid replacement keeps its place on the list
  until it ends or is revoked.
- When more page devices fail than the retry list can keep, the cursor
  holds back before the first one it could not keep, once. If that
  device overflows again on the next sweep, the cursor moves on, so
  persistent failures delay later admissions by at most one extra sweep.
- One sweep reads at most 256 admissions through
  `Store.AdmissionsAfter`, in up to two store reads when it wraps around
  to the start of the event. Its memory and work stay bounded however
  large the event grows. Each sweep starts after the previous page and
  wraps around, so admissions that keep failing cannot block later
  ones. A timeout ends the sweep at once, because the room service is
  then likely unreachable, and the next sweep continues after the last
  device attempted. Other failures skip only that device. The error
  reports a failure count and the first failure.
- `ExpirySweeper` waits 15 seconds after each sweep pass ends before the
  next starts, so a slow room service still gets a full rest. Removal at
  an admission end lags by at most one interval plus one pass. It
  sweeps every event whose end plus grace lies within 15 minutes of the
  latest possible venue time or later, and every event that still has
  devices on its retry list. Without usable venue time it sweeps
  nothing that pass. Errors go to an `OnError` callback that the server
  wires to its logger. A removal owed beyond the 15-minute linger that did not fit the
  retry list is not swept again.
- `cmd/eventsvc` starts the service and the sweeper with an in-memory
  store, logs sweep errors with `log/slog`, and stops on SIGINT or
  SIGTERM. Flags give the LiveKit URL and API key. The API secret comes
  from the file named by `-livekit-secret-file`, which only its owner
  may read. `-max-clock-offset` defaults to 5 seconds. The staff API
  creates events. Events live in memory and end with the process.
- Without `-venue-time-addr`, the process reports venue time as
  unsynchronized. Approval, token issuance and the sweep then refuse,
  and each sweep pass logs that venue time is not usable. `-dev-system-clock` treats the system clock
  as synchronized venue UTC for local testing only and logs a warning.
  It refuses to start unless the LiveKit URL is on a loopback host, so a
  dev process can never reach a venue's LiveKit.
- Room service calls use a room admin token scoped to one room with a
  60-second lifetime. LiveKit checks it against the controller system
  clock. Each call times out after 10 seconds whatever the caller's
  context allows. The room service URL must use https unless LiveKit
  runs on the controller's loopback interface. Removing an absent participant counts as success. Checked
  against LiveKit v1.13.11: an absent participant returns not found,
  and a wrong secret returns unauthenticated.
- Token issuance accepts only a usable venue estimate.
- Open in later increments: invitation enrollment with email codes,
  staff sign-in, persistent storage, and retention.

## Event service HTTP API (experimental configuration and findings)

- `docs/contracts/event-api-v0.md` is the approved contract. The
  listener API and the staff API exist in `eventsvc/internal/httpapi`.
- Request bodies hold at most 4096 bytes. Request headers hold at most
  8192 bytes. Go adds 4096 bytes of slack to the header limit.
- The header read timeout is 5 seconds. The read and write timeouts
  are 15 seconds each. Open requests get 5 seconds to finish at
  shutdown.
- A 429 response carries `Retry-After` with the length of its rate
  window, 60 seconds today.
- The listener serves HTTP/1.1 only. HTTP/2 stays off until a need
  appears.
- `-venue-ca-cert-file` names the venue authority certificate. The file
  holds one PEM block and nothing else, not even comments. The log line
  `venue authority loaded` holds the fingerprint for the join link.
- The startup check of the listener certificate uses the controller
  system clock. A controller with a wrong date refuses to start.
- The authority certificate may itself carry the signature of another
  authority. Dart 3.13.7 on Linux accepts such a certificate as the only
  trust anchor (checked 2026-12-31). iOS and Android still need a check.
- The startup check does not compare the listener certificate with the
  address in the join link. The process does not know that address.
- A process without the listener API holds no venue authority. Its
  admission service refuses every signed device call.
- `-listener-addr` starts the listener API. It needs
  `-livekit-public-url`, `-livekit-entrance-addr`, and `-venue-ca-cert-file`.
  `-listener-tls-cert-file` and
  `-listener-tls-key-file` turn on TLS 1.3. Only the owner may read
  the key file. Each TLS file holds at most 1 MiB.
- Plain HTTP works only when the bound address is loopback. The bound
  address decides, not the configured host name.
- The HTTP layer refuses a malformed body, a missing field, and a
  malformed event identifier before the admission core runs. Those
  refusals cost no rate budget. Each costs one bounded parse.
- The HTTP server's own error lines hold peer addresses. The process
  logs the fixed line `listener API connection error` in their place.
  The cause of a failed handshake therefore stays out of the log.
- A handler panic becomes an `internal` response. The log records the
  route pattern and the panic value without the peer address.
- `-staff-addr` starts the staff API over plain HTTP. The process
  refuses to start when the bound address is not loopback. The staff
  API performs no authentication until staff sign-in lands.
  `approver_id` stays an unverified operator label.
- The staff API draws each event identifier from 16 random bytes. An
  identifier collision would read as `invalid_argument`. The chance is
  negligible.
- A revocation keeps running when the staff client disconnects. The
  room call stays bounded by its own 10-second timeout.
- A revocation whose room removal failed answers 202. The log records
  the cause with the route pattern.
- The expiry sweep logs the event identifier with each failure. Event
  identifiers are now unguessable by design. Whether the controller
  log may hold them needs the same retention decision as device
  identifiers.

## LiveKit entrance (experimental configuration and findings)

- One device holds at most 8 open connections, all devices together 4096.
  A lost phone can leave a connection open until LiveKit closes it.
- The entrance gives LiveKit 5 seconds to accept a connection and 10 seconds
  to answer. A connection without an answer ends with the code `internal`.
- The entrance checks the signature of a token and not its times. LiveKit
  checks the times. The admission decides on access.
- `livekit_client` 2.13.2 sends the token in the `Authorization` header on
  phones. It uses the query string only in a browser.
- `-livekit-public-url` must name the entrance. The process does not compare
  the two, because it does not know its public name.
- An event service outage ends the signaling of every phone. LiveKit keeps
  sending audio for at least 50 seconds. The reaction of the app is open.
- A connection without any request delays the stop of the listener API and
  of the entrance by 5 seconds. The process then exits with an error. The Go
  server treats such a connection as active for 5 seconds.
- A phone can leave the room during its removal. LiveKit then answers
  `unavailable` after 3 seconds. The event service repeats the call once and
  finds the phone gone.
- The CI job `livekit-integration` revokes a phone in front of a real
  LiveKit server and tries its renewed token again.

## Room check (experimental configuration and findings)

- Each sweep makes one list call per event in the sweep. That includes
  events that have not started yet.
- One sweep makes at most 256 removal calls, those for ended admissions
  included. The next room check starts after the last identity it tried.
- The room check removes any participant except `gateway`. A recorder or a
  test client needs an exception first.
- An event stays in the sweep for 15 minutes after its last removal.
- Without usable venue time, the room check removes nobody.

## Listener app event client (experimental configuration and findings)

- `app/lib/join` holds the client. Each call opens a TLS connection of its
  own. That costs one handshake per approval check.
- A call ends after 15 seconds, the certificate download after 5 seconds.
  An answer holds at most 16384 bytes.
- The client refuses a duration above one day. It ignores a `Retry-After`
  above 99999 seconds.
- Any TLS failure of a later connection counts as a certificate failure.
  The app cannot tell a wrong phone date from a wrong server certificate.
- No test proves that the client ignores the trust store of the phone.
  Such a test needs a certificate from a public authority.
- The full join flow passed against the real event service in a local run
  on 2026-12-31. `openssl` stood in for the phone key. CI does not repeat
  that run.

## Join screens (experimental configuration and findings)

- The app does not store the venue certificate. Each join downloads it
  again. Trust rule 6 of the join link contract stays open until the app
  keeps a joined event across restarts.
- The join flow measures time with a Dart `Stopwatch`. That clock can stand
  still while the phone sleeps. The app may then show a code after the
  request expired. The event service still decides with its own clock.
- A rate limit without a usable `Retry-After` pauses the checks for
  60 seconds, the length of every rate window of the event service.
- A phone that already has access sends a new admission request when it
  opens the link again. The first check then succeeds without staff.
- A new join link replaces the current step without a question. It also ends
  a running program. A link that replaces another address locks the consent
  for one second.
- The Android activity keeps the launch mode `singleTop`. Whether a camera
  app opens a second copy of the app needs a check on a real phone.
- iOS asks for access to the local network at the first connection. A
  refusal looks like an unreachable venue. The message names the setting.
- The join flow with these screens passed against the real event service in
  a local run on 2026-12-31. `openssl` stood in for the phone key.

## Listening in the app (experimental configuration and findings)

- No automatic test plays audio. The native part of LiveKit runs on a phone
  only. A manual test must cover sound, the volume keys, headphones, a phone
  call, and another audio app.
- The app sets the audio session itself, because LiveKit mixes with other
  apps on iOS by default. LiveKit marks these settings as experimental.
  `app/analysis_options.yaml` allows that one warning by human decision
  (2026-12-31).
- The LiveKit client reaches a server only with a certificate from the venue
  authority. A test covers this with real TLS connections.
- After the end of a session, the app asks the event service for a challenge.
  The answer tells a revocation from a network fault.
- The app requests a new token every 5 minutes during a session. The answer
  also tells whether the access still holds. LiveKit renews its own copy of
  the token by itself.
- The LiveKit client gives up after about 45 seconds. The app then joins
  again with a new token. The first attempt starts at once. The waits grow
  to 30 seconds. Chance shortens each wait by up to half.
- The attempts end after 30 minutes by human decision (2027-01-01). The
  listener then taps "Play" again. Short returns do not extend this time. The
  limit also holds for a phone that slept. A tap on "Stop" or "Leave", the end
  of the access, and a lasting problem end the attempts earlier. The app does
  not join again after another device took over the access.
- No automatic test covers a long interruption on a real phone. A manual test
  must turn off the wireless network for more than one minute.
- Audio stops or continues in the background as the phone decides. The
  locked screen needs a later change.
- `gateway` is the only participant whose audio counts as the program.

## Device key on phones (experimental configuration and findings)

- CI builds the Kotlin code and never runs it. An iPhone and an Android
  phone need a manual test: first use, restart, locked screen, and removal
  of the app.
- The simulator tests cover the Swift code. The simulator of Xcode 26.5
  emulates the Secure Enclave.
- Android reads the security level at every use. A process that ends
  between creation and check therefore leaves no software key in use.
- Android reports no status number with the code `failed`.

## Calendar and scheduling

- Event scheduling gap and overlap rules for recurring local-time
  schedules.

## Hardware and deployment

- ESP32 board, audio ADC, and firmware capacity. The desk study in
  `docs/poc/esp32-desk-study.md` favors ESP32-P4 and proposes a bench
  test that needs board purchases. Hardware stays on hold by human
  decision (2026-11-14).
- Access point capacity and later deployment assumptions.
- Mobile and native build infrastructure: hosted macOS CI by human
  decision. The approved plan in `docs/design/native-ci-plan.md` starts
  with Phase A on standard runners and prebuilt WebRTC. The Phase B
  patched libwebrtc build host remains open.

## Documentation

- The source handoff named the product "Quiet Disco" in section 8. The
  committed `docs/bootstrap.md` normalizes that reference to Project
  Elysium by human decision.
- The handoff cites a temporal audit checklist with categories C1 to C26.
  The checklist text never arrived. Bootstrap section 8 serves as the full
  reference by human decision.
