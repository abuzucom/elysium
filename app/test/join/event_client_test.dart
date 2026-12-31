import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/join_link.dart';
import 'package:listener/join/signed_messages.dart';
import 'package:listener/join/venue_authority.dart';

import 'test_venue.dart';

// SHA-256 of the bytes 0 to 90, computed outside of Dart.
const _deviceId = '58d29459b2130a2e151252d408b95e6dac424c564062eb911cc76440cb926ca0';
final _challenge = Uint8List.fromList(List.generate(32, (i) => i + 1));

Map<String, Object?> _tokenAnswer([Map<String, Object?> changes = const {}]) => {
  'token': 'signed.listener.token',
  'room': testEventId,
  'identity': _deviceId,
  'valid_for_s': 600,
  'refresh_after_s': 300,
  'livekit_url': 'wss://livekit.venue.test:7880',
  ...changes,
};

void main() {
  late TestVenue venue;
  late TestVenue attacker;
  late RecordingKey key;

  setUpAll(() async {
    venue = await TestVenue.create();
    attacker = await TestVenue.create();
  });
  tearDownAll(() async {
    await venue.delete();
    await attacker.delete();
  });
  setUp(() => key = RecordingKey());

  Future<TestServer> serve(TestVenue owner, TestHandler handler) async {
    final server = await TestServer.start(owner, handler);
    addTearDown(server.stop);
    return server;
  }

  EventClient connect(TestServer server, {String host = '127.0.0.1', Duration? timeout}) {
    return EventClient(
      link: server.link(venue.digest, host: host),
      authority: VenueAuthority.fromCertificate(venue.authorityDer),
      key: key,
      timeout: timeout ?? const Duration(seconds: 5),
    );
  }

  test('requests admission with a bound signature', () async {
    final server = await serve(
      venue,
      (request, _) => answerJson(request, 200, {'device_id': _deviceId, 'code': '012345', 'expires_in_s': 3600}),
    );

    final receipt = await connect(server).requestAdmission();

    expect(receipt.code, '012345');
    expect(receipt.expiresIn, const Duration(hours: 1));
    final request = server.seen.single;
    expect('${request.method} ${request.path}', 'POST /v0/events/$testEventId/admission-requests');
    expect(request.headers['content-type'], 'application/json');
    expect(request.json, {
      'public_key': encodeBinary(RecordingKey.key),
      'signature': encodeBinary(RecordingKey.signature),
    });
    expect(key.signed.single, admissionRequestMessage(testEventId, venue.digest, RecordingKey.key));
  });

  test('requests each challenge with a fresh nonce', () async {
    final server = await serve(
      venue,
      (request, _) => answerJson(request, 200, {'challenge': encodeBinary(_challenge), 'expires_in_s': 60}),
    );
    final client = connect(server);

    expect(await client.requestChallenge(), _challenge);
    await client.requestChallenge();

    final nonces = [for (final request in server.seen) decodeBinary(request.json['nonce'])];
    expect(nonces, everyElement(hasLength(16)));
    expect(nonces.first, isNot(nonces.last));
    expect(server.seen.first.path, '/v0/events/$testEventId/challenges');
    expect(key.signed.first, challengeRequestMessage(testEventId, venue.digest, RecordingKey.key, nonces.first));
  });

  test('exchanges a signed challenge for a token', () async {
    final server = await serve(venue, (request, _) => answerJson(request, 200, _tokenAnswer()));

    final token = await connect(server).requestToken(_challenge);

    expect(token.token, 'signed.listener.token');
    expect(token.liveKitUrl, Uri.parse('wss://livekit.venue.test:7880'));
    expect(token.refreshAfter, const Duration(minutes: 5));
    expect(token.validFor, const Duration(minutes: 10));
    expect(token.toString(), isNot(contains('signed.listener.token')));
    expect(server.seen.single.path, '/v0/events/$testEventId/tokens');
    expect(server.seen.single.json['challenge'], encodeBinary(_challenge));
    expect(key.signed.single, challengeAnswerMessage(testEventId, venue.digest, _challenge));
  });

  test('ignores unknown response fields', () async {
    final server = await serve(venue, (request, _) => answerJson(request, 200, _tokenAnswer({'later': true})));

    expect((await connect(server).requestToken(_challenge)).token, isNotEmpty);
  });

  final badTokens = <String, Map<String, Object?>>{
    'another room': {'room': 'f' * 32},
    'another identity': {'identity': '0' * 64},
    'an empty token': {'token': ''},
    'a token that is no text': {'token': 5},
    'a plain LiveKit address': {'livekit_url': 'ws://livekit.venue.test:7880'},
    'a web address for LiveKit': {'livekit_url': 'https://livekit.venue.test'},
    'credentials in the LiveKit address': {'livekit_url': 'wss://user:pass@livekit.venue.test'},
    'a negative lifetime': {'valid_for_s': -1},
    'a fractional lifetime': {'valid_for_s': 1.5},
    'no refresh delay': {'refresh_after_s': null},
    'a refresh after the end': {'refresh_after_s': 601},
  };
  for (final MapEntry(key: name, value: change) in badTokens.entries) {
    test('refuses a token answer with $name', () async {
      final server = await serve(venue, (request, _) => answerJson(request, 200, _tokenAnswer(change)));

      expect(connect(server).requestToken(_challenge), throwsType<UnexpectedResponseException>());
    });
  }

  test('refuses an admission answer for another device or with a bad code', () async {
    for (final answer in [
      {'device_id': '0' * 64, 'code': '012345', 'expires_in_s': 60},
      {'device_id': _deviceId, 'code': '12345', 'expires_in_s': 60},
      {'device_id': _deviceId, 'code': '12345a', 'expires_in_s': 60},
    ]) {
      final server = await serve(venue, (request, _) => answerJson(request, 200, answer));

      await expectLater(connect(server).requestAdmission(), throwsType<UnexpectedResponseException>());
    }
  });

  for (final challenge in [encodeBinary(List.filled(31, 1)), encodeBinary(List.filled(33, 1)), 'not base64url']) {
    test('refuses the broken challenge $challenge', () async {
      final server = await serve(
        venue,
        (request, _) => answerJson(request, 200, {'challenge': challenge, 'expires_in_s': 60}),
      );

      await expectLater(connect(server).requestChallenge(), throwsType<UnexpectedResponseException>());
    });
  }

  test('names every listener error of the contract', () async {
    const codes = {
      'invalid_argument': EventError.invalidArgument,
      'bad_signature': EventError.badSignature,
      'no_admission': EventError.noAdmission,
      'revoked': EventError.revoked,
      'admission_expired': EventError.admissionExpired,
      'challenge_invalid': EventError.challengeInvalid,
      'unknown_event': EventError.unknownEvent,
      'not_found': EventError.notFound,
      'method_not_allowed': EventError.methodNotAllowed,
      'challenge_replayed': EventError.challengeReplayed,
      'body_too_large': EventError.bodyTooLarge,
      'unsupported_media_type': EventError.unsupportedMediaType,
      'rate_limited': EventError.rateLimited,
      'challenge_rate_limited': EventError.challengeRateLimited,
      'challenge_failures': EventError.challengeFailures,
      'internal': EventError.internal,
      'too_many_open_requests': EventError.tooManyOpenRequests,
      'too_many_challenges': EventError.tooManyChallenges,
      'code_space_exhausted': EventError.codeSpaceExhausted,
      'venue_time_unavailable': EventError.venueTimeUnavailable,
      'clock_offset': EventError.clockOffset,
      'a_code_from_the_future': EventError.unknown,
    };
    var code = '';
    final server = await serve(
      venue,
      (request, _) => answerJson(request, 403, {
        'error': {'code': code, 'message': 'Text.'},
      }),
    );
    final client = connect(server);
    for (final MapEntry(key: sent, value: expected) in codes.entries) {
      code = sent;
      await expectLater(
        client.requestChallenge(),
        throwsA(isA<EventApiException>().having((e) => e.error, 'error', expected)),
        reason: sent,
      );
    }
    expect(codes.values.toSet(), EventError.values.toSet());
  });

  test('reads the waiting time of a refusal', () async {
    String? header;
    final server = await serve(venue, (request, _) {
      if (header != null) request.response.headers.set(HttpHeaders.retryAfterHeader, header);
      answerJson(request, 429, {
        'error': {'code': 'challenge_failures'},
      });
    });
    final client = connect(server);
    const cases = {
      '60': Duration(seconds: 60),
      '0': Duration.zero,
      null: null,
      '-5': null,
      'soon': null,
      '99999': Duration(seconds: 99999),
      '100000': null,
    };
    for (final MapEntry(key: sent, value: expected) in cases.entries) {
      header = sent;
      await expectLater(
        client.requestChallenge(),
        throwsA(isA<EventApiException>().having((e) => e.retryAfter, 'retryAfter', expected)),
        reason: '$sent',
      );
    }
  });

  test('refuses an error without the contract form', () async {
    for (final body in [
      <String, Object?>{},
      {'error': 'text'},
      {
        'error': {'code': 5},
      },
    ]) {
      final server = await serve(venue, (request, _) => answerJson(request, 500, body));

      await expectLater(connect(server).requestAdmission(), throwsType<UnexpectedResponseException>());
    }
  });

  test('follows no redirect with a signed request', () async {
    final target = await serve(venue, (request, _) => answerJson(request, 200, {}));
    final server = await serve(venue, (request, _) {
      request.response.headers.set(HttpHeaders.locationHeader, 'https://127.0.0.1:${target.port}/');
      answerJson(request, 307, {});
    });

    await expectLater(connect(server).requestAdmission(), throwsType<UnexpectedResponseException>());

    expect(target.seen, isEmpty);
  });

  final brokenAnswers = <String, TestHandler>{
    'an empty error': (request, _) => request.response.statusCode = 500,
    'a list': (request, _) => answerJson(request, 200, ['token']),
    'an oversized answer': (request, _) {
      answerJson(request, 200, _tokenAnswer());
      request.response.write(' ' * 17000);
    },
  };
  for (final MapEntry(key: name, value: handler) in brokenAnswers.entries) {
    test('refuses $name to a signed call', () async {
      final server = await serve(venue, handler);

      expect(connect(server).requestToken(_challenge), throwsType<UnexpectedResponseException>());
    });
  }

  test('reports a closed port as unreachable', () async {
    final server = await serve(venue, (_, _) {});
    final client = connect(server);
    await server.stop();

    expect(client.requestAdmission(), throwsType<VenueUnreachableException>());
  });

  test('sends nothing to a server of another authority', () async {
    final server = await serve(attacker, (request, _) => answerJson(request, 200, {}));

    await expectLater(connect(server).requestAdmission(), throwsType<VenueCertificateException>());

    expect(server.seen, isEmpty);
  });

  test('sends nothing to a server with a certificate for another name', () async {
    final other = await TestVenue.create(serverName: 'DNS:other.venue.test');
    addTearDown(other.delete);
    final server = await serve(other, (request, _) => answerJson(request, 200, {}));
    final client = EventClient(
      link: server.link(other.digest),
      authority: VenueAuthority.fromCertificate(other.authorityDer),
      key: key,
    );

    await expectLater(client.requestAdmission(), throwsType<VenueCertificateException>());

    expect(server.seen, isEmpty);
  });

  test('refuses a server without TLS 1.3', () async {
    final port = await venue.startOldTlsServer();
    final client = EventClient(
      link: JoinLink.parse('elysium://join?v=0&e=$testEventId&a=127.0.0.1:$port&f=${encodeBinary(venue.digest)}'),
      authority: VenueAuthority.fromCertificate(venue.authorityDer),
      key: key,
    );

    expect(client.requestAdmission(), throwsType<VenueCertificateException>());
  });

  test('refuses an authority that the link does not name', () async {
    final server = await serve(venue, (_, _) {});

    expect(
      () => EventClient(
        link: server.link(venue.digest),
        authority: VenueAuthority.fromCertificate(attacker.authorityDer),
        key: key,
      ),
      throwsArgumentError,
    );
  });

  test('gives up on a server that never answers', () async {
    final server = await serve(venue, (_, _) => Future<void>.delayed(const Duration(seconds: 30)));

    await expectLater(
      connect(server, timeout: const Duration(milliseconds: 300)).requestAdmission(),
      throwsType<VenueUnreachableException>(),
    );
  });
}
