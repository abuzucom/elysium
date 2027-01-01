# Join link contract, version 0

Status: Approved v0 by the active human on 2026-12-31. `app/lib/join`
implements this contract except trust rule 6. The app does not store the
certificate yet. Any change to the form, a field, or an app rule requires
new approval (bootstrap section 5).

## Purpose

A listener phone needs three facts before it can ask for admission: the
event, the address of the listener API, and the certificate authority to
trust. The event service serves the listener API at that address. The
venue shows the three facts as a QR code. This contract defines the link in
that code and the rules for the app that reads it.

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

The app reads a link in this order. The first failed step decides the
message.

1. The scheme is `elysium`, and the action is `join`. Any other link is
   broken.
2. `v` appears once and holds a decimal number. Any other form is broken.
3. `v` is 0. For any other number, the message asks for an app update. The
   app does not judge the other fields.
4. `e`, `a`, and `f` each appear once in the form of the table. Any other
   form is broken.
5. The link holds no other field, user name, path, or fragment. Any extra
   part is broken.

The app treats the link as untrusted input. It shows the address and asks
the listener before it connects. It never logs the link.

## Trust rules

1. The app opens a TLS connection to `a` without a certificate check. It
   uses that connection for one call only: the venue certificate route of
   the event API contract (amendment A1). No other connection skips
   the check. The app uses a separate TLS client for this call.
2. That call carries no device key, no signature, and no event identifier.
3. The app reads at most 8192 bytes of the response within 5 seconds.
4. The app computes the SHA-256 digest of the received certificate. A
   digest other than `f` ends the attempt. The app offers no way around
   the check and tries no other address. Its message differs from the one
   for a network fault.
5. The app closes the connection. The certificate becomes the only trust
   anchor. Every later connection accepts only a server certificate that
   chains to it. The rule covers the listener API and LiveKit. The app
   learns the LiveKit address from the token response. The trust store of
   the phone plays no part.
6. The app keeps the certificate together with the event. A later start
   skips the download when the digest still matches the link.

The first connection checks nothing, not even dates. Every later connection
checks the server certificate in full, including the host name. That check
compares the certificate
dates with the phone clock, because the TLS library of the app offers no
other clock. A phone with a wrong date therefore passes the download and
fails at the next connection. The app names the wrong date as a possible
cause. It offers a new attempt after the listener corrects the date. Token
expiry and admission still use venue time only.

## Waiting for approval

- After the admission request, the app asks for a challenge every
  15 seconds. The answer `no_admission` means that the listener still
  waits.
- A "Check now" button starts a check at once. Each check restarts the
  15 seconds.
- The app sends at most 5 checks within any 60 seconds, button included. The
  button stays disabled while a check runs or no check is left.
- A 429 answer stops all checks for the time in `Retry-After`.
- The waiting ends with `expires_in_s` of the admission request. The app
  then offers a new request.
- The app checks only while it is visible.

Each early check counts as a failed challenge request. The event service
allows 10 of them per minute and source address. One phone uses at most 5 of
them. Two phones behind one address always fit, three may not. The network
design gives each phone its own address.

## Security notes

- The link is public. Anyone who sees it can send an admission request.
- The printed code decides which server the app trusts. Staff must control
  the place where it hangs.
- Another app on the phone can register the scheme `elysium`. It learns the
  link and can imitate the listener app. It can also ask for admission with
  a key of its own. Staff would then approve that app. Verified web links
  would prevent this, but they need a public web domain. Version 0 accepts
  the risk.
- A new venue authority certificate needs a new QR code.

## Relay through a forged code

An attacker can hang up a code with the real event identifier, another
address, and another fingerprint. A phone that scans it talks to the server
of the attacker. That server could pass every message on to the real event
service and receive a listener token after staff approve the phone.

Each signed message therefore names the certificate authority that the app
trusts (event API contract, amendment A1). The app signs the digest
that it checked against `f`. The real event service refuses a signature made
for another authority.

The venue authority certificate is public. An attacker can also serve the
real one behind a code with the real fingerprint and another address. The
digest check then passes. Trust rule 5 stops that attempt: the attacker has
no server certificate from that authority for the forged address. The app
therefore never relaxes the check of later connections.

A forged code can still lead a phone to a false stream. Staff control of the
printed code covers that case. The active human chose this binding on
2026-12-31.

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
