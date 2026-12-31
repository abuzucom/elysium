# Device key contract, version 0

Status: Approved v0 by the active human on 2026-12-31. The app implements
it on both platforms. No test on real hardware ran yet. Any change to the channel, a method, an error code, or a key rule
requires new approval (bootstrap section 5).

## Purpose

The event service knows a phone by an ECDSA P-256 key
(`docs/contracts/event-api-v0.md`). The private key must never leave the
secure hardware of the phone (`docs/design/event-flow-v0.md`). Dart cannot
reach that hardware. This contract defines the bridge between the Dart
interface `DeviceKey` in `app/lib/join` and the native code on iOS and
Android.

## Channel

The bridge is a Flutter method channel named
`com.abuzucom.listener/device_key` with the standard codec. Dart calls,
native code answers.

| Method | Argument | Result |
| --- | --- | --- |
| `getPublicKey` | none | Bytes. PKIX DER encoding of the public key, 91 bytes |
| `sign` | Bytes. The message, 1 to 1024 bytes | Bytes. ASN.1 DER signature over the SHA-256 digest of the message, at most 72 bytes |

- `getPublicKey` creates the key when the phone holds none.
- `sign` never creates a key. A new key between both calls would sign for
  another identity.
- Native code computes the digest. Dart passes the full message.
- Native code runs one call at a time, off the main thread. Two first calls
  therefore create one key.

## Errors

| Code | Meaning | App reaction |
| --- | --- | --- |
| `unsupported` | The phone has no secure hardware for the key | The app explains that this phone cannot join |
| `locked` | The phone was not unlocked since its start | The app asks the listener to unlock the phone |
| `no_key` | `sign` found no key | The app starts the join flow again |
| `bad_arguments` | The argument breaks this contract | A defect of the app |
| `failed` | Any other failure of the platform | The app offers a new attempt |

An error holds the code and, when the platform gives one, a numeric status.
It holds no message bytes, no signature, and no key.

## Key rules

- One key per phone. It serves every event.
- The key signs only. The app exports nothing but the public key.
- The key works after the first unlock since the start of the phone, also
  while the screen is locked. The app renews the listener token about every
  5 minutes.
- No use of the key asks for a fingerprint, a face, or a passcode.
- No backup and no other phone receives the key.

| Rule | iOS | Android |
| --- | --- | --- |
| Storage | Secure Enclave | Android Keystore |
| Name | `com.abuzucom.listener.device-key.v0` | `com.abuzucom.listener.device-key.v0` |
| Access | After first unlock, this device only | No user authentication |
| Hardware check | The Secure Enclave creates the key or fails | The app reads the security level of the new key. It accepts the trusted environment and StrongBox. It deletes any other key and answers `unsupported` |
| Removal of the app | The key can stay in the keychain | The system deletes the key |

A lost key means a new identity. The listener then needs a new admission.

## Security notes

- Every venue sees the same device identifier. Venues that compare their
  data can recognize a phone. The active human chose one key per phone on
  2026-12-31.
- The bridge trusts the Dart code of the app. It signs any message that the
  app passes on.
- The security level comes from the Android system. A manipulated system can
  report a wrong level. The event service does not check it, because
  version 0 has no key attestation.

## Verification plan

| Part | How |
| --- | --- |
| Dart side | Unit tests with a mock channel |
| iOS | Tests in the simulator in the existing CI job. The simulator has no real Secure Enclave |
| Android | CI builds the code. No automatic test runs it |
| Real hardware | A manual test on an iPhone and an Android phone, also with a locked screen |

## Compatibility plan

- The app ships both sides of the bridge together. No older side can meet a
  newer one.
- The name of the key carries a version. A new key rule gets a new name.
- No deployed app exists.

## Dependencies

None. Swift uses the Security framework. Kotlin uses the Android Keystore.
