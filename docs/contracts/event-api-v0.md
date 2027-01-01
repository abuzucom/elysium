# Event service HTTP API contract, version 0

Status: Approved v0 by the active human on 2026-12-24 with the resolved
decisions below. The event service implements that text. Any change to a
route, a field, a signed message, or an error code requires new approval
(bootstrap section 5). Amendment A1, approved by the active human on
2026-12-31, adds the venue certificate route and binds the signatures to
the venue. The event service implements it. The app holds a client for it.
Amendment A2, approved by the active human on 2026-12-31, adds the guarded
LiveKit entrance. The event service implements it.

## Purpose

The event service core in `eventsvc/internal/admission` implements
on-site staff approval and listening sessions (flows 2 and 3 of
`docs/design/event-flow-v0.md`). No process exposes it yet. This
contract defines the smallest HTTP surface that lets a listener phone
gain admission and join the event room.

The contract adds no behavior to the approved event flow. Each endpoint
maps to one service call. The lookup route needs one new read call.
Invitation enrollment, staff sign-in, persistent storage, and retention
stay out of scope.

## Design rules

- JSON over HTTP. Request and response bodies use UTF-8 and
  `Content-Type: application/json`.
- Every path starts with `/v0`. An incompatible change needs a new
  prefix and new approval.
- A request body holds one JSON object of at most 4096 bytes. The
  service rejects unknown fields and trailing data.
- Clients ignore unknown response fields. A new optional response field
  counts as a compatible change.
- Binary values travel as base64url without padding (RFC 4648
  section 5).
- Instants use RFC 3339 in UTC with the `Z` suffix. The service rejects
  any other offset and any zone-less value.
- Durations are whole seconds in integer fields with an `_s` suffix. No
  floating point.
- Listener responses carry durations only, never absolute deadlines. A
  phone measures each duration on a monotonic clock. Phone wall time
  plays no part.
- Every response carries `Cache-Control: no-store`.
- The path names the event. Bodies never repeat it. The device
  signature covers the event identifier from the path.
- The service reads the source address from the TCP connection. It
  ignores forwarding headers. No reverse proxy sits in front of it in
  version 0.

## Listeners

The process serves two listeners with separate route sets.

| Listener | Reachable from | Routes | Transport |
| --- | --- | --- | --- |
| Listener API | VLAN 10 | Admission request, challenge, token | TLS 1.3 with a certificate from the private venue certificate authority. Plain HTTP only on a loopback address |
| Staff API | The controller itself | Event creation, approval, lookup, revocation | Plain HTTP on a loopback address |

A route never appears on both listeners. The listener API exposes no
staff route, no debug route, and no event listing.

The process refuses to start when the staff listen address is not a
loopback address. The rule holds until the approved staff sign-in
lands. No staff route reaches any network before then.

## Device keys and signatures

- A device key is an ECDSA P-256 key pair. `public_key` holds the PKIX
  DER encoding, at most 256 bytes.
- The device identifier is the lowercase hex SHA-256 digest of that
  encoding, 64 characters.
- A signature is an ASN.1 DER ECDSA signature over the SHA-256 digest of
  a message, at most 128 bytes.
- A message starts with an ASCII label and one zero byte. Each field
  follows as a 4-byte big-endian length and the field bytes.

Amendment A1 replaces the messages in this table.

| Purpose | Label | Fields in order |
| --- | --- | --- |
| Admission request | `elysium/admission-request/v0` | event identifier, public key |
| Challenge request | `elysium/challenge-request/v0` | event identifier, public key, nonce |
| Challenge answer | `elysium/session-challenge/v0` | event identifier, challenge |

An event identifier holds 32 lowercase hex characters. The service
draws it from 16 random bytes at event creation. A guess therefore
finds no event. A path with an identifier of any other shape returns
`invalid_argument`.

## Listener API

### Request admission

`POST /v0/events/{event_id}/admission-requests`

| Request field | Type | Rule |
| --- | --- | --- |
| `public_key` | base64url | Device public key |
| `signature` | base64url | Signature over the admission request message |

| Response field | Type | Meaning |
| --- | --- | --- |
| `device_id` | string | Device identifier |
| `code` | string | Six-digit confirmation identifier. Not a secret |
| `expires_in_s` | integer | Remaining request lifetime, at most 3600 |

Status 200. A device with an open request for the event receives that
request again with the same code. The repeat still counts toward the
source address limit of 10 requests per minute.

### Request a challenge

`POST /v0/events/{event_id}/challenges`

| Request field | Type | Rule |
| --- | --- | --- |
| `public_key` | base64url | Device public key |
| `nonce` | base64url | Exactly 16 fresh random bytes |
| `signature` | base64url | Signature over the challenge request message |

| Response field | Type | Meaning |
| --- | --- | --- |
| `challenge` | base64url | 32 random bytes, single use |
| `expires_in_s` | integer | Challenge lifetime, 60 |

Status 200. Only a device with an unrevoked admission for the event
receives a challenge. A nonce works once per device within 60 seconds.

### Request a listener token

`POST /v0/events/{event_id}/tokens`

| Request field | Type | Rule |
| --- | --- | --- |
| `public_key` | base64url | Device public key |
| `challenge` | base64url | Challenge from the previous call |
| `signature` | base64url | Signature over the challenge answer message |

| Response field | Type | Meaning |
| --- | --- | --- |
| `token` | string | LiveKit access token. Subscribe only |
| `room` | string | LiveKit room name. Equals the event identifier |
| `identity` | string | LiveKit identity. Equals the device identifier |
| `valid_for_s` | integer | Length of the signed validity interval |
| `refresh_after_s` | integer | Delay before the app refreshes |
| `livekit_url` | string | Listener-facing LiveKit URL from venue configuration |

Status 200. Any attempt consumes the challenge, including a failed one.
The app requests a new challenge before each retry and each refresh.

The signed interval starts before the issue instant by the configured
clock offset bound. The app therefore schedules its refresh from
`refresh_after_s` alone. It never compares token claims with the phone
clock.

`livekit_url` comes from a new flag, proposed as
`-livekit-public-url`. It uses the `wss` scheme. Plain `ws` works only
on a loopback host. The existing `-livekit-url` flag keeps naming the
room service address.

## Staff API

### Create an event

`POST /v0/events`

| Request field | Type | Rule |
| --- | --- | --- |
| `start` | instant | Scheduled start |
| `end` | instant | Scheduled end, after `start` |
| `grace_s` | integer | Optional. 0 to 21600. Default 14400 |

Status 201. The response holds the new `id`, `start`, `end`, and the
effective `grace_s`. The service draws the identifier. A request
cannot choose it. The event name, IANA zone, and list state from the
event flow stay out of this increment, because the core does not hold
those fields yet.

### Approve an admission request

`POST /v0/events/{event_id}/admissions`

| Request field | Type | Rule |
| --- | --- | --- |
| `code` | string | Six digits from the listener phone |
| `approver_id` | string | Operator-supplied label, recorded as unverified. Matches `^[A-Za-z0-9_-]{1,64}$` |

| Response field | Type | Meaning |
| --- | --- | --- |
| `admission_id` | string | 32 hex characters. Names this admission among replacements |
| `device_id` | string | Admitted device |
| `method` | string | `staff_approval` |
| `approver_id` | string | Recorded approver |
| `approved_at` | instant | Venue UTC at approval |
| `valid_until` | instant | Venue UTC. Event end plus grace |

Status 201. Approval consumes the request. A second call with the same
code returns `request_not_found`.

### Look up an admission

`GET /v0/events/{event_id}/admissions/{device_id}`

The request has no body.

| Response field | Type | Meaning |
| --- | --- | --- |
| `admission_id` | string | Current admission of the device for the event |
| `device_id` | string | Admitted device |
| `method` | string | `staff_approval` or `invitation` |
| `approver_id` | string | Recorded approver |
| `approved_at` | instant | Venue UTC at approval |
| `valid_until` | instant | Venue UTC. Event end plus grace |
| `revoked` | boolean | Whether a revocation ended the admission |
| `room_removed` | boolean | Whether LiveKit removed the participant after the admission ended |
| `removal_due` | boolean | Whether a failed expiry removal still waits for a retry |

Status 200. A device without an admission for the event returns
`no_admission` with status 404. The device identifier comes from the
approval response or from the listener phone.

### Revoke an admission

`POST /v0/events/{event_id}/admissions/{device_id}/revocation`

| Request field | Type | Rule |
| --- | --- | --- |
| `admission_id` | string | Identifier from the approval or lookup response |

| Response field | Type | Meaning |
| --- | --- | --- |
| `revoked` | boolean | Always true in a success response |
| `room_removed` | boolean | Whether LiveKit removed the participant |

Status 200 when the room removal succeeded. Status 202 when the
revocation took effect and the room removal failed. The expiry sweep
retries that removal. Until it succeeds, the listener may keep the
current session for at most one token lifetime. A repeated call with
the same `admission_id` is safe and retries the removal.

## Errors

An error response holds one object.

```json
{"error": {"code": "rate_limited", "message": "Too many requests."}}
```

- `code` is stable and belongs to the contract. Clients branch on
  `code`, never on the status alone.
- `message` is fixed English text for operators. It never echoes
  request data. Its wording may change.

| Code | Status | Meaning |
| --- | --- | --- |
| `invalid_argument` | 400 | Malformed body, field, identifier, key, nonce, or instant |
| `bad_signature` | 403 | The device signature does not verify |
| `no_admission` | 403 | The device holds no admission for the event. Status 404 on the staff API |
| `revoked` | 403 | The admission was revoked |
| `admission_expired` | 403 | The admission window has ended |
| `challenge_invalid` | 403 | The challenge is unknown, used, or expired |
| `unknown_event` | 404 | No such event |
| `request_not_found` | 404 | No open request matches the code |
| `not_found` | 404 | No such route |
| `method_not_allowed` | 405 | The route does not accept the method |
| `challenge_replayed` | 409 | The device already used the nonce |
| `removal_pending` | 409 | A room removal for the device is still owed |
| `admission_changed` | 409 | The admission was replaced since it was selected |
| `body_too_large` | 413 | The body exceeds 4096 bytes |
| `unsupported_media_type` | 415 | The content type is not JSON |
| `rate_limited` | 429 | Too many admission requests from this address |
| `challenge_rate_limited` | 429 | Too many challenges for this device |
| `challenge_failures` | 429 | Too many failed challenge requests from this address |
| `internal` | 500 | Unexpected failure. No detail |
| `too_many_open_requests` | 503 | The event holds the maximum of open requests |
| `too_many_challenges` | 503 | The challenge pool is full |
| `code_space_exhausted` | 503 | No unique confirmation code was available |
| `venue_time_unavailable` | 503 | Venue time is not usable for this decision |
| `clock_offset` | 503 | The controller system clock is too far from venue UTC |

Each 429 response carries `Retry-After: 60`, the length of every rate
window. The value is an upper bound.

On the listener API, only a holder of the device key learns
`no_admission`, `revoked`, and `admission_expired`. The service
verifies the signature before it reads the admission.

Two core changes follow from this contract. `Revoke` needs a distinct
error for a failed room removal. The HTTP layer then answers 202. The
lookup route needs a read call that returns one admission under the
service lock.

## Logging

- Access logs record the method, the route pattern, the status, the
  error code, and the duration.
- Logs never record tokens, challenges, nonces, signatures, public
  keys, confirmation codes, or request bodies.
- Logs record the route pattern, never the raw path. Untrusted text
  cannot inject log lines.
- Whether logs may record device identifiers and source addresses needs
  a retention decision. Version 0 records neither.

## Experimental configuration

These values carry no approval. `docs/backlog.md` gains each value
when the implementation lands.

- Body limit of 4096 bytes and header limit of 8192 bytes.
- Header read timeout of 5 seconds and request timeout of 15 seconds.
  The revocation route allows 15 seconds because one room service call
  may take 10.
- `Retry-After` of 60 seconds on 429 responses.

## Resolved decisions (2026-12-24)

The active human answered these questions on 2026-12-24.

| Topic | Decision |
| --- | --- |
| Listener transport trust | A private venue certificate authority issues the listener API certificate. The app pins the authority's public key. LiveKit signaling uses the same authority |
| Staff API protection | Loopback only until staff sign-in lands. `approver_id` stays an unverified operator label |
| LiveKit URL discovery | A new flag holds the listener-facing LiveKit URL. The token response returns it as `livekit_url` |
| Event existence probing | Event identifiers carry 128 random bits. The service draws each identifier |
| Admission lookup | Version 0 includes a staff lookup route for one event and device |

## Remaining open items

None of these blocks the first implementation increment on a loopback
test setup. Each needs an answer before a venue deployment.

- Pin delivery, rotation, and key custody for the venue certificate
  authority.
- Delivery of the event identifier and the listener API address to the
  phone, for example in the invitation or a venue QR code.
- Log retention for device identifiers and source addresses.
- Replacement of the loopback rule once staff sign-in lands.

## Dependencies

The implementation needs no new dependency. The Go standard library
provides the HTTP server, routing with path parameters, TLS 1.3, and
JSON.

## Compatibility plan

- Version 0 has no deployed client. No migration applies yet.
- Any change to a route, a field, a signed message, or an error code
  needs new approval (bootstrap section 5).
- Additive response fields and new error codes on new routes count as
  compatible. Everything else moves to a new path prefix.
- Each signed message label carries a version of its own. A label
  change is an incompatible change.

## Amendment A1: venue certificate route and bound signatures

Status: Approved by the active human on 2026-12-31.

The join link (`docs/contracts/join-link-v0.md`) carries the fingerprint of
the venue authority certificate. The app needs a place to download that
certificate. A phone must also sign for one venue only. This amendment adds
one route to the listener API and changes the three signed messages. No
JSON field and no error code changes. It also replaces one resolved
decision: the app no longer pins the public key of the authority. It
checks the digest of the whole certificate.

### Venue certificate route

`GET /v0/venue-ca`

The request has no body and no query string.

| Response field | Type | Meaning |
| --- | --- | --- |
| `certificate` | base64url | DER encoding of the venue authority certificate, at most 4096 bytes |

Status 200. The certificate is public. The route needs no signature.

Rules for the event service:

- A new flag, proposed as `-venue-ca-cert-file`, names a PEM file with
  exactly one certificate authority certificate. The process refuses to
  start with any other content, such as a server certificate or a chain.
- The listener API always requires the flag, also over plain HTTP on a
  loopback address. The process refuses to start without it.
- With TLS, the process refuses to start when its own listener certificate
  does not verify against that authority. A wrong file would otherwise lock
  out every phone.
- The process logs the fingerprint alone at startup, in the base64url form
  of the link field `f`. Staff tools combine it with the event identifier
  and the listener API address to build the join link.

The route reads no request data and does no cryptographic work per call.
It has no rate limit of its own. A flood of calls still uses connections of
the listener API, like a flood of calls to any other route. The timeouts of
the listener API bound each call.

### Bound signatures

The signed messages of version 0 name the event, but not the venue. A server
between phone and event service could pass them on and receive a listener
token (`docs/contracts/join-link-v0.md`). Each message gains the authority
digest: the 32 raw bytes of the SHA-256 digest of the DER encoding of the
venue authority certificate.

| Purpose | Label | Fields in order |
| --- | --- | --- |
| Admission request | `elysium/admission-request/v1` | event identifier, authority digest, public key |
| Challenge request | `elysium/challenge-request/v1` | event identifier, authority digest, public key, nonce |
| Challenge answer | `elysium/session-challenge/v1` | event identifier, authority digest, challenge |

- The app builds and signs all three messages. It uses the digest of the
  certificate that it trusts.
- To verify a signature, the event service rebuilds the same message with
  the digest of its own `-venue-ca-cert-file`. It never reads the digest
  from a request.
- A signature for another authority or with a `v0` label fails as
  `bad_signature`. The service accepts no `v0` label.
- The path prefix stays `/v0`. An incompatible change normally needs a new
  prefix. This change keeps it, because no deployed client exists.

Amendment A3 of `docs/design/event-flow-v0.md` holds the matching change for
flows 2 and 3.

## Amendment A2: guarded LiveKit entrance

Status: Approved by the active human on 2026-12-31. The event service
implements it.

Amendment A4 of `docs/design/event-flow-v0.md` holds the reasons and the
rules. This amendment changes the interface of the event service.

### Third listener

| Listener | Reachable from | Routes | Transport |
| --- | --- | --- | --- |
| LiveKit entrance | VLAN 10 | `GET /rtc`, `GET /rtc/validate` | TLS 1.3 with the certificate of the listener API. Plain HTTP only on a loopback address |

- A new flag, `-livekit-entrance-addr`, starts the entrance. The
  listener API requires it. The process refuses to start with the listener
  API alone.
- The entrance forwards to the server that `-livekit-url` names.
- `livekit_url` in the token response names the entrance. Its flag
  `-livekit-public-url` keeps its form.

### Refusals

The app never reads the body of a refusal, because the LiveKit package makes
the call. The body still has the error object of this contract.

| Status | `code` | Case |
| --- | --- | --- |
| 401 | `bad_token` | Missing or broken token, or a token in the query string |
| 403 | `no_admission` | No admission of this device for the event |
| 403 | `revoked` | Staff revoked the admission |
| 403 | `admission_expired` | The admission ended |
| 404 | `not_found` | Any other route |
| 429 | `too_many_connections` | A connection limit is full |
| 503 | `venue_time_unavailable` | No usable venue time |

`bad_token` and `too_many_connections` are new codes. No other route returns
them. After any refusal, the app asks for a challenge. That answer tells
whether the app stops or tries again.

### Revocation response

The fields stay. The text on status 202 changes: the removal failed, and the
entrance already refuses the device. The listener may keep the current
session until the next successful pass of the sweep, not for one token
lifetime.
