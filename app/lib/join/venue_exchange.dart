import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'join_exceptions.dart';

/// One answer of the venue with a JSON object as its body.
typedef VenueReply = ({int status, Map<String, Object?> body, String? retryAfter});

/// Sends one request to the venue and reads one bounded JSON object.
///
/// Each call uses a connection of its own from [newClient] and closes it.
/// The call follows no redirect, names no client software, and ends after
/// [timeout] even when the answer drips in.
Future<VenueReply> exchangeJson(
  HttpClient Function() newClient, {
  required String method,
  required Uri uri,
  required int maxBytes,
  required Duration timeout,
  Map<String, Object?>? body,
}) async {
  final client = newClient()
    ..connectionTimeout = timeout
    ..userAgent = null
    ..autoUncompress = false;
  try {
    return await _exchange(client, method, uri, maxBytes, body).timeout(timeout);
  } on TimeoutException {
    throw const VenueUnreachableException();
  } on TlsException {
    throw const VenueCertificateException();
  } on IOException {
    throw const VenueUnreachableException();
  } finally {
    client.close(force: true);
  }
}

Future<VenueReply> _exchange(
  HttpClient client,
  String method,
  Uri uri,
  int maxBytes,
  Map<String, Object?>? body,
) async {
  final request = await client.openUrl(method, uri);
  request.followRedirects = false;
  if (body != null) {
    final encoded = utf8.encode(jsonEncode(body));
    request.headers.set(HttpHeaders.contentTypeHeader, 'application/json');
    request.contentLength = encoded.length;
    request.add(encoded);
  }
  final response = await request.close();
  final bytes = BytesBuilder(copy: false);
  await for (final chunk in response) {
    bytes.add(chunk);
    if (bytes.length > maxBytes) {
      throw const UnexpectedResponseException('body too large');
    }
  }
  return (
    status: response.statusCode,
    body: _decodeObject(bytes.takeBytes()),
    retryAfter: response.headers.value(HttpHeaders.retryAfterHeader),
  );
}

Map<String, Object?> _decodeObject(List<int> bytes) {
  try {
    final decoded = jsonDecode(utf8.decode(bytes));
    if (decoded is Map<String, Object?>) {
      return decoded;
    }
  } on FormatException {
    // The exception below covers every body that is no JSON object.
  }
  throw const UnexpectedResponseException('body is no JSON object');
}
