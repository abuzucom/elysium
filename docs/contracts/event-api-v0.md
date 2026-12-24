# Event service HTTP API contract, version 0

Status: Draft for review, 2026-12-24. This draft carries no approval.
No code implements it yet. The open decisions below need an answer from
the active human before implementation starts (bootstrap sections 5
and 6).

## Purpose

The event service core in `eventsvc/internal/admission` implements
on-site staff approval and listening sessions (flows 2 and 3 of
`docs/design/event-flow-v0.md`). No process exposes it yet. This
contract defines the smallest HTTP surface that lets a listener phone
gain admission and join the event room.

The contract adds no behavior to the approved event flow. Each endpoint
maps to one existing service call. Invitation enrollment, staff sign-in,
persistent storage, and retention stay out of scope.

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
| Listener API | VLAN 10 | Admission request, challenge, token | TLS 1.3. Plain HTTP only on a loopback address |
| Staff API | See open decision 2 | Event creation, approval, revocation | See open decision 2 |

A route never appears on both listeners. The listener API exposes no
staff route, no debug route, and no event listing.

## Device keys and signatures

- A device key is an ECDSA P-256 key pair. `public_key` holds the PKIX
  DER encoding, at most 256 bytes.
- The device identifier is the lowercase hex SHA-256 digest of that
  encoding, 64 characters.
- A signature is an ASN.1 DER ECDSA signature over the SHA-256 digest of
  a message, at most 128 bytes.
- A message starts with an ASCII label and one zero byte. Each field
  follows as a 4-byte big-endian length and the field bytes.

| Purpose | Label | Fields in order |
| --- | --- | --- |
| Admission request | `elysium/admission-request/v0` | event identifier, public key |
| Challenge request | `elysium/challenge-request/v0` | event identifier, public key, nonce |
| Challenge answer | `elysium/session-challenge/v0` | event identifier, challenge |

An event identifier matches `^[A-Za-z0-9_-]{1,64}$`.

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

Status 200. Any attempt consumes the challenge, including a failed one.
The app requests a new challenge before each retry and each refresh.

The signed interval starts before the issue instant by the configured
clock offset bound. The app therefore schedules its refresh from
`refresh_after_s` alone. It never compares token claims with the phone
clock.

## Staff API

### Create an event

`POST /v0/events`

| Request field | Type | Rule |
| --- | --- | --- |
| `id` | string | Event identifier |
| `start` | instant | Scheduled start |
| `end` | instant | Scheduled end, after `start` |
| `grace_s` | integer | Optional. 0 to 21600. Default 14400 |

Status 201. The response repeats the stored event with the effective
`grace_s`. An existing identifier returns `event_exists`. The event
name, IANA zone, and list state from the event flow stay out of this
increment, because the core does not hold those fields yet.

### Approve an admission request

`POST /v0/events/{event_id}/admissions`

| Request field | Type | Rule |
| --- | --- | --- |
| `code` | string | Six digits from the listener phone |
| `approver_id` | string | See open decision 2. Matches `^[A-Za-z0-9_-]{1,64}$` |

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

### Revoke an admission

`POST /v0/events/{event_id}/admissions/{device_id}/revocation`

| Request field | Type | Rule |
| --- | --- | --- |
| `admission_id` | string | Identifier from the approval response |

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
| `no_admission` | 403 | The device holds no admission for the event. Status 404 on revocation |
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
| `event_exists` | 409 | An event with this identifier exists |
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

Two core changes follow from this contract. `AddEvent` needs a distinct
error for an existing identifier. It reports `invalid argument` today.
`Revoke` needs a distinct error for a failed room removal. The HTTP
layer then answers 202.

## Logging

- Access logs record the method, the route pattern, the status, the
  error code, and the duration.
- Logs never record tokens, challenges, nonces, signatures, public
  keys, confirmation codes, or request bodies.
- Logs record the route pattern, never the raw path. Untrusted text
  cannot inject log lines.
- Whether logs may record device identifiers and source addresses needs
  a retention decision. This draft records neither.

## Experimental configuration

These values carry no approval. `docs/backlog.md` gains each value
when the implementation lands.

- Body limit of 4096 bytes and header limit of 8192 bytes.
- Header read timeout of 5 seconds and request timeout of 15 seconds.
  The revocation route allows 15 seconds because one room service call
  may take 10.
- `Retry-After` of 60 seconds on 429 responses.

## Open decisions

Each item blocks implementation of the part it names.

1. **Listener transport trust.** Phones must verify the venue
   controller without WAN. LiveKit signaling needs the same answer.
   - Option A: a private venue certificate authority. The app pins its
     public key, delivered with the event invitation or a venue QR
     code. Works offline. Needs a pin delivery and rotation procedure.
   - Option B: a public certificate for a DNS name that resolves to the
     controller's private address. No pinning. Renewal needs WAN and a
     DNS challenge.
   - Recommendation: option A. It matches the pinned broadcaster
     certificates and keeps the venue independent of WAN.
2. **Staff API protection before staff sign-in exists.** The approved
   passkey and Argon2id sign-in is a later increment.
   - Option A: serve the staff API on a loopback address only. The
     technical operator calls it on the controller. `approver_id` is an
     operator-supplied label, recorded as unverified.
   - Option B: a static operator token from an owner-only file, sent as
     a bearer token over TLS on VLAN 40.
   - Option C: hold the staff API until staff sign-in lands.
   - Recommendation: option A. It adds no credential and exposes no
     staff route to any network.
3. **LiveKit URL discovery.** The token response does not tell the app
   where LiveKit listens. The existing `-livekit-url` flag names the
   room service address. That address may be loopback.
   - Option A: a new flag holds the listener-facing LiveKit URL. The
     token response returns it as `livekit_url`.
   - Option B: the app receives the URL with the event invitation.
   - Recommendation: option A. One venue setting then drives every
     phone.
4. **Event existence probing.** The challenge route answers
   `unknown_event` before any budget applies. A phone on VLAN 10 can
   test event identifiers without limit.
   - Option A: require unguessable event identifiers, for example 128
     random bits.
   - Option B: add a per-address request budget in the HTTP layer.
   - Recommendation: option A now. Option B needs new abuse limits and
     a design amendment.
5. **Admission lookup for revocation.** Staff need the `admission_id`
   from the approval response to revoke. No route returns it later. A
   lookup route needs a new read call in the core. This draft defers
   it.

## Dependencies

The implementation needs no new dependency. The Go standard library
provides the HTTP server, routing with path parameters, TLS 1.3, and
JSON.

## Compatibility plan

- Version 0 has no deployed client. Changes before approval need no
  migration.
- After approval, any change to a route, a field, a signed message, or
  an error code needs new approval (bootstrap section 5).
- Additive response fields and new error codes on new routes count as
  compatible. Everything else moves to a new path prefix.
- Each signed message label carries a version of its own. A label
  change is an incompatible change.
