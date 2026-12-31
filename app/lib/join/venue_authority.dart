import 'dart:convert';
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:flutter/foundation.dart';

import 'base64_url.dart';
import 'join_exceptions.dart';
import 'join_link.dart';
import 'venue_exchange.dart';

const _route = '/v0/venue-ca';
const _maxCertificateBytes = 4096;
const _maxDownloadBytes = 8192;
const _downloadTimeout = Duration(seconds: 5);
const _pemLineLength = 64;

/// The certificate authority that this app trusts for one venue.
class VenueAuthority {
  /// Uses a certificate that an earlier download verified.
  VenueAuthority.fromCertificate(Uint8List certificate)
    : certificate = Uint8List.fromList(certificate).asUnmodifiableView(),
      digest = Uint8List.fromList(sha256.convert(certificate).bytes).asUnmodifiableView();

  /// Downloads the certificate that [link] names.
  ///
  /// The connection checks no server certificate, because the app trusts
  /// nothing yet. The fingerprint from the link is the only check. The
  /// request holds no data of the listener. No other call may skip the
  /// certificate check.
  static Future<VenueAuthority> download(JoinLink link, {Duration timeout = _downloadTimeout}) async {
    final VenueReply reply;
    try {
      reply = await exchangeJson(
        () => HttpClient(context: SecurityContext(withTrustedRoots: false))..badCertificateCallback = (_, _, _) => true,
        method: 'GET',
        uri: Uri(scheme: 'https', host: link.host, port: link.port, path: _route),
        maxBytes: _maxDownloadBytes,
        timeout: timeout,
      );
    } on VenueCertificateException {
      // Without a certificate check, a TLS failure is a network fault.
      throw const VenueUnreachableException();
    }
    if (reply.status != HttpStatus.ok) {
      throw UnexpectedResponseException('status ${reply.status} for the venue certificate');
    }
    final authority = VenueAuthority.fromCertificate(_readCertificate(reply.body['certificate']));
    if (!authority.matches(link)) {
      throw const VenueFingerprintException();
    }
    return authority;
  }

  /// DER encoding of the authority certificate.
  final Uint8List certificate;

  /// SHA-256 digest of [certificate]. Every device signature names it.
  final Uint8List digest;

  /// Whether [link] names this authority.
  bool matches(JoinLink link) => listEquals(digest, link.fingerprint);

  /// Returns a TLS configuration that trusts only this authority.
  SecurityContext newSecurityContext() => SecurityContext(withTrustedRoots: false)
    ..minimumTlsProtocolVersion = TlsProtocolVersion.tls1_3
    ..setTrustedCertificatesBytes(ascii.encode(_pem(certificate)));
}

Uint8List _readCertificate(Object? value) {
  if (value is String) {
    try {
      final certificate = decodeBase64Url(value);
      if (certificate.length <= _maxCertificateBytes) {
        return certificate;
      }
    } on FormatException {
      // The exception below covers every broken certificate field.
    }
  }
  throw const UnexpectedResponseException('broken certificate field');
}

/// The TLS library reads certificates in PEM form only.
String _pem(Uint8List der) {
  final text = base64.encode(der);
  final lines = [
    for (var i = 0; i < text.length; i += _pemLineLength)
      text.substring(i, i + _pemLineLength > text.length ? text.length : i + _pemLineLength),
  ];
  return '-----BEGIN CERTIFICATE-----\n${lines.join('\n')}\n-----END CERTIFICATE-----\n';
}
