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

/// Answers that pass without a tap of the listener.
const temporary = <Exception>[
  VenueUnreachableException(),
  VenueCertificateException(),
  DeviceKeyException(DeviceKeyError.locked),
  EventApiException(EventError.internal, null),
  EventApiException(EventError.challengeInvalid, null),
];

const accessEnds = <EventError, JoinProblem>{
  EventError.revoked: JoinProblem.revoked,
  EventError.admissionExpired: JoinProblem.eventEnded,
  EventError.noAdmission: JoinProblem.eventEnded,
  EventError.unknownEvent: JoinProblem.unknownEvent,
};

ListenerToken tokenNamed(String name) => ListenerToken(
  token: name,
  liveKitUrl: Uri.parse('wss://livekit.venue.test'),
  validFor: const Duration(minutes: 10),
  refreshAfter: const Duration(minutes: 5),
);

void main() {
  late FakeVenue venue;
  late FakePlayers players;
  late ListeningController controller;
  var random = 0.0;

  /// Time that the phone slept. The monotonic clock leaves it out.
  var slept = Duration.zero;

  /// Runs [body] in a running session with a clock that only `tester.pump`
  /// moves.
  void session(String name, Future<void> Function(WidgetTester tester) body) {
    testWidgets(name, (tester) async {
      random = 0;
      slept = Duration.zero;
      venue = FakeVenue()..approve();
      players = FakePlayers();
      final start = tester.binding.clock.now();
      venue.now = () => tester.binding.clock.now().difference(start);
      controller = ListeningController(
        service: venue,
        firstToken: tokenNamed('first'),
        newPlayer: players.create,
        now: venue.now,
        wallTime: () => tester.binding.clock.now().add(slept),
        random: () => random,
      );
      venue.token = tokenNamed('renewed');
      await controller.play();
      await body(tester);
      controller.dispose();
    });
  }

  Matcher readyWith(JoinProblem? problem) => isA<ListeningReady>().having((s) => s.problem, 'problem', problem);
  Matcher endedWith(JoinProblem problem) => isA<ListeningEnded>().having((s) => s.problem, 'problem', problem);
  Matcher playing({bool hasProgram = false, bool isReconnecting = false}) => isA<ListeningPlaying>()
      .having((s) => s.hasProgram, 'hasProgram', hasProgram)
      .having((s) => s.isReconnecting, 'isReconnecting', isReconnecting);

  Future<void> end(WidgetTester tester, [PlayerEnd end = PlayerEnd.lost]) async {
    players.created.last.emit(PlayerEnded(end));
    await tester.pump();
  }

  /// The seconds after the start at which the app asked the event service.
  List<double> requestTimes() => [for (final time in venue.checkTimes) time.inMilliseconds / 1000];

  group('renewal', () {
    session('asks for a new token every 5 minutes', (tester) async {
      await tester.pump(const Duration(minutes: 5) - const Duration(seconds: 1));
      expect(venue.tokens, 0);
      await tester.pump(const Duration(seconds: 1));
      expect(venue.tokens, 1);
      await tester.pump(const Duration(minutes: 5));
      expect(venue.tokens, 2);

      expect(controller.state, playing());
      expect(players.created, hasLength(1), reason: 'a renewal does not interrupt the program');
      expect(players.created.single.stops, 0);
    });

    for (final MapEntry(key: error, value: problem) in accessEnds.entries) {
      session('ends the program for good after ${error.name}', (tester) async {
        venue.challenge = EventApiException(error, null);
        await tester.pump(const Duration(minutes: 5));

        expect(controller.state, endedWith(problem));
        expect(players.created.single.stops, 1);
        await tester.pump(const Duration(hours: 1));
        expect(venue.challenges, 1);
        expect(players.created, hasLength(1));
      });
    }

    for (final error in [...temporary, const EventApiException(EventError.badSignature, null)]) {
      session('keeps playing after $error', (tester) async {
        players.created.single.emit(const ProgramChanged(isAudible: true));
        venue.challenge = error;
        await tester.pump(const Duration(minutes: 5));
        await tester.pump(const Duration(seconds: 29));
        expect(venue.challenges, 1);
        await tester.pump(const Duration(seconds: 1));
        expect(venue.challenges, 2);
        expect(controller.state, playing(hasProgram: true));

        venue.approve();
        await tester.pump(const Duration(seconds: 30));
        expect(venue.tokens, 1);
        await tester.pump(const Duration(minutes: 4));
        expect(venue.tokens, 1);
      });
    }

    for (final pause in const [Duration(seconds: 60), null]) {
      session('waits after a rate limit with the pause $pause', (tester) async {
        venue.challenge = EventApiException(EventError.challengeRateLimited, pause);
        await tester.pump(const Duration(minutes: 5));
        await tester.pump(const Duration(seconds: 59));
        expect(venue.challenges, 1);
        expect(controller.state, playing());
        await tester.pump(const Duration(seconds: 1));
        expect(venue.challenges, 2);
      });
    }

    session('never asks in a tight loop', (tester) async {
      venue.token = ListenerToken(
        token: 'short',
        liveKitUrl: Uri.parse('wss://livekit.venue.test'),
        validFor: Duration.zero,
        refreshAfter: Duration.zero,
      );
      await tester.pump(const Duration(minutes: 5));
      await tester.pump(const Duration(seconds: 60));

      expect(venue.tokens, 3);
    });

    session('stops with the program', (tester) async {
      await controller.stop();
      await tester.pump(const Duration(hours: 1));

      expect(venue.challenges, 0);
    });

    session('a late answer does not change a stopped program', (tester) async {
      venue.hold = Completer<void>();
      venue.challenge = const EventApiException(EventError.revoked, null);
      await tester.pump(const Duration(minutes: 5));
      await controller.stop();
      venue.hold!.complete();
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(null));
      expect(venue.challenges, 1);
    });
  });

  group('rejoining', () {
    for (final reason in [PlayerEnd.lost, PlayerEnd.removed]) {
      session('joins again with a new token after ${reason.name}', (tester) async {
        players.created.single.emit(const ProgramChanged(isAudible: true));
        players.onPlay = (player) async => player.emit(const ProgramChanged(isAudible: true));
        await end(tester, reason);

        expect(players.created.map((player) => player.token!.token), ['first', 'renewed']);
        expect(players.created.map((player) => player.stops), [1, 0]);
        expect(controller.state, playing(hasProgram: true));
      });
    }

    session('shows the interruption until the phone is back', (tester) async {
      players.created.single.emit(const ProgramChanged(isAudible: true));
      venue.hold = Completer<void>();
      await end(tester);
      expect(controller.state, playing(isReconnecting: true));

      venue.hold!.complete();
      await tester.pump();
      expect(controller.state, playing());
    });

    session('closes the old session before the new one', (tester) async {
      players.created.single.holdStop = Completer<void>();
      await end(tester);
      expect(players.created, hasLength(1));

      players.created.single.holdStop!.complete();
      await tester.pump();
      expect(players.created, hasLength(2));
    });

    session('tries less often over time', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(seconds: 130));
      expect(requestTimes(), [0, 2, 7, 17, 37, 67, 97, 127]);
      expect(controller.state, playing(isReconnecting: true));
    });

    session('comes back within 30 minutes', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(minutes: 29));
      venue.approve();
      await tester.pump(const Duration(seconds: 30));

      expect(controller.state, playing());
      expect(players.created, hasLength(2));
    });

    session('gives up after 30 minutes until the next tap on Play', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(minutes: 30) - const Duration(seconds: 1));
      expect(controller.state, playing(isReconnecting: true));
      await tester.pump(const Duration(seconds: 1));
      expect(controller.state, readyWith(JoinProblem.connectionLost));

      venue.approve();
      final challenges = venue.challenges;
      await tester.pump(const Duration(hours: 3));
      expect(venue.challenges, challenges);
      expect(players.created, hasLength(1));
      await controller.play();
      expect(controller.state, playing());
    });

    session('gives up when the phone slept for too long', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      venue.approve();
      slept = const Duration(minutes: 30);
      await tester.pump(const Duration(seconds: 2));

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(venue.challenges, 1);
      expect(players.created, hasLength(1));
    });

    session('counts the sleep during the attempts of the player', (tester) async {
      players.created.single.emit(const ConnectionChanged(isReconnecting: true));
      slept = const Duration(minutes: 30);
      await end(tester);

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(venue.challenges, 0);
    });

    session('does not play when the player returns after 30 minutes', (tester) async {
      final player = players.created.single..emit(const ConnectionChanged(isReconnecting: true));
      slept = const Duration(minutes: 30);
      player.emit(const ConnectionChanged(isReconnecting: false));
      await tester.pump();

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(player.stops, 1);
    });

    session('counts each interruption of a steady session on its own', (tester) async {
      final player = players.created.single;
      for (var i = 0; i < 2; i++) {
        player.emit(const ConnectionChanged(isReconnecting: true));
        slept += const Duration(minutes: 20);
        player.emit(const ConnectionChanged(isReconnecting: false));
        await tester.pump(const Duration(minutes: 1));
        expect(controller.state, playing());
      }
    });

    session('joins no room after a sleep during the token request', (tester) async {
      venue.hold = Completer<void>();
      await end(tester);
      slept = const Duration(minutes: 30);
      venue.hold!.complete();
      await tester.pump();

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(players.created, hasLength(1));
    });

    session('leaves the room after a sleep while the player joins', (tester) async {
      final joined = Completer<void>();
      players.onPlay = (_) => joined.future;
      await end(tester);
      slept = const Duration(minutes: 30);
      joined.complete();
      await tester.pump();

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(players.created.map((player) => player.stops), [1, 1]);
      await tester.pump(const Duration(hours: 1));
      expect(venue.challenges, 1);
    });

    session('a report of the joining player does not lift the limit', (tester) async {
      final joined = Completer<void>();
      players.onPlay = (_) => joined.future;
      await end(tester);
      players.created.last.emit(const ConnectionChanged(isReconnecting: false));
      slept = const Duration(minutes: 30);
      joined.complete();
      await tester.pump();

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(players.created.map((player) => player.stops), [1, 1]);
    });

    session('a report of a failed player does not lift the limit', (tester) async {
      players.onPlay = (_) async => throw const VenueUnreachableException();
      await end(tester);
      players.created.last.emit(const ConnectionChanged(isReconnecting: false));
      players.onPlay = null;
      slept = const Duration(minutes: 30);
      await tester.pump(const Duration(seconds: 2));

      expect(controller.state, readyWith(JoinProblem.connectionLost));
      expect(venue.challenges, 1);
    });

    session('a tap on Play after the limit plays', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      slept = const Duration(minutes: 30);
      await tester.pump(const Duration(seconds: 2));
      venue.approve();
      await controller.play();

      expect(controller.state, playing());
    });

    session('an attempt that ends within the time plays', (tester) async {
      final joined = Completer<void>();
      players.onPlay = (_) => joined.future;
      await end(tester);
      slept = const Duration(minutes: 29);
      joined.complete();
      await tester.pump();

      expect(controller.state, playing());
    });

    session('a wall clock that moves back does not extend the time', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      slept = const Duration(hours: -2);
      await tester.pump(const Duration(minutes: 30));

      expect(controller.state, readyWith(JoinProblem.connectionLost));
    });

    session('short returns do not extend the time', (tester) async {
      await end(tester);
      for (var minute = 0; minute < 30; minute++) {
        await tester.pump(const Duration(seconds: 50));
        if (controller.state case ListeningPlaying(isReconnecting: false)) {
          await end(tester);
        }
        await tester.pump(const Duration(seconds: 10));
      }

      expect(controller.state, readyWith(JoinProblem.connectionLost));
    });

    session('a steady session starts the time over', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(minutes: 29));
      venue.approve();
      await tester.pump(const Duration(seconds: 90));
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(minutes: 29));

      expect(controller.state, playing(isReconnecting: true));
    });

    session('spreads the phones of a venue', (tester) async {
      random = 1;
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(seconds: 60));

      expect(requestTimes(), [0, 1, 3.5, 8.5, 18.5, 33.5, 48.5]);
    });

    session('stays below the challenge limit when every session breaks at once', (tester) async {
      random = 1;
      players.onPlay = (player) async => scheduleMicrotask(() => player.emit(const PlayerEnded(PlayerEnd.removed)));
      await end(tester);
      await tester.pump(const Duration(seconds: 59));

      // The event service allows 10 challenges in 60 seconds.
      expect(venue.challenges, 7);
    });

    session('starts over with short waits after a steady session', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(seconds: 17));
      venue.approve();
      await tester.pump(const Duration(seconds: 20));
      expect(controller.state, playing());

      await tester.pump(const Duration(seconds: 60));
      final challenges = venue.challenges;
      await end(tester);
      expect(venue.challenges, challenges + 1);
    });

    for (final error in temporary) {
      session('tries again after $error', (tester) async {
        venue.challenge = error;
        await end(tester);
        venue.approve();
        await tester.pump(const Duration(seconds: 2));

        expect(controller.state, playing());
      });
    }

    for (final error in const <Exception>[ProgramRefusedException(), VenueUnreachableException()]) {
      session('tries again when the room answers $error', (tester) async {
        players.onPlay = (_) async => throw error;
        await end(tester);
        expect(controller.state, playing(isReconnecting: true));
        players.onPlay = null;
        await tester.pump(const Duration(seconds: 2));

        expect(controller.state, playing());
        expect(players.created.map((player) => player.stops), [1, 1, 0]);
        expect(venue.tokens, 2, reason: 'each attempt proves the access again');
      });
    }

    for (final pause in const [Duration(seconds: 60), null]) {
      session('waits after a rate limit with the pause $pause', (tester) async {
        venue.challenge = EventApiException(EventError.challengeRateLimited, pause);
        await end(tester);
        await tester.pump(const Duration(seconds: 59));
        expect(venue.challenges, 1);
        expect(controller.state, playing(isReconnecting: true));
        await tester.pump(const Duration(seconds: 1));
        expect(venue.challenges, 2);
      });
    }

    for (final MapEntry(key: error, value: problem) in accessEnds.entries) {
      session('ends for good after ${error.name} between two attempts', (tester) async {
        venue.challenge = const VenueUnreachableException();
        await end(tester);
        venue.challenge = EventApiException(error, null);
        await tester.pump(const Duration(seconds: 2));
        expect(controller.state, endedWith(problem));

        await tester.pump(const Duration(hours: 1));
        expect(venue.challenges, 2);
        expect(players.created, hasLength(1));
      });
    }

    const lasting = <Exception, JoinProblem>{
      DeviceKeyException(DeviceKeyError.unsupported): JoinProblem.unsupportedPhone,
      EventApiException(EventError.badSignature, null): JoinProblem.failed,
    };
    for (final MapEntry(key: error, value: problem) in lasting.entries) {
      session('names $error instead of trying forever', (tester) async {
        venue.challenge = error;
        await end(tester);
        await tester.pump(const Duration(hours: 1));

        expect(controller.state, readyWith(problem));
        expect(venue.challenges, 1);
      });
    }

    session('does not fight another device for the access', (tester) async {
      await end(tester, PlayerEnd.displaced);
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(JoinProblem.usedElsewhere));
      expect(venue.challenges, 0);
    });

    session('a stop between two attempts ends the attempts', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await controller.stop();
      venue.approve();
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(null));
      expect(venue.challenges, 1);
      expect(players.created, hasLength(1));
    });

    session('a stop while the old session closes joins no room', (tester) async {
      players.created.single.holdStop = Completer<void>();
      await end(tester);
      final stopped = controller.stop();
      players.created.single.holdStop!.complete();
      await stopped;
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(null));
      expect(venue.challenges, 0);
      expect(players.created, hasLength(1));
    });

    session('a stop during a failing attempt ends the attempts', (tester) async {
      venue.hold = Completer<void>();
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await controller.stop();
      venue.hold!.complete();
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(null));
      expect(venue.challenges, 1);
    });

    session('starts over with short waits after a tap on Play', (tester) async {
      venue.challenge = const VenueUnreachableException();
      await end(tester);
      await tester.pump(const Duration(seconds: 17));
      await controller.stop();
      await controller.play();
      final challenges = venue.challenges;
      await end(tester);

      expect(venue.challenges, challenges + 1);
    });

    session('a stop during an attempt joins no room', (tester) async {
      venue.hold = Completer<void>();
      await end(tester);
      await controller.stop();
      venue.hold!.complete();
      await tester.pump(const Duration(hours: 1));

      expect(controller.state, readyWith(null));
      expect(players.created, hasLength(1));
    });

    session('renews the token after a return', (tester) async {
      await tester.pump(const Duration(minutes: 2));
      await end(tester);
      expect(venue.tokens, 1);
      await tester.pump(const Duration(minutes: 5) - const Duration(seconds: 1));
      expect(venue.tokens, 1);
      await tester.pump(const Duration(seconds: 1));
      expect(venue.tokens, 2);
    });
  });
}
