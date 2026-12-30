# Venue time API contract, version 0

Status: Approved v0 by the active human on 2026-12-29 with the
resolved decisions below. No code implements it yet. Any change to the
route, a field, a client rule, or an error code requires new approval
(bootstrap section 5). Amendment A1, approved by the active human on
2026-12-29, adds client rules 9 and 10.

## Purpose

The approved design names a venue time service as the authority for
venue UTC (`docs/design/event-flow-v0.md`, D-010). The estimator in
`gateway/internal/venuetime` exists, but no program runs it and no
program can ask it.

This contract defines the interface between the venue time daemon and
its clients. The event service is the first client. The gateway follows
for the mapping of capture time to venue UTC (D-010).

The contract covers one route. It adds no behavior to the approved
event flow. The time sources behind the daemon are not part of this
interface. `docs/decisions.md` records the choices for them.

## Design rules

- JSON over HTTP. Response bodies use UTF-8 and
  `Content-Type: application/json`.
- Every path starts with `/v0`. An incompatible change needs a new
  prefix and new approval.
- The route takes no request body and no query string. The daemon
  answers either one with `invalid_argument`.
- Clients ignore unknown response fields. A new optional response field
  counts as a compatible change.
- Instants use RFC 3339 in UTC with the `Z` suffix and exactly nine
  fractional digits.
- Durations are whole nanoseconds in integer fields with an `_ns`
  suffix. No floating point. Every duration in this contract stays
  below 2^53 nanoseconds, so a JSON number holds it exactly.
- Every response carries `Cache-Control: no-store`.
- The daemon never reads the system clock for an answer. Venue UTC
  comes from the estimator and a monotonic clock.
- The daemon never sets the system clock. How the controller
  disciplines its system clock stays a deployment matter.

## Transport

| Property | Rule |
| --- | --- |
| Network | The services network (VLAN 30) |
| Protocol | HTTPS with TLS 1.3 only. The daemon refuses older versions |
| Daemon certificate | Issued by the private venue certificate authority |
| Client certificate | Required. The daemon verifies it against a configured client certificate authority and requires the client authentication key usage |
| Client checks | A client verifies the daemon certificate against the venue certificate authority and the host name in its configured address |
| Plain HTTP | None, not even on a loopback address |

A flag names the certificate authority file for client certificates.
A deployment may pass the venue certificate authority or a narrower
one. The daemon accepts every client certificate that chains to it and
carries the client authentication usage. It keeps no list of clients.

The daemon reads its private key from a file that only its owner may
read. Each client does the same for its own key.

## Estimate

### Read the estimate

`GET /v0/time`

Response 200:

```json
{
  "state": "synchronized",
  "utc": "2026-12-29T10:12:53.123456789Z",
  "uncertainty_ns": 2500000,
  "source": "ntp",
  "epoch": 3
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `state` | string | `synchronized`, `holdover`, or `unsynchronized` |
| `utc` | instant | The venue UTC estimate at the moment the daemon built the answer. Absent when `state` is `unsynchronized` |
| `uncertainty_ns` | integer | Bound on the error of `utc`. Absent when `state` is `unsynchronized` |
| `source` | string | `ntp`, `gps`, or `none`. The source of the latest reference. `none` before the first reference |
| `epoch` | integer | Number of the latest continuous timeline. Zero before the first reference ever. Otherwise 1 or more. The count continues across daemon restarts |

The daemon answers 200 in every state. `unsynchronized` is a valid
answer, not an error.

### Meaning of the fields

- **`synchronized`:** a reference younger than the fresh limit backs
  the estimate.
- **`holdover`:** the reference is older than the fresh limit and
  younger than the holdover limit. The uncertainty grows with the
  configured drift bound.
- **`unsynchronized`:** no reference exists, or the reference is older
  than the holdover limit. No venue UTC is usable.
- **Uncertainty:** true venue UTC lies within `utc` plus or minus
  `uncertainty_ns`. The bound holds when the agreeing time servers told
  the truth and the oscillator stayed within the drift bound.
- **Timeline:** `epoch` names one continuous timeline. It increments
  on a step beyond the step threshold and on a new reference after
  `unsynchronized`. A restarted daemon starts unsynchronized, so its
  first reference also starts a new epoch.

A client treats any change of `epoch` as a new timeline. An equal
epoch alone does not prove one timeline (client rule 9). Instants from
two timelines have no ordering guarantee. While `state` is
`unsynchronized`, `epoch` names the latest timeline that existed.

Venue time is not monotonic within an epoch (client rule 10).

### Epoch persistence

- The daemon keeps the epoch in a file. A flag names the file. Only
  the daemon's user may write it.
- The daemon stores a new epoch durably before any answer carries it.
  When the store fails, the daemon keeps reporting `unsynchronized`.
- At start, the daemon continues from the stored epoch.
- When the file is missing or unreadable at start, the daemon creates
  a new one, starts again at 1, and logs a warning. Epoch numbers can
  then repeat numbers that clients saw before the loss.
- The `venue_epoch` field of the PCM provenance contract takes this
  number unchanged.

## Client rules

These rules belong to the contract. A client that breaks them may
understate its uncertainty.

1. **Measure the round trip.** The client reads its monotonic clock
   immediately before it writes the request and again after it holds
   the complete response. The two readings are `t0` and `t1`.
2. **Place the answer.** The client assigns `utc` to the midpoint of
   `t0` and `t1`.
3. **Add the round trip.** The client adds half of `t1 - t0` to
   `uncertainty_ns`.
4. **Reuse the connection.** A client keeps one connection open, so the
   TLS handshake stays outside the measured round trip.
5. **Discard slow answers.** A client discards an answer whose round
   trip exceeds its configured maximum. It counts as a failed request.
6. **Carry forward within the maximum age.** A client may extrapolate
   its latest accepted answer with its own monotonic clock. It adds
   its own drift bound times the age of the answer to the uncertainty.
   It keeps the reported state and epoch.
7. **Expire old answers.** An answer older than the client's maximum
   age is no longer acceptable.
8. **Fail closed.** A client that holds no acceptable answer reports
   venue time as unsynchronized. It never falls back to the system
   clock.
9. **Check a repeated epoch (amendment A1).** After a new connection
   or an `unsynchronized` answer, a client continues its timeline only
   when the epoch matches and the new instant differs from its
   carried-forward estimate by no more than the sum of both
   uncertainties. For this check only, the client may carry its last
   accepted answer forward beyond the maximum age, with its drift
   bound added. A client that holds no earlier answer starts a new
   timeline.
10. **Limit jumps when mapping audio (amendment A1).** Within one
    epoch, `utc` can jump forward or back between two answers by up to
    the daemon's step threshold. Venue time is therefore not monotonic
    within an epoch. A client that maps audio sets its own jump limit.
    It compares each new answer with its carried-forward estimate and
    treats a larger difference as a new timeline. The API does not
    report the step threshold.

The age of an answer runs from the midpoint of its round trip.

Rule 9 exists because the epoch count starts again at 1 after a lost
epoch file. Rule 10 exists because the daemon keeps the epoch for
corrections up to its step threshold, 500 ms by default, while D-021
counts timing as unreliable at 100 ms of uncertainty.

## Errors

An error response holds one object, as in the event API.

```json
{"error": {"code": "not_found", "message": "No such route."}}
```

- `code` is stable and belongs to the contract.
- `message` is fixed English text for operators. It never echoes
  request data. Its wording may change.

| Code | Status | Meaning |
| --- | --- | --- |
| `invalid_argument` | 400 | The request carries a body or a query string |
| `not_found` | 404 | No such route |
| `method_not_allowed` | 405 | The route does not accept the method |
| `internal` | 500 | Unexpected failure. No detail |

A client without an accepted certificate receives no HTTP response.
The TLS handshake fails.

## Logging

- The daemon logs each change of state, source, and epoch, and each
  step with its size.
- The daemon writes no log line per request. Clients ask about once per
  second.
- A failed TLS handshake produces one fixed line without peer data.
- Logs never record certificate subjects, key material, or source
  addresses. Whether logs may record client identities needs a
  retention decision. Version 0 records none.
- Time server addresses come from flags and appear in the start line.

## Experimental configuration

These values carry no approval. `docs/backlog.md` gains each value
when the implementation lands.

Daemon:

- Poll interval of 64 seconds, fresh limit of 200 seconds, holdover
  limit of 1 hour, drift bound of 100 ppm, and step threshold of
  500 ms (decision of 2026-12-29).
- Header limit of 8192 bytes, header read timeout of 5 seconds, request
  timeout of 5 seconds, and idle connection timeout of 90 seconds.

Client:

- Request interval of 1 second and maximum round trip of 100 ms.
- Maximum age of 5 seconds and client drift bound of 100 ppm.
- Jump limit of a client that maps audio: open. The gateway increment
  sets the value. D-021 bounds it.

## Resolved decisions (2026-12-29)

The active human answered these questions on 2026-12-29.

| Topic | Decision |
| --- | --- |
| Location of the estimate | A separate venue time daemon holds the one estimate. Clients ask it over an API |
| First time source | A built-in NTP client on the Go standard library. GPS follows later |
| NTP trust | The daemon accepts a reference only when a minimum number of configured servers agree. A flag sets the minimum |
| Limits | Flags with experimental defaults: poll 64 s, fresh 200 s, holdover 1 hour, drift 100 ppm, step 500 ms |
| First client | The event service. The gateway mapping (D-010) follows as a separate increment |
| Transport | TLS on the services network |
| Module | A new Go module `venuetimed/`. The estimator moves there from `gateway/`. The sample mapper stays in the gateway |
| Authentication | Mutual TLS with the private venue certificate authority |
| Extrapolation | A client may carry an answer forward with its own monotonic clock up to a maximum age. It adds its own drift bound |
| Client authorization | Any certificate under the configured client certificate authority with the client authentication usage. No list of clients |
| Timeline identity across restarts | The daemon persists the epoch on disk and continues the count after a restart |
| Lost epoch file | The daemon creates a new file, starts again at 1, and logs a warning |

## Amendments

| Amendment | Approved | Change |
| --- | --- | --- |
| A1 | 2026-12-29 | Client rule 9: a client checks a repeated epoch number against its carried-forward estimate. Client rule 10: a client that maps audio limits jumps within one epoch. No route, field, or error code changes |

## Remaining open items

None of these blocks the first implementation increments on a loopback
test setup. Each needs an answer before a venue deployment.

- Issue, delivery, and rotation of the daemon certificate and of each
  client certificate. Certificate enrollment is open for every service.
- Protection and backup of the epoch file, and the operator procedure
  after its loss. A repeated epoch number can make two timelines look
  like one to a client or in stored data.
- The approved list of time servers for a venue. The bootstrap allows
  only individually approved public Stratum-1 servers.
- Network rules: the daemon needs NTP toward its servers, and clients
  need the daemon port on the services network.
- Operator alerts when venue time leaves `synchronized`. Version 0
  only logs.
- Log retention for client identities.
- A GPS adapter and RouterOS feasibility (bootstrap).
- Authenticated NTP (Network Time Security).

## Dependencies

The implementation needs no new third-party dependency. The Go
standard library provides the HTTP server, TLS 1.3 with client
certificates, JSON, and UDP for NTP.

## Compatibility plan

- Version 0 has no deployed client. No migration applies yet.
- Any change to a route, a field, a client rule, or an error code needs
  new approval (bootstrap section 5).
- Additive response fields count as compatible. Everything else moves
  to a new path prefix.
- The move of the estimator out of `gateway/` changes no public
  interface. No code imports the package today.
