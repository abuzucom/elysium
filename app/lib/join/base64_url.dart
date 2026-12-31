import 'dart:convert';
import 'dart:typed_data';

final _alphabet = RegExp(r'^[A-Za-z0-9_-]+$');

/// Encodes bytes as base64url without padding, the form of every binary
/// value in the venue contracts.
String encodeBase64Url(List<int> bytes) => base64Url.encode(bytes).replaceAll('=', '');

/// Decodes base64url without padding. Throws [FormatException] on empty
/// text, on padding, and on a second spelling of the same bytes.
Uint8List decodeBase64Url(String text) {
  if (!_alphabet.hasMatch(text)) {
    throw const FormatException('not base64url without padding');
  }
  final bytes = base64Url.decode(base64Url.normalize(text));
  if (encodeBase64Url(bytes) != text) {
    throw const FormatException('not the only base64url form');
  }
  return bytes;
}
