import 'dart:async';

import 'package:flutter/foundation.dart';

import 'device_key.dart';
import 'event_client.dart';
import 'join_exceptions.dart';
import 'join_link.dart';
import 'join_service.dart';

// Waiting rules of docs/contracts/join-link-v0.md.
const _checkInterval = Duration(seconds: 15);
const _checkWindow = Duration(seconds: 60);
const _maxChecksPerWindow = 5;

/// Every rate window of the event service lasts 60 seconds.
const _defaultPause = Duration(seconds: 60);

/// Why the join flow stopped or stalls. The screen names each one.
enum JoinProblem {
  brokenLink,
  updateNeeded,
  unreachable,
  certificate,
  wrongVenue,
  unsupportedPhone,
  lockedPhone,
  unknownEvent,
  revoked,
  eventEnded,
  requestExpired,
  busy,
  notReady,
  failed,
}

/// Problems that can end without the listener. The waiting goes on.
const _temporaryProblems = {JoinProblem.unreachable, JoinProblem.lockedPhone, JoinProblem.busy, JoinProblem.notReady};

/// One step of the join flow.
sealed class JoinState {
  const JoinState();
}

/// No venue. The listener can open a link.
class JoinIdle extends JoinState {
  const JoinIdle({this.problem, this.link});

  final JoinProblem? problem;

  /// The link of the last attempt. The listener can try it again.
  final JoinLink? link;
}

/// A link waits for the consent of the listener. The app has not connected.
class JoinConfirming extends JoinState {
  const JoinConfirming(this.link);

  final JoinLink link;
}

/// The app fetches the venue certificate and asks for admission.
class JoinConnecting extends JoinState {
  const JoinConnecting();
}

/// The listener shows [code] to staff and waits for the approval.
class JoinWaiting extends JoinState {
  const JoinWaiting({required this.code, required this.canCheck, this.problem});

  final String code;

  /// Whether the listener may start a check now.
  final bool canCheck;

  /// The temporary problem of the last check.
  final JoinProblem? problem;
}

/// Staff approved this phone, and the app holds a listener token.
class JoinAdmitted extends JoinState {
  const JoinAdmitted(this.token);

  final ListenerToken token;
}

/// Runs the join flow from a link to a listener token.
///
/// All times come from [now], a monotonic clock. The phone clock plays no
/// part.
class JoinController extends ChangeNotifier {
  JoinController({required this._connect, Duration Function()? now}) : _now = now ?? _startClock();

  final JoinConnector _connect;
  final Duration Function() _now;

  /// One limit per venue address. It outlasts every flow, so a new attempt
  /// brings no extra checks. The listener confirmed each address.
  final Map<String, _CheckLimit> _limits = {};

  JoinState _state = const JoinIdle();
  JoinState get state => _state;

  /// Counts the flows. A late answer of an older flow changes nothing.
  int _flow = 0;
  bool _isVisible = true;
  Timer? _timer;
  _Waiting? _waiting;

  /// Reads a link from the camera app or from the text field.
  void open(String text) {
    _stop();
    try {
      _publish(JoinConfirming(JoinLink.parse(text.trim())));
    } on UnsupportedJoinLinkException {
      _publish(const JoinIdle(problem: JoinProblem.updateNeeded));
    } on BrokenJoinLinkException {
      _publish(const JoinIdle(problem: JoinProblem.brokenLink));
    }
  }

  /// Connects to the venue after the listener confirmed the address of
  /// [shown]. Another link may have arrived since the screen drew it. The
  /// consent then does not count.
  Future<void> confirm(JoinLink shown) async {
    final state = _state;
    if (state is! JoinConfirming || !identical(state.link, shown)) {
      return;
    }
    final link = state.link;
    final flow = _flow;
    _publish(const JoinConnecting());
    try {
      final service = await _connect(link);
      if (flow != _flow) {
        return;
      }
      final receipt = await service.requestAdmission();
      if (flow != _flow) {
        return;
      }
      _waiting = _Waiting(
        link: link,
        service: service,
        limit: _limits.putIfAbsent(link.address, _CheckLimit.new),
        code: receipt.code,
        start: _now(),
        expiresIn: receipt.expiresIn,
      );
      _continueWaiting();
    } on Exception catch (error) {
      if (flow == _flow) {
        _end(_problemOf(error), link);
      }
    }
  }

  /// Offers the link of the last attempt again.
  void retry() {
    final state = _state;
    if (state is JoinIdle && state.link != null) {
      _stop();
      _publish(JoinConfirming(state.link!));
    }
  }

  /// Checks for the approval at once, when a check is left.
  Future<void> checkNow() async {
    final waiting = _waiting;
    if (waiting != null && waiting.canCheck(_now())) {
      await _check(waiting);
    }
  }

  /// Leaves the flow.
  void cancel() {
    _stop();
    _publish(const JoinIdle());
  }

  /// The app checks for the approval only while it is visible.
  void setVisible(bool visible) {
    _isVisible = visible;
    _timer?.cancel();
    if (visible && _waiting != null) {
      _continueWaiting();
    }
  }

  @override
  void dispose() {
    _stop();
    super.dispose();
  }

  /// Ends the waiting, starts a due check, or sleeps until one is due.
  void _continueWaiting() {
    final waiting = _waiting;
    if (waiting == null) {
      return;
    }
    _timer?.cancel();
    final now = _now();
    if (now >= waiting.deadline) {
      _end(JoinProblem.requestExpired, waiting.link);
      return;
    }
    if (_isVisible && now >= waiting.nextCheck && waiting.canCheck(now)) {
      unawaited(_check(waiting));
      return;
    }
    _publish(JoinWaiting(code: waiting.code, canCheck: waiting.canCheck(now), problem: waiting.problem));
    if (_isVisible) {
      _timer = Timer(waiting.nextChange(now) - now, _continueWaiting);
    }
  }

  Future<void> _check(_Waiting waiting) async {
    final flow = _flow;
    waiting.startCheck(_now());
    _continueWaiting();
    JoinProblem? problem;
    Duration? pause;
    try {
      final token = await waiting.service.requestToken(await waiting.service.requestChallenge());
      if (flow == _flow) {
        _stop();
        _publish(JoinAdmitted(token));
      }
      return;
    } on EventApiException catch (error) {
      problem = error.error == EventError.noAdmission ? null : _problemOf(error);
      pause = problem == JoinProblem.busy ? error.retryAfter ?? _defaultPause : null;
    } on Exception catch (error) {
      problem = _problemOf(error);
    }
    if (flow != _flow) {
      return;
    }
    if (problem != null && !_temporaryProblems.contains(problem)) {
      _end(problem, waiting.link);
      return;
    }
    waiting.endCheck(_now(), problem, pause);
    _continueWaiting();
  }

  void _end(JoinProblem problem, JoinLink link) {
    _stop();
    _publish(JoinIdle(problem: problem, link: link));
  }

  void _stop() {
    _flow++;
    _timer?.cancel();
    _waiting = null;
  }

  void _publish(JoinState state) {
    _state = state;
    notifyListeners();
  }

  static Duration Function() _startClock() {
    final clock = Stopwatch()..start();
    return () => clock.elapsed;
  }
}

/// The checks that the app may still send to one venue (docs/contracts/join-link-v0.md).
class _CheckLimit {
  final List<Duration> _checks = [];
  Duration _pauseEnd = Duration.zero;

  /// The first moment that allows a check.
  Duration get available =>
      _checks.length < _maxChecksPerWindow ? _pauseEnd : _later(_checks.first + _checkWindow, _pauseEnd);

  void addCheck(Duration now) {
    _checks.add(now);
    if (_checks.length > _maxChecksPerWindow) {
      _checks.removeAt(0);
    }
  }

  void pauseUntil(Duration end) => _pauseEnd = _later(_pauseEnd, end);
}

Duration _later(Duration a, Duration b) => a > b ? a : b;

/// Times of one open admission request.
class _Waiting {
  _Waiting({
    required this.link,
    required this.service,
    required this.limit,
    required this.code,
    required Duration start,
    required Duration expiresIn,
  }) : deadline = start + expiresIn,
       nextCheck = start + _checkInterval;

  final JoinLink link;
  final JoinService service;
  final _CheckLimit limit;
  final String code;
  final Duration deadline;
  Duration nextCheck;
  JoinProblem? problem;
  bool _isChecking = false;

  bool canCheck(Duration now) => !_isChecking && now >= limit.available && now < deadline;

  /// The next moment at which the state changes without an answer.
  Duration nextChange(Duration now) => [
    deadline,
    if (!_isChecking) ...[nextCheck, limit.available],
  ].where((time) => time > now).reduce((a, b) => a < b ? a : b);

  void startCheck(Duration now) {
    _isChecking = true;
    limit.addCheck(now);
  }

  void endCheck(Duration now, JoinProblem? result, Duration? pause) {
    _isChecking = false;
    problem = result;
    if (pause != null) {
      limit.pauseUntil(now + pause);
    }
    final regular = now + _checkInterval;
    nextCheck = _later(regular, limit.available);
  }
}

JoinProblem _problemOf(Exception error) => switch (error) {
  VenueUnreachableException() => JoinProblem.unreachable,
  VenueCertificateException() => JoinProblem.certificate,
  VenueFingerprintException() => JoinProblem.wrongVenue,
  DeviceKeyException(error: DeviceKeyError.unsupported) => JoinProblem.unsupportedPhone,
  DeviceKeyException(error: DeviceKeyError.locked) => JoinProblem.lockedPhone,
  EventApiException(:final error) => _problemOfCode(error),
  _ => JoinProblem.failed,
};

JoinProblem _problemOfCode(EventError error) => switch (error) {
  EventError.unknownEvent => JoinProblem.unknownEvent,
  EventError.revoked => JoinProblem.revoked,
  EventError.admissionExpired => JoinProblem.eventEnded,
  EventError.rateLimited || EventError.challengeRateLimited || EventError.challengeFailures => JoinProblem.busy,
  // A used challenge or nonce needs a new one. The next check brings it.
  EventError.challengeInvalid ||
  EventError.challengeReplayed ||
  EventError.internal ||
  EventError.tooManyOpenRequests ||
  EventError.tooManyChallenges ||
  EventError.codeSpaceExhausted ||
  EventError.venueTimeUnavailable ||
  EventError.clockOffset => JoinProblem.notReady,
  _ => JoinProblem.failed,
};
