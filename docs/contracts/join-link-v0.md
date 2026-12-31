# Join link contract, version 0

Status: Draft for approval. No code implements it yet. After approval,
any change to the form, a field, or an app rule requires new approval
(bootstrap section 5).

## Purpose

A listener phone needs three facts before it can ask for admission: the
event, the address of the event service, and the certificate authority to
trust. The venue shows them as a QR code. This contract defines the link
in that code and the rules for the app that reads it.

The link grants nothing. Staff approval still decides every admission
(flow 2 of `docs/design/event-flow-v0.md`).

## Form

```text
elysium://join?v=0&e=<event>&a=<address>&f=<fingerprint>
```

| Field | Form | Meaning |
| --- | --- | --- |
| `v` | `0` | Version of this contract |
| `e` | 32 lowercase hex characters | Event identifier from the event service |
| `a` | `host:port`, at most 261 characters | Address of the listener API |
| `f` | 43 characters, base64url without padding | SHA-256 digest of the DER encoding of the venue authority certificate |

- The link holds only ASCII characters. It has at most 512 characters.
- `host` is a DNS name of at most 255 characters or an IPv4 address.
  Version 0 has no IPv6 form.
- `port` is a decimal number from 1 to 65535. The link always names it.
- The certificate of the listener API must name `host`.

## Reading rules

The app refuses a link in each of these cases. It shows one message for a
broken link and another one for an unknown version.

- The scheme is not `elysium`, or the action is not `join`.
- A field is missing, appears twice, or has another form.
- The link holds an unknown field, a user name, a path, or a fragment.
- `v` is a number other than 0. The message asks for an app update.

The app treats the link as untrusted input. It shows the address and asks
the listener before it connects. It never logs the link.

## Trust rules

1. The app opens a TLS connection to `a` without a certificate check. It
   uses that connection for one call only: the venue certificate route of
   the event API contract (proposed amendment A1).
2. That call carries no device key, no signature, and no event identifier.
3. The app reads at most 8192 bytes of the response within 5 seconds.
4. The app computes the SHA-256 digest of the received certificate. A
   digest other than `f` ends the attempt. The app offers no way around
   the check.
5. The app closes the connection. Every later connection trusts only that
   certificate. The rule covers the event service and LiveKit. The trust
   store of the phone plays no part.
6. The app keeps the certificate together with the event. A later start
   skips the download when the digest still matches the link.

The certificate dates get their check against the phone clock, because the
TLS library of the app offers no other clock. A phone with a wrong date
cannot connect. The app names the wrong date as a possible cause. Token
expiry and admission still use venue time only.

## Waiting for approval

- After the admission request, the app asks for a challenge every
  15 seconds. The answer `no_admission` means that the listener still
  waits.
- A "Check now" button starts one extra check. It stays disabled for
  5 seconds after each check.
- A 429 answer stops all checks for the time in `Retry-After`.
- The waiting ends with `expires_in_s` of the admission request. The app
  then offers a new request.
- The app checks only while it is visible.

Each early check counts as a failed challenge request. The event service
allows 10 of them per minute and source address. Regular checks use 4 of
them. Two phones behind one address still fit, three do not. The network
design gives each phone its own address.

## Security notes

- The link is public. Anyone who sees it can send an admission request.
- The printed code decides which server the app trusts. Staff must control
  the place where it hangs.
- Another app on the phone can register the scheme `elysium`. It would
  learn the link. The link holds no secret.
- A new venue authority certificate needs a new QR code.

## Open question for approval: relay through a forged code

The three signed messages name the event, but not the server. An attacker
can hang up a code with the real event identifier, another address, and
another fingerprint. A phone that scans it talks to the server of the
attacker. That server can pass every message on to the real event service.
After staff approve the phone, the attacker receives a listener token for
it.

| Option | Effect |
| --- | --- |
| Bind the authority into the signatures (recommended) | Each signed message gains the digest of the venue authority certificate that the app trusts. The real event service refuses a signature made for another authority. The labels move to `v1`, and the event service changes with them. No deployed client exists |
| Accept the risk for the proof of concept | No change. Staff control of the printed code is the only protection |

## Not verified

- Whether the camera app of each supported phone opens a link with a
  scheme of its own. The field for pasting the link covers the rest.
- Whether a code of this length scans well in venue light.

## Compatibility plan

- Version 0 has no deployed client.
- A new or changed field needs a new value of `v`, because the app refuses
  unknown fields.

## Dependencies

The app needs no new package. The Dart standard library provides TLS and
URI parsing. The `crypto` package is already locked through
`livekit_client`. A direct import adds it to `app/pubspec.yaml` at the
locked version.
