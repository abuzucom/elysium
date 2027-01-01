# Elysium listener app

Flutter shell for the venue listener app (Gate 3 Phase A). The shell holds
the UI only. Native iOS and Android code owns WebRTC and audio rendering,
and audio never flows through Dart (D-013).

- Application identifier: `com.abuzucom.listener`
- Flutter 3.47.9 (Dart 3.13.7), pinned in CI
- `livekit_client` 2.13.2 with `flutter_webrtc` 1.6.3 and prebuilt,
  unpatched WebRTC 150.7871.04
- Minimum platforms: Android 8.0 (API 26), iOS 15

`lib/join` reads the join link, downloads the venue certificate, and calls
the event service (`docs/contracts/join-link-v0.md`,
`docs/contracts/event-api-v0.md`). `JoinController` runs the flow from a link
to a listener token, and `JoinScreen` shows each step. `lib/listen`
plays the program through the normal WebRTC output of LiveKit. `lib/native/native_device_key.dart` reaches the key in the secure
hardware of the phone (`docs/contracts/device-key-v0.md`).

## Checks

Run from this directory. The tests in `test/join` need `openssl` on the path.
They create certificates in a temporary directory.

- `flutter analyze`
- `flutter test`
- `dart format --set-exit-if-changed lib test`
