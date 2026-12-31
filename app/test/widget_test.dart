import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:listener/main.dart';

import 'join/fake_venue.dart';
import 'listen/fake_player.dart';

void main() {
  late FakeVenue venue;
  setUp(() => venue = FakeVenue());

  /// Sends a link the way the engine does while the app runs.
  Future<void> pushLink(WidgetTester tester, String link) async {
    final call = MethodCall('pushRouteInformation', {'location': link, 'state': null});
    await tester.binding.defaultBinaryMessenger.handlePlatformMessage(
      'flutter/navigation',
      const JSONMethodCodec().encodeMethodCall(call),
      (_) {},
    );
    await tester.pump();
  }

  Finder address() => find.text('events.venue.test:8443');

  testWidgets('home screen shows the app name and not-joined status', (tester) async {
    await tester.pumpWidget(ListenerApp(connect: venue.connect, newPlayer: FakePlayers().create));

    expect(find.text('Elysium'), findsOneWidget);
    expect(find.text('Not joined to an event'), findsOneWidget);
  });

  testWidgets('a link that starts the app waits for the consent', (tester) async {
    tester.platformDispatcher.defaultRouteNameTestValue = testLink;
    addTearDown(tester.platformDispatcher.clearDefaultRouteNameTestValue);
    await tester.pumpWidget(ListenerApp(connect: venue.connect, newPlayer: FakePlayers().create));

    expect(address(), findsOneWidget);
    expect(venue.connects, 0);
    expect(tester.takeException(), isNull);
  });

  testWidgets('a link that reaches the running app waits for the consent', (tester) async {
    await tester.pumpWidget(ListenerApp(connect: venue.connect, newPlayer: FakePlayers().create));
    await pushLink(tester, testLink);

    expect(address(), findsOneWidget);
    expect(venue.connects, 0);
    expect(tester.takeException(), isNull);
  });

  testWidgets('leads from an app link to the admission', (tester) async {
    venue.challenge = Uint8List(32);
    await tester.pumpWidget(ListenerApp(connect: venue.connect, newPlayer: FakePlayers().create));
    await pushLink(tester, testLink);
    for (final label in ['Connect', 'Check now']) {
      await tester.tap(find.text(label));
      await tester.pump();
      await tester.pump();
    }

    expect(find.text('Staff approved this phone'), findsOneWidget);
    expect((venue.connects, venue.admissions, venue.challenges, venue.tokens), (1, 1, 1, 1));
  });

  testWidgets('ignores a route that is no join link', (tester) async {
    await tester.pumpWidget(ListenerApp(connect: venue.connect, newPlayer: FakePlayers().create));
    await pushLink(tester, '/settings');

    expect(find.byType(TextField), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('checks for the approval only while the app is visible', (tester) async {
    final start = tester.binding.clock.now();
    await tester.pumpWidget(
      ListenerApp(
        connect: venue.connect,
        newPlayer: FakePlayers().create,
        now: () => tester.binding.clock.now().difference(start),
      ),
    );
    await pushLink(tester, testLink);
    await tester.tap(find.text('Connect'));
    await tester.pump();
    void enter(List<AppLifecycleState> states) => states.forEach(tester.binding.handleAppLifecycleStateChanged);

    enter([AppLifecycleState.inactive]);
    await tester.pump(const Duration(seconds: 15));
    expect(venue.challenges, 1);
    enter([AppLifecycleState.hidden, AppLifecycleState.paused]);
    await tester.pump(const Duration(minutes: 5));
    expect(venue.challenges, 1);
    enter([AppLifecycleState.hidden, AppLifecycleState.inactive, AppLifecycleState.resumed]);
    await tester.pump();
    expect(venue.challenges, 2);
    await tester.pumpWidget(const SizedBox());
  });
}
