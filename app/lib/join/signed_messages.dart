import 'dart:convert';
import 'dart:typed_data';

// Labels keep a signature for one purpose from verifying for another
// (docs/contracts/event-api-v0.md, amendment A1).
const _admissionRequestLabel = 'elysium/admission-request/v1';
const _challengeRequestLabel = 'elysium/challenge-request/v1';
const _challengeAnswerLabel = 'elysium/session-challenge/v1';

/// Bytes to sign for an admission request. [authority] is the digest of the
/// venue authority certificate that the app trusts.
Uint8List admissionRequestMessage(String eventId, Uint8List authority, Uint8List publicKey) =>
    _message(_admissionRequestLabel, [ascii.encode(eventId), authority, publicKey]);

/// Bytes to sign for a challenge request.
Uint8List challengeRequestMessage(String eventId, Uint8List authority, Uint8List publicKey, Uint8List nonce) =>
    _message(_challengeRequestLabel, [ascii.encode(eventId), authority, publicKey, nonce]);

/// Bytes to sign for the answer to a challenge.
Uint8List challengeAnswerMessage(String eventId, Uint8List authority, Uint8List challenge) =>
    _message(_challengeAnswerLabel, [ascii.encode(eventId), authority, challenge]);

/// Joins a label, one zero byte, and length-prefixed fields.
Uint8List _message(String label, List<Uint8List> fields) {
  final message = BytesBuilder()
    ..add(ascii.encode(label))
    ..addByte(0);
  for (final field in fields) {
    message
      ..add(Uint8List(4)..buffer.asByteData().setUint32(0, field.length))
      ..add(field);
  }
  return message.takeBytes();
}
