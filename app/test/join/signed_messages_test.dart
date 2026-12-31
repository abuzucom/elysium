import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/signed_messages.dart';

/// Builds the expected bytes from the text of the event API contract,
/// amendment A1, independent of the production code.
List<int> _expected(String label, List<List<int>> fields) => [
  ...ascii.encode(label),
  0,
  for (final field in fields) ...[0, 0, field.length >> 8, field.length & 0xff, ...field],
];

void main() {
  const event = '0123456789abcdef0123456789abcdef';
  final authority = Uint8List.fromList(List.generate(32, (i) => 255 - i));
  final key = Uint8List.fromList(List.generate(300, (i) => i & 0xff));
  final nonce = Uint8List.fromList(List.generate(16, (i) => i));
  final challenge = Uint8List.fromList(List.generate(32, (i) => i + 100));

  test('admission request follows the contract', () {
    expect(
      admissionRequestMessage(event, authority, key),
      _expected('elysium/admission-request/v1', [ascii.encode(event), authority, key]),
    );
  });

  test('challenge request follows the contract', () {
    expect(
      challengeRequestMessage(event, authority, key, nonce),
      _expected('elysium/challenge-request/v1', [ascii.encode(event), authority, key, nonce]),
    );
  });

  test('challenge answer follows the contract', () {
    expect(
      challengeAnswerMessage(event, authority, challenge),
      _expected('elysium/session-challenge/v1', [ascii.encode(event), authority, challenge]),
    );
  });
}
