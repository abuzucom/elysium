import 'dart:async';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/join_link.dart';
import 'package:listener/join/venue_authority.dart';

import 'test_venue.dart';

void main() {
  late TestVenue venue;
  late TestVenue attacker;

  setUpAll(() async {
    venue = await TestVenue.create();
    attacker = await TestVenue.create();
  });
  tearDownAll(() async {
    await venue.delete();
    await attacker.delete();
  });

  Future<TestServer> serve(TestVenue owner, TestHandler handler) async {
    final server = await TestServer.start(owner, handler);
    addTearDown(server.stop);
    return server;
  }

  void sendCertificate(HttpRequest request, TestVenue owner) =>
      answerJson(request, 200, {'certificate': encodeBinary(owner.authorityDer)});

  test('downloads the certificate that the link names', () async {
    final server = await serve(venue, (request, _) => sendCertificate(request, venue));

    final authority = await VenueAuthority.download(server.link(venue.digest));

    expect(authority.certificate, venue.authorityDer);
    expect(authority.digest, venue.digest);
  });

  test('the download reveals nothing about the listener', () async {
    final server = await serve(venue, (request, _) => sendCertificate(request, venue));

    await VenueAuthority.download(server.link(venue.digest));

    final request = server.seen.single;
    expect('${request.method} ${request.path}', 'GET /v0/venue-ca');
    expect(request.body, isEmpty);
    expect(request.headers.keys, everyElement(isIn(['host', 'content-length', 'connection', 'accept-encoding'])));
    expect(request.headers.toString(), isNot(contains(testEventId)));
  });

  test('refuses another certificate and tries nothing else', () async {
    final server = await serve(attacker, (request, _) => sendCertificate(request, attacker));

    await expectLater(VenueAuthority.download(server.link(venue.digest)), throwsType<VenueFingerprintException>());

    expect(server.seen, hasLength(1));
  });

  test('follows no redirect', () async {
    final target = await serve(venue, (request, _) => sendCertificate(request, venue));
    final server = await serve(attacker, (request, _) {
      request.response
        ..statusCode = HttpStatus.found
        ..headers.set(HttpHeaders.locationHeader, 'https://127.0.0.1:${target.port}/v0/venue-ca');
    });

    await expectLater(VenueAuthority.download(server.link(venue.digest)), throwsType<UnexpectedResponseException>());

    expect(target.seen, isEmpty);
  });

  test('names a server without TLS as unreachable', () async {
    final server = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
    addTearDown(server.close);
    server.listen((socket) {
      socket.write('no TLS here');
      unawaited(socket.close().catchError((_) => null));
    });
    final link = JoinLink.parse(
      'elysium://join?v=0&e=$testEventId&a=127.0.0.1:${server.port}&f=${encodeBinary(venue.digest)}',
    );

    await expectLater(VenueAuthority.download(link), throwsType<VenueUnreachableException>());
  });

  final malformed = <String, TestHandler>{
    'an error status': (request, _) => answerJson(request, 404, {
      'error': {'code': 'not_found'},
    }),
    'no JSON': (request, _) => request.response.write('<html>'),
    'a list': (request, _) => answerJson(request, 200, ['certificate']),
    'a missing field': (request, _) => answerJson(request, 200, {}),
    'a number': (request, _) => answerJson(request, 200, {'certificate': 7}),
    'plain base64': (request, _) => answerJson(request, 200, {'certificate': '+/+/'}),
    'an empty certificate': (request, _) => answerJson(request, 200, {'certificate': ''}),
    'an oversized answer': (request, _) => answerJson(request, 200, {'certificate': 'A' * 9000}),
    'an oversized certificate': (request, _) => answerJson(request, 200, {'certificate': 'A' * 5600}),
  };
  for (final MapEntry(key: name, value: handler) in malformed.entries) {
    test('refuses $name', () async {
      final server = await serve(venue, handler);

      expect(VenueAuthority.download(server.link(venue.digest)), throwsType<UnexpectedResponseException>());
    });
  }

  test('refuses a right certificate in an oversized answer', () async {
    final server = await serve(venue, (request, _) {
      sendCertificate(request, venue);
      request.response.write(' ' * 9000);
    });

    expect(VenueAuthority.download(server.link(venue.digest)), throwsType<UnexpectedResponseException>());
  });

  test('gives up on a server that never answers', () async {
    final server = await serve(venue, (_, _) => Future<void>.delayed(const Duration(seconds: 30)));

    await expectLater(
      VenueAuthority.download(server.link(venue.digest), timeout: const Duration(milliseconds: 300)),
      throwsType<VenueUnreachableException>(),
    );
  });

  test('gives up on a server that drips its answer', () async {
    final server = await serve(venue, (request, _) async {
      request.response.bufferOutput = false;
      for (var i = 0; i < 50; i++) {
        request.response.write(' ');
        await Future<void>.delayed(const Duration(milliseconds: 100));
      }
    });

    await expectLater(
      VenueAuthority.download(server.link(venue.digest), timeout: const Duration(milliseconds: 500)),
      throwsType<VenueUnreachableException>(),
    );
  });

  test('reports a closed port as unreachable', () async {
    final server = await serve(venue, (_, _) {});
    final link = server.link(venue.digest);
    await server.stop();

    expect(VenueAuthority.download(link), throwsType<VenueUnreachableException>());
  });
}
