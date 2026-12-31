import 'dart:async';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/device_key.dart';
import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_controller.dart';
import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/join_link.dart';
import 'package:listener/join/join_service.dart';

import 'test_venue.dart';

final testLink =
    'elysium://join?v=0&e=$testEventId&a=events.venue.test:8443&f=${encodeBinary(List.generate(32, (i) => i))}';

const _refused = EventApiException(EventError.noAdmission, null);

/// A venue whose answers the test sets. Each answer is a value or an
/// exception to throw.
class FakeVenue implements JoinService {
  Object connection = 0;
  Object receipt = const AdmissionReceipt(code: '012345', expiresIn: Duration(hours: 1));
  Object challenge = _refused;
  Object token = ListenerToken(
    token: 'secret',
    liveKitUrl: Uri.parse('wss://livekit.venue.test'),
    validFor: const Duration(minutes: 10),
    refreshAfter: const Duration(minutes: 5),
  );
  Completer<void>? hold;
  int connects = 0;
  int admissions = 0;
  int challenges = 0;
  int tokens = 0;
  final List<Uint8List> answered = [];

  /// Reads the clock at each check.
  Duration Function() now = () => Duration.zero;
  final List<Duration> checkTimes = [];

  Future<JoinService> connect(JoinLink link) async {
    connects++;
    await hold?.future;
    _answer<int>(connection);
    return this;
  }

  @override
  Future<AdmissionReceipt> requestAdmission() async {
    admissions++;
    return _answer(receipt);
  }

  @override
  Future<Uint8List> requestChallenge() async {
    challenges++;
    checkTimes.add(now());
    await hold?.future;
    return _answer(challenge);
  }

  @override
  Future<ListenerToken> requestToken(Uint8List challenge) async {
    tokens++;
    answered.add(challenge);
    return _answer(token);
  }

  T _answer<T>(Object value) => value is Exception ? throw value : value as T;
}

void main() {
  late FakeVenue venue;
  late JoinController controller;

  /// Runs [body] with a clock that only `tester.pump` moves.
  void flow(String name, Future<void> Function(WidgetTester tester) body) {
    testWidgets(name, (tester) async {
      venue = FakeVenue();
      final start = tester.binding.clock.now();
      venue.now = () => tester.binding.clock.now().difference(start);
      controller = JoinController(connect: venue.connect, now: venue.now);
      await body(tester);
      controller.dispose();
    });
  }

  Future<JoinWaiting> startWaiting(WidgetTester tester) async {
    controller.open(testLink);
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();
    return controller.state as JoinWaiting;
  }

  Matcher idleWith(JoinProblem? problem) => isA<JoinIdle>().having((s) => s.problem, 'problem', problem);
  Matcher waitingWith(JoinProblem? problem) => isA<JoinWaiting>().having((s) => s.problem, 'problem', problem);

  flow('connects only after the listener confirms the address', (tester) async {
    controller.open(testLink);
    await tester.pump(const Duration(minutes: 1));

    expect(controller.state, isA<JoinConfirming>().having((s) => s.link.address, 'address', 'events.venue.test:8443'));
    expect(venue.connects, 0);
  });

  flow('names a broken link and a link that needs an update', (tester) async {
    controller.open('https://example.test');
    expect(controller.state, idleWith(JoinProblem.brokenLink));

    controller.open('elysium://join?v=1');
    expect(controller.state, idleWith(JoinProblem.updateNeeded));
  });

  flow('ignores spaces around a pasted link', (tester) async {
    controller.open('  $testLink\n');

    expect(controller.state, isA<JoinConfirming>());
  });

  flow('shows the code and checks every 15 seconds', (tester) async {
    final state = await startWaiting(tester);

    expect(state.code, '012345');
    expect(state.canCheck, isTrue);
    expect(venue.challenges, 0);
    await tester.pump(const Duration(seconds: 14));
    expect(venue.challenges, 0);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 1);
    await tester.pump(const Duration(seconds: 15));
    expect(venue.challenges, 2);
    expect(controller.state, waitingWith(null));
  });

  flow('becomes admitted once staff approve', (tester) async {
    await startWaiting(tester);
    final challenge = Uint8List.fromList(List.generate(32, (i) => i));
    venue.challenge = challenge;
    await tester.pump(const Duration(seconds: 15));

    expect(controller.state, isA<JoinAdmitted>().having((s) => s.token.token, 'token', 'secret'));
    expect(venue.answered, [challenge]);
    await tester.pump(const Duration(minutes: 5));
    expect((venue.challenges, venue.tokens), (1, 1));
  });

  flow('a manual check restarts the 15 seconds', (tester) async {
    await startWaiting(tester);
    await tester.pump(const Duration(seconds: 10));
    unawaited(controller.checkNow());
    await tester.pump();
    expect(venue.challenges, 1);

    await tester.pump(const Duration(seconds: 14));
    expect(venue.challenges, 1);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 2);
  });

  flow('sends at most 5 checks within any 60 seconds', (tester) async {
    await startWaiting(tester);
    for (var second = 0; second < 300; second++) {
      unawaited(controller.checkNow());
      await tester.pump(const Duration(seconds: 1));
    }

    final checks = venue.checkTimes;
    for (final first in checks) {
      final inWindow = checks.where((time) => time >= first && time - first < const Duration(seconds: 60));
      expect(inWindow.length, lessThanOrEqualTo(5));
    }
    // The limit also leaves no allowed check unused.
    expect(checks, [
      for (var minute = 0; minute < 5; minute++)
        for (var second = 0; second < 5; second++) Duration(minutes: minute, seconds: second),
      const Duration(minutes: 5),
    ]);
  });

  flow('disables the button while no check is left and enables it again', (tester) async {
    await startWaiting(tester);
    for (var i = 0; i < 5; i++) {
      unawaited(controller.checkNow());
      await tester.pump(const Duration(milliseconds: 10));
    }
    expect((controller.state as JoinWaiting).canCheck, isFalse);

    await tester.pump(const Duration(seconds: 61));
    expect((controller.state as JoinWaiting).canCheck, isTrue);
  });

  flow('a new attempt keeps the check limit', (tester) async {
    await startWaiting(tester);
    for (var i = 0; i < 5; i++) {
      unawaited(controller.checkNow());
      await tester.pump();
    }
    controller.cancel();
    final state = await startWaiting(tester);

    expect(state.canCheck, isFalse);
    unawaited(controller.checkNow());
    await tester.pump(const Duration(seconds: 59));
    expect(venue.challenges, 5);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 6);
  });

  flow('a new attempt keeps the pause of a rate limit', (tester) async {
    await startWaiting(tester);
    venue.challenge = const EventApiException(EventError.challengeFailures, Duration(seconds: 90));
    unawaited(controller.checkNow());
    await tester.pump();
    controller.cancel();
    final state = await startWaiting(tester);

    expect(state.canCheck, isFalse);
    await tester.pump(const Duration(seconds: 89));
    expect(venue.challenges, 1);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 2);
  });

  flow('the pause of one venue stops no other venue', (tester) async {
    await startWaiting(tester);
    venue.challenge = const EventApiException(EventError.challengeFailures, Duration(hours: 20));
    unawaited(controller.checkNow());
    await tester.pump();
    controller.open(testLink.replaceFirst('events.', 'other.'));
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();

    expect((controller.state as JoinWaiting).canCheck, isTrue);
  });

  flow('a pause outlasts a used-up check limit', (tester) async {
    await startWaiting(tester);
    for (var i = 0; i < 5; i++) {
      if (i == 4) {
        venue.challenge = const EventApiException(EventError.challengeFailures, Duration(seconds: 90));
      }
      unawaited(controller.checkNow());
      await tester.pump();
    }
    await tester.pump(const Duration(seconds: 89));
    expect(venue.challenges, 5);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 6);
  });

  flow('a second confirmation sends nothing', (tester) async {
    controller.open(testLink);
    final link = (controller.state as JoinConfirming).link;
    unawaited(controller.confirm(link));
    unawaited(controller.confirm(link));
    await tester.pump();
    unawaited(controller.confirm(link));
    await tester.pump();

    expect((venue.connects, venue.admissions), (1, 1));
  });

  flow('a consent counts only for the address on the screen', (tester) async {
    controller.open(testLink);
    final shown = (controller.state as JoinConfirming).link;
    controller.open(testLink.replaceFirst('events.', 'other.'));
    await controller.confirm(shown);
    await tester.pump();

    expect(venue.connects, 0);
    expect(controller.state, isA<JoinConfirming>().having((s) => s.link.address, 'address', 'other.venue.test:8443'));
  });

  flow('runs one check at a time', (tester) async {
    await startWaiting(tester);
    venue.hold = Completer();
    unawaited(controller.checkNow());
    await tester.pump();
    expect((controller.state as JoinWaiting).canCheck, isFalse);
    unawaited(controller.checkNow());
    await tester.pump(const Duration(seconds: 20));
    expect(venue.challenges, 1);

    venue.hold!.complete();
    venue.hold = null;
    await tester.pump();
    expect((controller.state as JoinWaiting).canCheck, isTrue);
  });

  flow('waits as long as a rate limit asks', (tester) async {
    await startWaiting(tester);
    venue.challenge = const EventApiException(EventError.challengeFailures, Duration(seconds: 90));
    await tester.pump(const Duration(seconds: 15));
    expect(controller.state, waitingWith(JoinProblem.busy));
    expect((controller.state as JoinWaiting).canCheck, isFalse);

    unawaited(controller.checkNow());
    await tester.pump(const Duration(seconds: 89));
    expect(venue.challenges, 1);
    venue.challenge = _refused;
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 2);
    expect(controller.state, waitingWith(null));
  });

  flow('waits one minute after a rate limit without a time', (tester) async {
    await startWaiting(tester);
    venue.challenge = const EventApiException(EventError.challengeRateLimited, null);
    await tester.pump(const Duration(seconds: 15));

    await tester.pump(const Duration(seconds: 59));
    expect(venue.challenges, 1);
    await tester.pump(const Duration(seconds: 1));
    expect(venue.challenges, 2);
  });

  flow('ends the waiting when the request expires', (tester) async {
    venue.receipt = const AdmissionReceipt(code: '012345', expiresIn: Duration(seconds: 40));
    await startWaiting(tester);
    await tester.pump(const Duration(seconds: 40));

    expect(controller.state, idleWith(JoinProblem.requestExpired));
    final checks = venue.challenges;
    await tester.pump(const Duration(minutes: 5));
    expect(venue.challenges, checks);
  });

  flow('checks only while the app is visible', (tester) async {
    await startWaiting(tester);
    controller.setVisible(false);
    await tester.pump(const Duration(minutes: 5));
    expect(venue.challenges, 0);

    controller.setVisible(true);
    await tester.pump();
    expect(venue.challenges, 1);
    await tester.pump(const Duration(seconds: 15));
    expect(venue.challenges, 2);
  });

  flow('an answer in the background starts no new check', (tester) async {
    await startWaiting(tester);
    venue.hold = Completer();
    unawaited(controller.checkNow());
    await tester.pump();
    controller.setVisible(false);
    venue.hold!.complete();
    venue.hold = null;
    await tester.pump(const Duration(minutes: 5));

    expect(venue.challenges, 1);
  });

  flow('notices the expiry after a long time in the background', (tester) async {
    await startWaiting(tester);
    controller.setVisible(false);
    await tester.pump(const Duration(hours: 2));
    controller.setVisible(true);
    await tester.pump();

    expect(controller.state, idleWith(JoinProblem.requestExpired));
    expect(venue.challenges, 0);
  });

  const temporary = <Exception, JoinProblem>{
    VenueUnreachableException(): JoinProblem.unreachable,
    EventApiException(EventError.venueTimeUnavailable, null): JoinProblem.notReady,
    EventApiException(EventError.clockOffset, null): JoinProblem.notReady,
    EventApiException(EventError.tooManyChallenges, null): JoinProblem.notReady,
    EventApiException(EventError.internal, null): JoinProblem.notReady,
    EventApiException(EventError.challengeInvalid, null): JoinProblem.notReady,
    DeviceKeyException(DeviceKeyError.locked): JoinProblem.lockedPhone,
  };
  for (final MapEntry(key: error, value: problem) in temporary.entries) {
    flow('keeps waiting after $error', (tester) async {
      await startWaiting(tester);
      venue.challenge = error;
      await tester.pump(const Duration(seconds: 15));
      expect(controller.state, waitingWith(problem));

      venue.challenge = Uint8List(32);
      await tester.pump(const Duration(seconds: 15));
      expect(controller.state, isA<JoinAdmitted>());
    });
  }

  const permanent = <Exception, JoinProblem>{
    EventApiException(EventError.revoked, null): JoinProblem.revoked,
    EventApiException(EventError.admissionExpired, null): JoinProblem.eventEnded,
    EventApiException(EventError.unknownEvent, null): JoinProblem.unknownEvent,
    EventApiException(EventError.badSignature, null): JoinProblem.failed,
    EventApiException(EventError.unknown, null): JoinProblem.failed,
    VenueCertificateException(): JoinProblem.certificate,
    VenueFingerprintException(): JoinProblem.wrongVenue,
    UnexpectedResponseException('x'): JoinProblem.failed,
    DeviceKeyException(DeviceKeyError.unsupported): JoinProblem.unsupportedPhone,
    DeviceKeyException(DeviceKeyError.noKey): JoinProblem.failed,
  };
  for (final MapEntry(key: error, value: problem) in permanent.entries) {
    flow('ends the waiting after $error', (tester) async {
      await startWaiting(tester);
      venue.challenge = error;
      await tester.pump(const Duration(seconds: 15));
      expect(controller.state, idleWith(problem));

      await tester.pump(const Duration(minutes: 5));
      expect(venue.challenges, 1);
    });
  }

  for (final MapEntry(key: error, value: problem) in {...temporary, ...permanent}.entries) {
    flow('names $error at the start', (tester) async {
      venue.connection = error;
      controller.open(testLink);
      unawaited(controller.confirm((controller.state as JoinConfirming).link));
      expect(controller.state, isA<JoinConnecting>());
      await tester.pump();

      expect(controller.state, idleWith(problem));
      expect(venue.admissions, 0);
    });
  }

  flow('names a rate limit of the admission request', (tester) async {
    venue.receipt = const EventApiException(EventError.rateLimited, Duration(seconds: 60));
    controller.open(testLink);
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();

    expect(controller.state, idleWith(JoinProblem.busy));
  });

  flow('offers the same link again after a problem', (tester) async {
    venue.connection = const VenueUnreachableException();
    controller.open(testLink);
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();
    controller.retry();

    expect(controller.state, isA<JoinConfirming>().having((s) => s.link.address, 'address', 'events.venue.test:8443'));
    expect(venue.connects, 1);
  });

  flow('retries nothing without a link', (tester) async {
    controller.open('broken');
    controller.retry();

    expect(controller.state, idleWith(JoinProblem.brokenLink));
  });

  flow('a cancelled flow ignores late answers', (tester) async {
    venue.hold = Completer();
    controller.open(testLink);
    unawaited(controller.confirm((controller.state as JoinConfirming).link));
    await tester.pump();
    controller.cancel();
    venue.hold!.complete();
    await tester.pump(const Duration(minutes: 5));

    expect(controller.state, idleWith(null));
    expect(venue.admissions, 0);
  });

  flow('a new link replaces the waiting', (tester) async {
    await startWaiting(tester);
    controller.open(testLink);
    await tester.pump(const Duration(minutes: 1));

    expect(controller.state, isA<JoinConfirming>());
    expect(venue.challenges, 0);
  });

  flow('a dispose during a call causes no error', (tester) async {
    venue.hold = Completer();
    final other = JoinController(connect: venue.connect, now: () => Duration.zero)..open(testLink);
    unawaited(other.confirm((other.state as JoinConfirming).link));
    other.dispose();
    venue.hold!.complete();
    await tester.pump();

    expect(tester.takeException(), isNull);
  });
}
