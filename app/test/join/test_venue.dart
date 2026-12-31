import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/device_key.dart';
import 'package:listener/join/join_link.dart';

const testEventId = '0123456789abcdef0123456789abcdef';

String encodeBinary(List<int> bytes) => base64Url.encode(bytes).replaceAll('=', '');

Uint8List decodeBinary(Object? text) => base64Url.decode(base64Url.normalize(text! as String));

Future<void> _openssl(Directory directory, List<String> arguments) async {
  final result = await Process.run('openssl', arguments, workingDirectory: directory.path);
  if (result.exitCode != 0) {
    throw StateError('openssl ${arguments.first} failed: ${result.stderr}');
  }
}

/// A private certificate authority with one server certificate. The keys
/// exist only in a temporary directory.
class TestVenue {
  TestVenue._(this._directory, this.authorityDer);

  static Future<TestVenue> create({String serverName = 'IP:127.0.0.1'}) async {
    final directory = await Directory.systemTemp.createTemp('elysium_venue');
    await File('${directory.path}/leaf.cnf').writeAsString(
      'basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\n'
      'extendedKeyUsage=serverAuth\nsubjectAltName=$serverName\n',
    );
    const newKey = ['-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes'];
    await _openssl(directory, [
      ...['req', '-x509', ...newKey, '-keyout', 'ca.key', '-out', 'ca.pem', '-days', '2', '-subj', '/CN=test venue'],
      ...['-addext', 'keyUsage=critical,keyCertSign'],
    ]);
    await _openssl(directory, ['req', ...newKey, '-keyout', 'leaf.key', '-out', 'leaf.csr', '-subj', '/CN=listener']);
    await _openssl(directory, [
      ...['x509', '-req', '-in', 'leaf.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-set_serial', '2'],
      ...['-days', '2', '-extfile', 'leaf.cnf', '-out', 'leaf.pem'],
    ]);
    await _openssl(directory, ['x509', '-in', 'ca.pem', '-outform', 'DER', '-out', 'ca.der']);
    return TestVenue._(directory, await File('${directory.path}/ca.der').readAsBytes());
  }

  final Directory _directory;
  final Uint8List authorityDer;

  Uint8List get digest => Uint8List.fromList(sha256.convert(authorityDer).bytes);

  SecurityContext get serverContext => SecurityContext()
    ..useCertificateChain('${_directory.path}/leaf.pem')
    ..usePrivateKey('${_directory.path}/leaf.key');

  /// Starts a server that speaks TLS 1.2 only and returns its port. Dart
  /// servers cannot refuse TLS 1.3, so `openssl` plays this part.
  Future<int> startOldTlsServer() async {
    final process = await Process.start('openssl', [
      ...['s_server', '-tls1_2', '-accept', '127.0.0.1:0', '-www'],
      ...['-cert', 'leaf.pem', '-key', 'leaf.key'],
    ], workingDirectory: _directory.path);
    addTearDown(process.kill);
    final accepting = RegExp(r'^ACCEPT .*:([0-9]+)$');
    final lines = process.stdout.transform(utf8.decoder).transform(const LineSplitter());
    final line = await lines.firstWhere(accepting.hasMatch).timeout(const Duration(seconds: 10));
    return int.parse(accepting.firstMatch(line)!.group(1)!);
  }

  Future<void> delete() => _directory.delete(recursive: true);
}

typedef TestHandler = FutureOr<void> Function(HttpRequest request, String body);

/// One request as the server saw it.
class SeenRequest {
  SeenRequest(this.method, this.path, this.headers, this.body);

  final String method;
  final String path;
  final Map<String, String> headers;
  final String body;

  Map<String, Object?> get json => jsonDecode(body) as Map<String, Object?>;
}

/// A TLS server on a loopback port that records each request.
class TestServer {
  TestServer._(this._server, this._handler) {
    _server.listen((request) async {
      final body = await utf8.decodeStream(request);
      final headers = <String, String>{};
      request.headers.forEach((name, values) => headers[name] = values.join(','));
      seen.add(SeenRequest(request.method, request.uri.toString(), headers, body));
      try {
        await _handler(request, body);
        await request.response.close();
      } on Exception {
        // The client closed the connection, as some tests expect.
      }
    });
  }

  static Future<TestServer> start(TestVenue venue, TestHandler handler) async =>
      TestServer._(await HttpServer.bindSecure(InternetAddress.loopbackIPv4, 0, venue.serverContext), handler);

  final HttpServer _server;
  final TestHandler _handler;
  final List<SeenRequest> seen = [];

  int get port => _server.port;

  JoinLink link(List<int> fingerprint, {String host = '127.0.0.1'}) =>
      JoinLink.parse('elysium://join?v=0&e=$testEventId&a=$host:$port&f=${encodeBinary(fingerprint)}');

  Future<void> stop() => _server.close(force: true);
}

void answerJson(HttpRequest request, int status, Object body) {
  request.response
    ..statusCode = status
    ..headers.contentType = ContentType.json
    ..write(jsonEncode(body));
}

/// Records the messages to sign and returns a recognizable signature.
class RecordingKey implements DeviceKey {
  final List<Uint8List> signed = [];

  static final Uint8List key = Uint8List.fromList(List.generate(91, (i) => i));
  static final Uint8List signature = Uint8List.fromList([48, 1, 2, 3]);

  @override
  Future<Uint8List> publicKey() async => key;

  @override
  Future<Uint8List> sign(Uint8List message) async {
    signed.add(message);
    return signature;
  }
}

Matcher throwsType<T>() => throwsA(isA<T>());
