import 'dart:async';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/device_key.dart';
import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/join_problem.dart';
import 'package:listener/listen/listening_controller.dart';
import 'package:listener/listen/program_player.dart';

import '../join/fake_venue.dart';
import 'fake_player.dart';

void main() {
  late FakeVenue venue;
  late FakePlayers players;
  late ListeningController controller;
  var now = Duration.zero;

  setUp(() async {
    now = Duration.zero;
    venue = FakeVenue()..approve();
    players = FakePlayers();
    controller = ListeningController(
      service: venue,
      firstToken: await venue.requestToken(await venue.requestChallenge()),
      newPlayer: players.create,
      now: () => now,
    );
    addTearDown(controller.dispose);
    venue
      ..challenges = 0
      ..tokens = 0;
  });

  Matcher readyWith(JoinProblem? problem) => isA<ListeningReady>().having((s) => s.problem, 'problem', problem);
  Matcher endedWith(JoinProblem problem) => isA<ListeningEnded>().having((s) => s.problem, 'problem', problem);
  Matcher playing({required bool hasProgram, bool isReconnecting = false}) => isA<ListeningPlaying>()
      .having((s) => s.hasProgram, 'hasProgram', hasProgram)
      .having((s) => s.isReconnecting, 'isReconnecting', isReconnecting);

  test('connects nowhere before the listener starts the program', () {
    expect(controller.state, readyWith(null));
    expect(players.created, isEmpty);
  });

  test('plays with the token and the certificate of the venue', () async {
    final playingDone = controller.play();
    expect(controller.state, isA<ListeningConnecting>());
    await playingDone;

    expect(controller.state, playing(hasProgram: false));
    final player = players.created.single;
    expect(player.token!.token, 'secret');
    expect(player.authority, same(venue.authority));
    expect(venue.tokens, 0, reason: 'the first token is still fresh');
  });

  test('follows the program and the connection', () async {
    await controller.play();
    final player = players.created.single;

    player.emit(const ProgramChanged(isAudible: true));
    expect(controller.state, playing(hasProgram: true));
    player.emit(const ConnectionChanged(isReconnecting: true));
    expect(controller.state, playing(hasProgram: true, isReconnecting: true));
    player.emit(const ConnectionChanged(isReconnecting: false));
    player.emit(const ProgramChanged(isAudible: false));
    expect(controller.state, playing(hasProgram: false));
  });

  test('keeps a program that starts during the connection', () async {
    players.onPlay = (player) async => player.emit(const ProgramChanged(isAudible: true));
    await controller.play();

    expect(controller.state, playing(hasProgram: true));
  });

  test('requests a new token once the last one is old', () async {
    now = const Duration(minutes: 5);
    await controller.play();
    expect((venue.challenges, venue.tokens), (1, 1));

    await controller.stop();
    now = const Duration(minutes: 9);
    await controller.play();
    expect((venue.challenges, venue.tokens), (1, 1));
  });

  test('stops at once and can start again', () async {
    await controller.play();
    players.created.single
      ..emit(const ProgramChanged(isAudible: true))
      ..emit(const ConnectionChanged(isReconnecting: true));
    await controller.stop();
    expect(controller.state, readyWith(null));
    expect(players.created.single.stops, 1);

    await controller.play();
    expect(players.created, hasLength(2));
    expect(controller.state, playing(hasProgram: false));
  });

  test('a second start during the connection does nothing', () async {
    final hold = Completer<void>();
    players.onPlay = (_) => hold.future;
    final first = controller.play();
    await controller.play();
    hold.complete();
    await first;

    expect(players.created, hasLength(1));
  });

  test('a stop during the connection leaves no player behind', () async {
    final hold = Completer<void>();
    players.onPlay = (_) => hold.future;
    final start = controller.play();
    await pumpEventQueue();
    await controller.stop();
    hold.complete();
    await start;

    expect(controller.state, readyWith(null));
    expect(players.created.single.stops, 1);
  });

  test('a new start waits until the old session is closed', () async {
    await controller.play();
    final old = players.created.single..holdStop = Completer<void>();
    final stopping = controller.stop();
    final start = controller.play();
    await pumpEventQueue();
    expect(players.created, hasLength(1));

    old.holdStop!.complete();
    await Future.wait([stopping, start]);
    expect(players.created, hasLength(2));
    expect(controller.state, playing(hasProgram: false));
  });

  test('a failed stop does not prevent a new start', () async {
    await controller.play();
    players.created.single.holdStop = Completer<void>()..completeError(TimeoutException('late'));
    await controller.stop();
    await controller.play();

    expect(controller.state, playing(hasProgram: false));
  });

  test('a stop during the token request starts no player', () async {
    now = const Duration(minutes: 5);
    venue.hold = Completer<void>();
    final start = controller.play();
    await controller.stop();
    venue.hold!.complete();
    await start;

    expect(controller.state, readyWith(null));
    expect(players.created, isEmpty);
  });

  test('ignores events of a stopped player', () async {
    await controller.play();
    final old = players.created.single;
    await controller.stop();
    old
      ..emit(const ProgramChanged(isAudible: true))
      ..emit(const PlayerEnded(PlayerEnd.removed));
    await pumpEventQueue();

    expect(controller.state, readyWith(null));
    expect(venue.challenges, 0);
  });

  const accessEnds = <EventError, JoinProblem>{
    EventError.revoked: JoinProblem.revoked,
    EventError.admissionExpired: JoinProblem.eventEnded,
    EventError.noAdmission: JoinProblem.eventEnded,
    EventError.unknownEvent: JoinProblem.unknownEvent,
  };
  for (final end in [PlayerEnd.removed, PlayerEnd.lost]) {
    for (final MapEntry(key: error, value: problem) in accessEnds.entries) {
      test('ends for good after ${end.name} with ${error.name}', () async {
        await controller.play();
        venue.challenge = EventApiException(error, null);
        players.created.single.emit(PlayerEnded(end));
        await pumpEventQueue();

        expect(controller.state, endedWith(problem));
        expect(players.created.single.stops, 1);
        await controller.play();
        expect(players.created, hasLength(1));
      });
    }

    test('offers a new start after ${end.name} while the access holds', () async {
      await controller.play();
      players.created.single.emit(PlayerEnded(end));
      await pumpEventQueue();

      expect(controller.state, readyWith(JoinProblem.connectionLost));
    });

    test('offers a new start after ${end.name} without an answer', () async {
      await controller.play();
      venue.challenge = const VenueUnreachableException();
      players.created.single.emit(PlayerEnded(end));
      await pumpEventQueue();

      expect(controller.state, readyWith(JoinProblem.unreachable));
    });
  }

  test('names another device with the same access', () async {
    await controller.play();
    players.created.single.emit(const PlayerEnded(PlayerEnd.displaced));
    await pumpEventQueue();

    expect(controller.state, readyWith(JoinProblem.usedElsewhere));
    expect(venue.challenges, 0);
  });

  const failures = <Exception, JoinProblem>{
    VenueUnreachableException(): JoinProblem.unreachable,
    VenueCertificateException(): JoinProblem.certificate,
  };
  for (final MapEntry(key: error, value: problem) in failures.entries) {
    test('names $error at the start', () async {
      players.onPlay = (_) async => throw error;
      await controller.play();

      expect(controller.state, readyWith(problem));
      expect(players.created.single.stops, 1);
    });
  }

  test('asks for the access after a refusal at the entrance', () async {
    players.onPlay = (_) async => throw const ProgramRefusedException();
    await controller.play();
    expect(controller.state, readyWith(JoinProblem.connectionLost));
    expect(venue.challenges, 1);

    venue.challenge = const EventApiException(EventError.revoked, null);
    await controller.play();
    expect(controller.state, endedWith(JoinProblem.revoked));
    expect(players.created.map((player) => player.stops), [1, 1]);
  });

  test('ends for good when the token request reports a revocation', () async {
    now = const Duration(minutes: 5);
    venue.challenge = const EventApiException(EventError.revoked, null);
    await controller.play();

    expect(controller.state, endedWith(JoinProblem.revoked));
    expect(players.created, isEmpty);
  });

  test('names a locked phone key and offers a new start', () async {
    now = const Duration(minutes: 5);
    venue.challenge = const DeviceKeyException(DeviceKeyError.locked);
    await controller.play();

    expect(controller.state, readyWith(JoinProblem.lockedPhone));
  });

  test('a dispose stops the player and publishes nothing', () async {
    final other = ListeningController(
      service: venue,
      firstToken: await venue.requestToken(await venue.requestChallenge()),
      newPlayer: players.create,
      now: () => now,
    );
    await other.play();
    final player = players.created.single;
    other.dispose();
    player.emit(const PlayerEnded(PlayerEnd.lost));
    await pumpEventQueue();

    expect(player.stops, 1);
  });
}
