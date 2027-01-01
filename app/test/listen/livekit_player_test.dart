import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:livekit_client/livekit_client.dart' hide TimeoutException;

import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/venue_authority.dart';
import 'package:listener/listen/livekit_player.dart';
import 'package:listener/listen/program_player.dart';

import '../join/test_venue.dart';

void main() {
  test('trusts only the venue authority for every host', () {
    final authority = VenueAuthority.fromCertificate(Uint8List.fromList([48, 1, 2]));

    final rule = roomOptionsFor(authority).networkOptions.certificatePinning!.rules.single;

    expect(rule.hosts, isEmpty);
    expect(rule.trustedCertificates.single.bytes, [48, 1, 2]);
    expect(rule.trustedCertificates.single.encoding, CertificateBytesEncoding.der);
  });

  group('a real connection', () {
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

    /// Lets the LiveKit client join at a server that refuses everyone.
    /// Returns what the server saw and what the player would throw.
    Future<(List<SeenRequest>, Exception)> join(TestVenue server) async {
      final entrance = await TestServer.start(server, (request, _) => request.response.statusCode = 403);
      addTearDown(entrance.stop);
      final room = Room(roomOptions: roomOptionsFor(VenueAuthority.fromCertificate(venue.authorityDer)));
      try {
        await room.connect('wss://127.0.0.1:${entrance.port}', 'secret');
      } on Exception catch (error) {
        return (entrance.seen, programExceptionOf(error));
      }
      fail('the refused client joined');
    }

    test('reaches the venue with the token in the header only', () async {
      final (seen, error) = await join(venue);

      expect(error, isA<ProgramRefusedException>());
      expect(seen, isNotEmpty);
      for (final request in seen) {
        expect(request.path, anyOf(startsWith('/rtc?'), startsWith('/rtc/validate?')));
        expect(request.path, isNot(contains('secret')));
        expect(request.headers['authorization'], 'Bearer secret');
      }
    });

    test('sends nothing to a server of another authority', () async {
      final (seen, error) = await join(attacker);

      expect(seen, isEmpty);
      expect(error, isA<VenueCertificateException>());
    });
  });

  test('plays as media and pauses other apps', () {
    expect(programAudio.apple.category, AppleAudioCategory.playback);
    expect(programAudio.apple.categoryOptions, isEmpty);
    expect(programAudio.android.usageType, AndroidAudioAttributesUsageType.media);
    expect(programAudio.android.focusMode, AndroidAudioFocusMode.gain);
    expect(programAudio.android.manageAudioFocus, isTrue);
  });

  test('names every failure of a connection', () {
    final unreachable = <Exception>[
      const SocketException('refused'),
      TimeoutException('late'),
      ConnectException('gone', reason: ConnectionErrorReason.InternalError, statusCode: 500),
      MediaConnectException('no media'),
      const FormatException('other'),
    ];
    for (final error in unreachable) {
      expect(programExceptionOf(error), isA<VenueUnreachableException>(), reason: '$error');
    }
    expect(programExceptionOf(const HandshakeException('bad')), isA<VenueCertificateException>());
    expect(
      programExceptionOf(ConnectException('no', reason: ConnectionErrorReason.NotAllowed, statusCode: 403)),
      isA<ProgramRefusedException>(),
    );
    final defect = PlatformException(code: 'audio');
    expect(programExceptionOf(defect), same(defect));
  });

  test('tells the ends of a session apart', () {
    const named = {
      DisconnectReason.participantRemoved: PlayerEnd.removed,
      DisconnectReason.roomDeleted: PlayerEnd.removed,
      DisconnectReason.duplicateIdentity: PlayerEnd.displaced,
    };
    for (final reason in DisconnectReason.values) {
      expect(playerEndOf(reason), named[reason] ?? PlayerEnd.lost, reason: reason.name);
    }
    expect(playerEndOf(null), PlayerEnd.lost);
  });
}
