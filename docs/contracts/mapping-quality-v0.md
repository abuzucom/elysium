# Mapping quality contract, version 0

Status: Draft for review, 2026-12-29. This draft carries no approval.
No code implements it yet. The active human took seven design
decisions on 2026-12-29. The resolved decisions table below records
them. Three questions remain open. The contract as a whole still needs
approval (bootstrap section 5).

## Purpose

The gateway maps source capture time to venue UTC (D-010). A listener
phone needs the mapped time and its quality. The PCM provenance
contract expects both for every block.

This contract defines two things that the gateway sends into the
LiveKit room:

- the clock offset in the abs-capture-time header extension of each
  program packet
- data messages that describe the quality of that offset

The phone receiver does not exist yet. The contract lets both sides
grow against one definition.

## Terms

- **Capture time:** the NTP Q32.32 value that the source writes into
  abs-capture-time. It follows the clock of the source.
- **Venue capture time:** the capture instant in venue UTC.
- **Stream epoch:** one continuous run of source samples. The gateway
  counts it across all sources of its run. A takeover by another
  source starts a new one.
- **Timeline:** one continuous run of venue time as the gateway sees
  it. The gateway counts it (venue time contract, client rules 9 and
  10).

## Offset in the audio stream

- The gateway never changes the capture time.
- For a mapped packet, the gateway writes the estimated capture clock
  offset. Capture time plus offset is venue capture time. The offset
  is a signed Q32.32 number of seconds.
- The sum wraps like NTP seconds do. The first wrap falls on
  2036-02-07. A receiver resolves the era.
- For an unmapped packet, the extension carries no offset. A receiver
  must not derive venue time from such a packet.
- The gateway drops an offset that the source sent. It would describe
  another clock.
- A packet without capture time passes through without the extension
  and counts as unmapped.
- A gateway without a venue time daemon passes the extension through
  unchanged and sends no quality message.

## How the gateway estimates the offset

A phone needs these rules to read the uncertainty.

- For each packet, the gateway takes venue time at arrival minus
  capture time. The smallest value within the window belongs to the
  packet with the least delay.
- True delay lies between zero and the delay bound. The offset is the
  smallest value minus half the bound.
- The uncertainty is half the delay bound, plus the uncertainty of
  venue time, plus the drift bound of the source clock over the age of
  the smallest value.
- The bound must cover all constant delay before the packet leaves the
  source, such as capture buffers and encoding. Delay beyond the bound
  makes the uncertainty too small. The gateway cannot detect that.

## Quality message

The gateway sends the message as a LiveKit user data packet.

| Property | Rule |
| --- | --- |
| Topic | `elysium.mapping.v0` |
| Delivery | Reliable, to every participant |
| Timing | At each change of state, reason, stream epoch, or timeline, and once per second |
| Encoding | One JSON object in UTF-8 of at most 1024 bytes |

```json
{
  "sequence": 42,
  "state": "mapped",
  "uncertainty_ns": 14500000,
  "stream_epoch": 2,
  "venue_epoch": 3,
  "timeline": 5,
  "from_capture": "ece1b2c380000000",
  "seen_capture": "ece1b2c9147ae147"
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `sequence` | integer | Counts the messages of one gateway run, starting at 1 |
| `state` | string | `mapped`, `holdover`, or `unmapped` |
| `reason` | string | Why the state is `unmapped`. Absent otherwise |
| `uncertainty_ns` | integer | Bound on the error of venue capture time at `seen_capture`. Absent when `unmapped` |
| `stream_epoch` | integer | Current stream epoch. Zero before the first source |
| `venue_epoch` | integer | Epoch number of the venue time daemon. Absent when `unmapped` |
| `timeline` | integer | Current timeline. Zero before the first venue time |
| `from_capture` | string | Capture time of the first packet the message covers, as 16 lowercase hex digits. Absent without capture time |
| `seen_capture` | string | Capture time of the newest packet at the moment of sending. Same form. Absent without capture time |

`holdover` means that the offset extends an older estimate. Either the
venue time daemon reports holdover, or no fresh packet supported the
offset within the window.

| Reason | Meaning |
| --- | --- |
| `no_source` | No source feeds the program |
| `no_capture_time` | The source sends no capture time |
| `no_venue_time` | Venue time is unsynchronized |
| `unreliable` | The uncertainty reached the unreliable level of D-021 |

Durations stay below 2^53 nanoseconds. Receivers ignore unknown
fields. An unknown state or reason counts as `unmapped`.

## Receiver rules

These rules belong to the contract.

1. **Check the sender.** A receiver accepts the message only from the
   participant that publishes the program track. The LiveKit server
   sets the sender identity.
2. **Bind to the session.** All counters belong to one session of that
   participant. A new session of the gateway discards every earlier
   message.
3. **Drop old messages.** A receiver ignores a message whose
   `sequence` does not exceed the latest one.
4. **Match by capture time.** A message covers a packet when the
   capture time lies at or after `from_capture` and at most 5 seconds
   after `seen_capture`. Differences use signed 64-bit wraparound
   arithmetic.
5. **Prefer the newest.** When several messages cover a packet, the
   one with the highest `sequence` applies.
6. **Fail closed.** A packet without a covering message has unknown
   quality. The receiver treats it as unmapped, even when it carries
   an offset.
7. **Require both.** A packet is mapped only when it carries an offset
   and its message says `mapped` or `holdover`.
8. **Split on epochs.** A change of `stream_epoch` or `timeline` ends
   the current playback timeline. Instants on both sides have no
   ordering guarantee.

The 5 second limit in rule 4 lets a phone survive several lost seconds
of messages. It also stops an old message from covering a new source
whose clock runs ahead.

## Trust

- Listener tokens forbid publishing data. `eventsvc` sets the grant,
  and a test covers it. LiveKit v1.13.11 drops data from a participant
  without the grant.
- The LiveKit server can forge messages, as it can forge audio
  metadata today. It belongs to the trusted venue services.
- The message carries no secret, no source address, and no source
  fingerprint.

## Logging

- The gateway logs each change of state, reason, stream epoch, and
  timeline.
- It writes no line for the repeated message.

## Experimental configuration

These values carry no approval beyond the decision of 2026-12-29.
`docs/backlog.md` gains each value when the implementation lands.

- Jump limit of 20 ms, delay bound of 20 ms, window of 10 seconds, and
  holdover of 60 seconds.
- Repetition once per second and the 5 second limit of receiver
  rule 4.
- Drift bound of the source clock: open. The implementation proposes
  100 ppm.

## Resolved decisions (2026-12-29)

The active human answered these questions on 2026-12-29.

| Topic | Decision |
| --- | --- |
| Offset estimate | Smallest delay within a window, with a configured delay bound. No change at the source |
| Form in the stream | Capture time stays unchanged. The clock offset field carries the difference to venue time |
| Quality data | A side channel to phones, designed now |
| Source without capture time | Left unmapped |
| Limits | Flag defaults: jump 20 ms, delay bound 20 ms, window 10 s, holdover 60 s |
| Channel | LiveKit data messages at each change and once per second |
| Matching | By capture time range |

## Open questions

Each question needs an answer before approval.

1. **Unreliable timing.** What happens at 100 ms of uncertainty?
   - Proposal: the gateway leaves the offset out and reports
     `unmapped` with the reason `unreliable`.
   - Reason: a receiver that skips the messages then cannot use a bad
     offset.
   - Consequence: the draft counts exactly 100 ms as unreliable. D-021
     leaves that equality open, so this answer covers the gateway only.
   - Alternative: keep the offset and let the message mark it.
2. **Epoch number.** Which number names the venue timeline for the
   phone?
   - Proposal: both, as drafted. `timeline` decides about breaks.
     `venue_epoch` fills the field of the PCM provenance contract.
   - Reason: the daemon repeats epoch numbers after a lost epoch file.
     It also does not mark jumps above the limit of the gateway.
   - Alternative: `timeline` alone, also in the provenance contract.
3. **Message authentication.** Does a phone trust the sender identity
   from the LiveKit server?
   - Proposal: yes.
   - Reason: the server also delivers the audio and its header
     extensions without end-to-end protection.
   - Alternative: the gateway signs each message. The phone then needs
     the public key of the gateway.

## Remaining open items

None of these blocks the gateway increments.

- Load of one reliable message per second to 500 listeners. No
  measurement exists.
- Whether the mobile LiveKit SDK exposes the sender identity and the
  topic as the Go SDK does.
- Access to the header extension on the phone (D-016).
- The mapping from this message to the `gateway_mapping` score of the
  provenance contract (D-050).

## Dependencies

The gateway needs no new dependency. The pinned LiveKit server SDK
sends user data packets with a topic and reliable delivery.

## Compatibility plan

- Version 0 has no deployed receiver. No migration applies yet.
- Any change to the offset rule, a field, a receiver rule, or a reason
  needs new approval (bootstrap section 5).
- Additional optional fields count as compatible. Everything else
  moves to a new topic.
