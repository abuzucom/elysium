import 'dart:typed_data';

import 'base64_url.dart';

/// A link that the app cannot use. No message holds the link itself.
sealed class JoinLinkException implements Exception {
  const JoinLinkException();
}

/// The link does not have the form of the join link contract.
class BrokenJoinLinkException extends JoinLinkException {
  const BrokenJoinLinkException();

  @override
  String toString() => 'BrokenJoinLinkException: the join link is broken';
}

/// The link has a newer version. An app update may read it.
class UnsupportedJoinLinkException extends JoinLinkException {
  const UnsupportedJoinLinkException();

  @override
  String toString() => 'UnsupportedJoinLinkException: the join link needs a newer app';
}

const _maxLinkLength = 512;
const _maxHostLength = 255;
const _maxPort = 65535;
const _maxOctet = 255;
const _fingerprintBytes = 32;
const _prefix = 'elysium://';
const _action = 'join';
const _fields = {'v', 'e', 'a', 'f'};

final _printableAscii = RegExp(r'^[!-~]+$');
final _decimal = RegExp(r'^(0|[1-9][0-9]*)$');
final _eventId = RegExp(r'^[0-9a-f]{32}$');
final _hostLabel = RegExp(r'^[A-Za-z0-9-]{1,63}$');
final _digits = RegExp(r'^[0-9]+$');

/// The three facts a phone needs before it can ask for admission
/// (docs/contracts/join-link-v0.md).
///
/// The link is untrusted input. The listener confirms [address] before the
/// app connects.
class JoinLink {
  JoinLink._({required this.eventId, required this.host, required this.port, required Uint8List fingerprint})
    : fingerprint = fingerprint.asUnmodifiableView();

  /// Reads a link in the order of the contract. The first failed step
  /// decides the exception.
  ///
  /// Throws [UnsupportedJoinLinkException] for a newer version and
  /// [BrokenJoinLinkException] for any other defect.
  factory JoinLink.parse(String text) {
    if (text.length > _maxLinkLength || !_printableAscii.hasMatch(text) || !text.startsWith(_prefix)) {
      throw const BrokenJoinLinkException();
    }
    final (:authority, :path, :query, :hasFragment) = _split(text.substring(_prefix.length));
    if (authority.substring(authority.lastIndexOf('@') + 1) != _action) {
      throw const BrokenJoinLinkException();
    }
    final fields = _readFields(query);
    if (!_decimal.hasMatch(_single(fields, 'v'))) {
      throw const BrokenJoinLinkException();
    }
    if (_single(fields, 'v') != '0') {
      throw const UnsupportedJoinLinkException();
    }
    final eventId = _single(fields, 'e');
    if (!_eventId.hasMatch(eventId)) {
      throw const BrokenJoinLinkException();
    }
    final (host, port) = _readAddress(_single(fields, 'a'));
    final fingerprint = _readFingerprint(_single(fields, 'f'));
    final hasExtraPart = authority != _action || path.isNotEmpty || hasFragment || !_fields.containsAll(fields.keys);
    if (hasExtraPart) {
      throw const BrokenJoinLinkException();
    }
    return JoinLink._(eventId: eventId, host: host, port: port, fingerprint: fingerprint);
  }

  final String eventId;

  /// DNS name or IPv4 address of the listener API.
  final String host;
  final int port;

  /// SHA-256 digest of the venue authority certificate.
  final Uint8List fingerprint;

  /// The address as the listener confirms it.
  String get address => '$host:$port';
}

/// Splits the part after the scheme without decoding anything.
({String authority, String path, String query, bool hasFragment}) _split(String text) {
  final hash = text.indexOf('#');
  final beforeFragment = hash < 0 ? text : text.substring(0, hash);
  final mark = beforeFragment.indexOf('?');
  final beforeQuery = mark < 0 ? beforeFragment : beforeFragment.substring(0, mark);
  final slash = beforeQuery.indexOf('/');
  return (
    authority: slash < 0 ? beforeQuery : beforeQuery.substring(0, slash),
    path: slash < 0 ? '' : beforeQuery.substring(slash),
    query: mark < 0 ? '' : beforeFragment.substring(mark + 1),
    hasFragment: hash >= 0,
  );
}

/// Collects every value per field name. A part without a name keeps its
/// text as the name and counts as an unknown field.
Map<String, List<String>> _readFields(String query) {
  final fields = <String, List<String>>{};
  for (final part in query.split('&')) {
    final equals = part.indexOf('=');
    final name = equals < 0 ? part : part.substring(0, equals);
    final value = equals < 0 ? '' : part.substring(equals + 1);
    (fields[name] ??= []).add(value);
  }
  return fields;
}

String _single(Map<String, List<String>> fields, String name) {
  final values = fields[name];
  if (values == null || values.length != 1) {
    throw const BrokenJoinLinkException();
  }
  return values.first;
}

(String, int) _readAddress(String address) {
  final colon = address.indexOf(':');
  if (colon < 0) {
    throw const BrokenJoinLinkException();
  }
  final host = address.substring(0, colon);
  final portText = address.substring(colon + 1);
  final port = _decimal.hasMatch(portText) ? int.tryParse(portText) : null;
  if (port == null || port < 1 || port > _maxPort || !_isHost(host)) {
    throw const BrokenJoinLinkException();
  }
  return (host, port);
}

bool _isHost(String host) {
  if (host.length > _maxHostLength) {
    return false;
  }
  final labels = host.split('.');
  // A name that ends in a number reads as an IPv4 address elsewhere, so it
  // must be a complete one.
  if (_digits.hasMatch(labels.last)) {
    return labels.length == 4 && labels.every(_isOctet);
  }
  return labels.every((label) => _hostLabel.hasMatch(label) && !label.startsWith('-') && !label.endsWith('-'));
}

bool _isOctet(String text) {
  final value = _decimal.hasMatch(text) ? int.tryParse(text) : null;
  return value != null && value <= _maxOctet;
}

Uint8List _readFingerprint(String text) {
  try {
    final bytes = decodeBase64Url(text);
    if (bytes.length == _fingerprintBytes) {
      return bytes;
    }
  } on FormatException {
    // The exception below covers every broken fingerprint.
  }
  throw const BrokenJoinLinkException();
}
