# Private event, admission, and session flow, version 0

Status: Approved v0 by the active human on 2026-11-14 with the resolved
decisions below. Any change to these invitation and authorization
contracts requires new approval (bootstrap section 5). Amendment A1
(2026-11-18) changes the challenge request in flow 3 and the abuse
limits. Its pull request merged on 2026-11-18. Amendment A2
(2026-11-18) shortens the listener token lifetime to 10 minutes. Its
pull request merged on 2026-11-26. Both amendments are in effect.
Amendment A3, approved by the active human on 2026-12-31, binds every
device signature in flows 2 and 3 to the venue. The event service
implements it. Amendment A4, approved by the active human on
2026-12-31, corrects the token rules on revoked access. The event service
implements it.

## Purpose

Gate 5 needs the smallest private event path that lets an invited
listener hear the live stream end to end. This document proposes the
entities, flows, tokens, and offline behavior for that path. Long-term
cloud planning and full event UX stay out of scope.

## Constraints from the approved baseline

- Events are invite-only and non-social. No public discovery or ticket
  sales.
- Admission comes from a verified invited email or a local staff
  approval. A device-bound on-site request may show a six-digit
  confirmation identifier for staff matching. That number is not a
  secret.
- Sessions are event-bound and device-bound. Listener tokens are signed
  and short-lived, with proof of possession where required.
- Network admission (for example a Wi-Fi QR code) never grants stream
  access by itself.
- Venue-local listening and basic event operations work without WAN.
- Phone wall time never decides token expiry or entry eligibility.
- Logs, fixtures, and artifacts hold no credentials or personal data.

## Components

| Component | Location | Role |
| --- | --- | --- |
| Event service | Venue controller, VLAN 30 | Events, invitations, admissions, devices, listener tokens |
| VenueTimeService | Venue controller, VLAN 30 | Authoritative venue UTC for every expiry decision |
| LiveKit | Venue controller, VLAN 30 | Media fanout. Accepts only tokens the event service signs |
| Staff console | Staff phone or laptop | Admission approval and event operations |
| Listener app | Attendee phone, VLAN 10 | Enrollment, admission request, listening |
| Cloud planning | Optional, WAN | Event planning and invitation delivery. Syncs when WAN returns |

## Entities

| Entity | Key fields | Notes |
| --- | --- | --- |
| Event | id, name, IANA zone, start and end as UTC instants, list state (Upcoming, Past, Hidden) | The organizer controls list state. Recurrence stays out of v0 |
| Invitation | id, event id, email digest, status | Holds a salted SHA-256 digest of the normalized email for matching. Delivery details stay in the planning system |
| Device | id, public key, platform | The phone generates the key pair in hardware-backed storage. The private key never leaves the device |
| Admission | id, event id, device id, method (invitation or staff approval), approver id, approved at (venue UTC), valid until (venue UTC) | Binds one device to one event |
| Staff account | id, roles | Roles: organizer, venue administrator, event manager, admissions staff, technical operator |

## Flows

### 1. Invitation enrollment (before or at the event)

1. The listener app generates a device key pair.
2. The listener enters the invited email. The event service sends a
   one-time code to that address while WAN is available.
3. The app submits the code and the device public key, signed with the
   device key.
4. The event service verifies the code, matches the invitation, and
   creates an Admission with method "invitation".

### 2. On-site staff approval (works without WAN)

1. The listener app generates a device key pair if none exists.
2. The app sends an admission request with the device public key, signed
   with the device key. The signature also covers the digest of the venue
   authority certificate that the app trusts (amendment A3). The event
   service returns a six-digit confirmation identifier unique among open
   requests for the event.
3. The listener shows the identifier to admissions staff.
4. Staff find the request by identifier in the staff console, check the
   listener in person, and approve it.
5. The event service creates an Admission with method "staff approval"
   and records the approver.

The identifier only matches a request to a person. Approval comes from
an authenticated staff account. A guessed identifier gains nothing
without staff approval.

### 3. Listening session

1. The app requests a challenge from the event service. The request
   carries the event, the device public key, and a fresh random nonce,
   signed with the device key (amendment A1). This signature and the one
   in step 2 also cover the digest of the venue authority certificate
   that the app trusts (amendment A3). Only a device with a valid,
   unrevoked Admission for the event receives a challenge.
2. The app signs the challenge with the device key.
3. The event service verifies the signature, finds a valid Admission for
   the event, and reads venue UTC from VenueTimeService.
4. The event service returns a LiveKit token: room equals the event,
   identity equals the device id, subscribe only, no publish, no data
   publish, short expiry.
5. The app joins LiveKit and refreshes the token by repeating steps 1 to
   4 before expiry.

## Token rules

- The event service signs LiveKit tokens with a key that stays on the
  venue controller.
- Expiry comes from venue UTC. The phone clock plays no part.
- A token grants one event room and subscription only.
- Revoking an Admission stops refresh. The existing token expires on its
  own. Removing the participant from the room ends access at once.
- Shortening the token lifetime after deployment requires rotating the
  LiveKit API secret at the cutover. Tokens issued under the longer
  lifetime keep their original expiry, and only a new secret invalidates
  them. Amendment A2 needs no rotation, because no deployment has issued
  tokens before it.

## Offline behavior

- The venue controller holds events, invitations, admissions, and the
  token signing key. Listening, staff approval, and refresh work without
  WAN.
- Email enrollment needs WAN for code delivery. Already enrolled devices
  keep working offline.
- Changes made offline sync to cloud planning when WAN returns. The
  venue copy wins for admissions made at the venue.

## Abuse limits

- Each source address may send at most 10 admission requests per minute.
- Challenge quotas bind to the admitted device, not to the source
  address. Devices sharing an address cannot spend each other's quota
  with valid requests (amendment A1).
- A small per-address budget counts only failed challenge requests. It
  bounds signature verification work per address. A sender flooding
  invalid requests can still exhaust the budget of a shared address.
  Per-client addressing and client isolation on VLAN 10 remove that
  residual risk.
- A challenge request nonce is single use within the quota window.
- Open requests expire after 60 minutes.
- A device holds at most one open request per event.
- The listener network (VLAN 10) reaches only the event API, time
  services, and encrypted LiveKit services.

## Resolved decisions (2026-11-14)

| Topic | Decision |
| --- | --- |
| Listener token | 10-minute lifetime. The app refreshes after 5 minutes (amendment A2, replacing 60 and 30 minutes). A shared or leaked token stays usable for at most 10 minutes. Removing the participant from the room ends access at once |
| Admission validity | Scheduled event end plus a grace period. Grace defaults to 4 hours with a 6-hour maximum. The organizer or event manager sets it per event |
| Venue time unsynchronized | During holdover, tokens keep issuing with lifetimes shortened by the current uncertainty. With 10-minute tokens, holdover uncertainty above 9 minutes refuses tokens. Once unsynchronized, new tokens are refused and the technical operator receives an alert |
| Email verification | One-time code by email, entered in the app |
| Devices per invitation | One device per invitation. The device replacement procedure stays open |
| Staff sign-in | Passkeys where supported, with an Argon2id password fallback. All accounts stay local to the venue controller |
| Retention | The organizer sets retention per event for invitation digests and admission records. Default 7 days after the event, maximum 30 days |
| Admission requests | Open requests expire after 60 minutes. At most 10 requests per minute per source address |

## Amendment A4: enforcement of revoked access

Status: Approved by the active human on 2026-12-31. The event service
implements it.

### Finding

The token rules say that a revoked phone loses access after at most
10 minutes. That is wrong. The LiveKit server v1.13.11 signs a new
10-minute token for every participant. It sends one at the join and one
every 5 minutes. LiveKit keeps no list of removed participants, and the
event service removes a phone only once.

A phone with a modified app can therefore join again with a renewed token.
Each join brings the next token. Such a phone stays in the room without an
end, also after the event. A test against a local server on 2026-12-31
confirmed it. The removed client was back in the room within 10 ms.

Only a phone that staff approved before can do this. The unmodified app
stops after a removal.

A repeated removal alone does not solve the problem. A client that returns
within milliseconds would miss only short parts of the program.

### Rule 1: guarded entrance

Phones reach the LiveKit signaling only through the event service. This part
of the event service is the entrance.

- The entrance has a listener of its own, reachable from VLAN 10. It uses
  TLS 1.3 with the certificate of the listener API. `livekit_url` in the
  token response names it.
- It forwards two routes to the LiveKit server: `GET /rtc` with its
  WebSocket and `GET /rtc/validate`. It refuses every other route, such as
  the room service API.
- It reads the token from the `Authorization` header only. It refuses a
  token in the query string.
- It checks each request in this order: the token signature, the event in
  the token, the device in the token, and the admission of that device. The
  admission test is the one of the token route. LiveKit still checks the
  expiry of the token.
- It refuses a broken token with status 401 and a device without a valid
  admission with status 403. A refused request never reaches LiveKit.
- Without usable venue time, it refuses new connections, like the token
  route. Open connections stay.
- It limits open connections per device and in total. Both limits are
  experimental values.
- It never logs a token, a header, or a query string.

The LiveKit signaling port accepts connections from the controller only. The
gateway and the event service run there. The media ports stay reachable from
VLAN 10. Media needs a session that only the signaling can open.

The LiveKit setting `bind_addresses` with a loopback address does this. In a
local test on 2026-12-31, it closed the signaling port only. The media ports
still listened on the other addresses.

### Rule 2: end of a session

A revocation first blocks the entrance for the device. It then closes the
open signaling connections of the device and removes the participant from
the room. The order leaves no gap for a new connection.

The end of an admission has the same effect at the next pass of the expiry
sweep.

### Rule 3: room check

A connection can pass the entrance just before a revocation and reach the
room just after the removal. The expiry sweep covers this case and any
mistake in the entrance.

- A pass runs every 15 seconds. It lists the participants of every event room
  in the sweep.
- It removes every participant without a valid admission, except the
  gateway with the identity `gateway`.
- It checks the admission again right before each removal. A phone that
  staff approved in the meantime stays.
- An event stays in the sweep until 15 minutes after its end plus grace or
  after the last removal, whichever is later. The time exceeds the lifetime
  of a renewed token.
- One pass keeps the existing bound on room service calls. The next pass
  continues with the rest.

### Corrected token rules

- A revocation ends access within seconds. A renewed token gives no access,
  because the entrance checks the admission at every connection.
- When the removal fails, the session can last until the next successful
  pass of the sweep.
- A leaked token stays usable while the admission of its device is valid.
  LiveKit keeps one session per device, so the leaked token displaces the
  phone. The former limit of 10 minutes never held.

### Effects

- The app needs no change in its protocol. Only the address in
  `livekit_url` differs.
- An unavailable event service blocks new connections. Running sessions
  lose their signaling, and the app connects again later. Today such an
  outage only blocks new tokens.
- The Go standard library provides the forwarding. No new dependency is
  necessary.

### Measured on 2026-12-31

A local chain of test source, gateway, and LiveKit v1.13.11 showed:

- After a removal, LiveKit stops the audio at once. A phone that ignores the
  message of LiveKit hears nothing more.
- After the loss of the signaling connection alone, LiveKit sends audio for
  at least 50 more seconds. A revocation therefore needs the removal.

### Not verified

- What the app does when its signaling connection breaks. The Go client of
  LiveKit stops the audio at once.

### Alternatives

- Webhooks: LiveKit can report each join. A removal within milliseconds
  still leaves a race, and lost reports need the room check anyway.
- A room check alone: it leaves the gap that the finding describes.
- A changed LiveKit server: it would add a patch to maintain.
