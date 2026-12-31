import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/join_controller.dart';
import 'package:listener/join/join_problem.dart';
import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/join_screen.dart';
import 'package:listener/join/step_widgets.dart';
import 'package:listener/listen/listening_step.dart';
import 'package:listener/listen/program_player.dart';

import '../listen/fake_player.dart';
import 'fake_venue.dart';

void main() {
  late FakeVenue venue;
  late JoinController controller;
  late FakePlayers players;

  Future<void> show(WidgetTester tester) async {
    venue = FakeVenue();
    players = FakePlayers();
    final start = tester.binding.clock.now();
    controller = JoinController(connect: venue.connect, now: () => tester.binding.clock.now().difference(start));
    addTearDown(controller.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: JoinScreen(
          controller: controller,
          buildListening: (admitted, onLeave) =>
              ListeningStep(admitted: admitted, newPlayer: players.create, onLeave: onLeave),
        ),
      ),
    );
  }

  Future<void> tap(WidgetTester tester, String label) async {
    await tester.tap(find.text(label));
    await tester.pump();
    await tester.pump();
  }

  Future<void> paste(WidgetTester tester, String link) async {
    await tester.enterText(find.byType(TextField), link);
    await tap(tester, 'Continue');
  }

  testWidgets('leads from a pasted link to the admission', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    expect(find.text('events.venue.test:8443'), findsOneWidget);
    expect(venue.connects, 0);

    await tap(tester, 'Connect');
    expect(find.text('012 345'), findsOneWidget);

    venue.challenge = Uint8List(32);
    await tap(tester, 'Check now');
    expect(find.text('Staff approved this phone'), findsOneWidget);
    expect(find.textContaining('secret'), findsNothing);
  });

  testWidgets('plays, stops, and leaves the program', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    venue.approve();
    await tap(tester, 'Check now');
    expect(players.created, isEmpty);

    await tap(tester, 'Play');
    expect(find.text('Waiting for the program'), findsOneWidget);
    final player = players.created.single..emit(const ProgramChanged(isAudible: true));
    await tester.pump();
    expect(find.text('The program is playing'), findsOneWidget);
    player.emit(const ConnectionChanged(isReconnecting: true));
    await tester.pump();
    expect(find.textContaining('tries again'), findsOneWidget);

    await tap(tester, 'Stop');
    expect(find.text('Play'), findsOneWidget);
    await tap(tester, 'Play');
    await tap(tester, 'Leave');
    expect(find.byType(TextField), findsOneWidget);
    expect(players.created.map((player) => player.stops), [1, 1]);
  });

  testWidgets('offers no new start after a revocation', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    venue.approve();
    await tap(tester, 'Check now');
    await tap(tester, 'Play');
    venue.challenge = const EventApiException(EventError.revoked, null);
    players.created.single.emit(const PlayerEnded(PlayerEnd.removed));
    await tester.pump();
    await tester.pump();

    expect(find.text(problemText(JoinProblem.revoked)), findsOneWidget);
    expect(find.text('Play'), findsNothing);
    await tap(tester, 'Leave');
    expect(find.byType(TextField), findsOneWidget);
  });

  testWidgets('locks the consent while the address changes', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    controller.open(testLink.replaceFirst('events.', 'other.'));
    // The tap reaches the screen that still shows the old address.
    await tester.tap(find.text('Connect'));
    await tester.pump();
    expect(venue.connects, 0);

    expect(find.text('other.venue.test:8443'), findsOneWidget);
    await tap(tester, 'Connect');
    await tester.pump(const Duration(milliseconds: 900));
    await tap(tester, 'Connect');
    expect(venue.connects, 0);
    await tester.pump(const Duration(milliseconds: 100));
    await tap(tester, 'Connect');
    expect(venue.connects, 1);
    controller.cancel();
  });

  testWidgets('cancel at the address connects nowhere', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Cancel');

    expect(find.byType(TextField), findsOneWidget);
    expect(venue.connects, 0);
  });

  testWidgets('cancel works while connecting and while waiting', (tester) async {
    await show(tester);
    venue.hold = Completer();
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    expect(find.byType(CircularProgressIndicator), findsOneWidget);
    await tap(tester, 'Cancel');
    expect(find.byType(TextField), findsOneWidget);

    venue.hold!.complete();
    venue.hold = null;
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    await tap(tester, 'Cancel');
    expect(find.byType(TextField), findsOneWidget);
  });

  testWidgets('disables the check button while no check is left', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    for (var i = 0; i < 5; i++) {
      await tap(tester, 'Check now');
    }

    final button = tester.widget<FilledButton>(find.widgetWithText(FilledButton, 'Check now'));
    expect(button.onPressed, isNull);
    controller.cancel();
  });

  testWidgets('reads the code digit by digit to a screen reader', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Connect');

    expect(find.bySemanticsLabel('0 1 2 3 4 5'), findsOneWidget);
    controller.cancel();
  });

  testWidgets('shows a temporary problem next to the code', (tester) async {
    await show(tester);
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    venue.challenge = const VenueUnreachableException();
    await tap(tester, 'Check now');

    expect(find.text('012 345'), findsOneWidget);
    expect(find.text(problemText(JoinProblem.unreachable)), findsOneWidget);
    controller.cancel();
  });

  testWidgets('offers a new attempt after a problem with the venue', (tester) async {
    await show(tester);
    venue.connection = const VenueCertificateException();
    await paste(tester, testLink);
    await tap(tester, 'Connect');
    expect(find.text(problemText(JoinProblem.certificate)), findsOneWidget);

    await tap(tester, 'Try again');
    expect(find.text('events.venue.test:8443'), findsOneWidget);
  });

  testWidgets('offers no new attempt after a broken link', (tester) async {
    await show(tester);
    await paste(tester, 'https://example.test');

    expect(find.text(problemText(JoinProblem.brokenLink)), findsOneWidget);
    expect(find.text('Try again'), findsNothing);
  });

  testWidgets('fits a small phone with large text', (tester) async {
    tester.view.physicalSize = const Size(320, 480);
    tester.view.devicePixelRatio = 1;
    tester.platformDispatcher.textScaleFactorTestValue = 3;
    addTearDown(tester.view.reset);
    addTearDown(tester.platformDispatcher.clearAllTestValues);
    await show(tester);
    controller.open(testLink);
    await tester.pump();
    expect(tester.takeException(), isNull);
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();
    await tester.pump();

    expect(tester.takeException(), isNull);
    expect(find.text('012 345'), findsOneWidget);
    controller.cancel();
  });

  const remedies = {
    JoinProblem.brokenLink: 'not a valid join link',
    JoinProblem.updateNeeded: 'Update the app',
    JoinProblem.unreachable: 'uses the network of the venue',
    JoinProblem.certificate: 'date of the phone may be wrong',
    JoinProblem.wrongVenue: 'Do not join',
    JoinProblem.unsupportedPhone: 'no secure hardware',
    JoinProblem.lockedPhone: 'Unlock the phone',
    JoinProblem.unknownEvent: 'does not know this event',
    JoinProblem.revoked: 'Staff ended the access',
    JoinProblem.eventEnded: 'access of this phone has ended',
    JoinProblem.requestExpired: 'request expired',
    JoinProblem.busy: 'too many requests',
    JoinProblem.notReady: 'cannot answer right now',
    JoinProblem.connectionLost: 'connection to the venue broke',
    JoinProblem.usedElsewhere: 'Another device uses',
    JoinProblem.failed: 'Something went wrong',
  };
  for (final problem in JoinProblem.values) {
    test('tells the listener about ${problem.name}', () {
      final matches = JoinProblem.values.where((other) => problemText(other).contains(remedies[problem]!));
      expect(matches, [problem]);
    });
  }

  test('distinguishes a forged venue from a network fault', () {
    expect(problemText(JoinProblem.wrongVenue), isNot(contains('network')));
  });
}
