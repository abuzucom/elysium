import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import '../join/event_client.dart';
import '../join/join_problem.dart';
import '../join/join_service.dart';
import 'program_player.dart';

/// One step of listening after staff approved the phone.
sealed class ListeningState {
  const ListeningState();
}

/// Nothing plays. The listener can start the program.
class ListeningReady extends ListeningState {
  const ListeningReady([this.problem]);

  /// Why the last session ended or did not start.
  final JoinProblem? problem;
}

class ListeningConnecting extends ListeningState {
  const ListeningConnecting();
}

/// The phone is in the event room.
class ListeningPlaying extends ListeningState {
  const ListeningPlaying({required this.hasProgram, required this.isReconnecting});

  /// Whether the venue sends the program right now.
  final bool hasProgram;
  final bool isReconnecting;
}

/// The access of this phone is over. Only a new admission helps.
class ListeningEnded extends ListeningState {
  const ListeningEnded(this.problem);

  final JoinProblem problem;
}

/// Problems that end the access for good.
const _accessEnds = {JoinProblem.revoked, JoinProblem.eventEnded, JoinProblem.unknownEvent};

/// Problems that can pass without the listener. A phone outside the network of
/// the venue can also meet a foreign certificate.
const _passingProblems = {
  JoinProblem.unreachable,
  JoinProblem.certificate,
  JoinProblem.lockedPhone,
  JoinProblem.busy,
  JoinProblem.notReady,
  JoinProblem.connectionLost,
};

/// The waits before each attempt to join again. The last one repeats. Seven
/// attempts fit into one minute at most. The event service allows ten.
const _rejoinWaits = [
  Duration.zero,
  Duration(seconds: 2),
  Duration(seconds: 5),
  Duration(seconds: 10),
  Duration(seconds: 20),
  Duration(seconds: 30),
];

/// A session of this length counts as steady. The next one starts over with
/// the shortest wait.
const _steadySession = Duration(seconds: 60);

/// How long the app tries to join again. The listener then starts the program
/// with a tap, so no sound returns unexpectedly hours later.
const _rejoinLimit = Duration(minutes: 30);

/// The shortest time between two token requests of a running session.
const _renewalPause = Duration(seconds: 30);

/// The wait after a rate limit that names none. The rate window of the event
/// service lasts as long.
const _rateLimitPause = Duration(seconds: 60);

/// Starts and stops the program for one admitted phone. A running program
/// survives an interruption of up to 30 minutes, unless the listener stops it
/// or the access ends.
class ListeningController extends ChangeNotifier {
  ListeningController({
    required this._service,
    required ListenerToken firstToken,
    required this._newPlayer,
    Duration Function()? now,
    DateTime Function()? wallTime,
    double Function()? random,
  }) : _token = firstToken,
       _now = now ?? _startClock(),
       _wallTime = wallTime ?? DateTime.now,
       _random = random ?? Random().nextDouble {
    _tokenTime = _now();
  }

  final JoinService _service;
  final ProgramPlayer Function() _newPlayer;
  final Duration Function() _now;

  /// Runs on while the phone sleeps. The monotonic clock can stand still.
  final DateTime Function() _wallTime;

  /// Spreads the phones of one venue after a common interruption.
  final double Function() _random;

  ListeningState _state = const ListeningReady();
  ListeningState get state => _state;

  ListenerToken _token;
  late Duration _tokenTime;

  /// Counts the sessions. A late answer of an older one changes nothing.
  int _session = 0;
  ProgramPlayer? _player;

  /// Completes when every earlier player gave the audio back. A new player
  /// would otherwise lose the audio to the end of an old one.
  Future<void> _closed = Future.value();

  /// Starts the next renewal or the next attempt to join again.
  Timer? _timer;
  int _attempts = 0;
  Duration _joinTime = Duration.zero;
  Duration _interruption = Duration.zero;
  late DateTime _interruptionWallTime;
  bool _hasProgram = false;
  bool _isReconnecting = false;

  /// Joins the event room and plays the program.
  Future<void> play() async {
    if (_state is! ListeningReady) {
      return;
    }
    final session = _startSession();
    _attempts = 0;
    _hasProgram = false;
    _isReconnecting = false;
    _publish(const ListeningConnecting());
    try {
      await _join(session, _freshToken);
    } on ProgramRefusedException {
      if (session == _session) {
        await _explainEnd();
      }
    } on Exception catch (error) {
      if (session == _session) {
        await _leave(_accessProblemOf(error));
      }
    }
  }

  /// Stops the program. The access of the phone stays.
  Future<void> stop() => _leave(null);

  @override
  void dispose() {
    _startSession();
    unawaited(_stopPlayer());
    super.dispose();
  }

  /// Ends every open step of the earlier session.
  int _startSession() {
    _timer?.cancel();
    return ++_session;
  }

  Future<void> _join(int session, Future<ListenerToken> Function() requestToken) async {
    final token = await requestToken();
    await _closed;
    if (session != _session) {
      return;
    }
    if (_isAttemptOverdue) {
      await _leave(JoinProblem.connectionLost);
      return;
    }
    final player = _newPlayer();
    _player = player;
    await player.play(token, _service.authority, (event) => _handle(session, event));
    if (session != _session) {
      return;
    }
    if (_isAttemptOverdue) {
      await _leave(JoinProblem.connectionLost);
      return;
    }
    _isReconnecting = false;
    _joinTime = _now();
    _publishPlaying();
    _planRenewal(session, _tokenTime + _token.refreshAfter - _now());
  }

  void _planRenewal(int session, Duration wait) =>
      _timer = Timer(_longer(wait, _renewalPause), () => unawaited(_renew(session)));

  /// Requests the next token. The answer also tells whether the access still
  /// holds. Every other failure leaves the program running.
  Future<void> _renew(int session) async {
    var wait = _renewalPause;
    try {
      wait = (await _requestToken()).refreshAfter;
    } on Exception catch (error) {
      final problem = _accessProblemOf(error);
      if (session == _session && _accessEnds.contains(problem)) {
        await _leave(problem);
        return;
      }
      wait = _pauseOf(error);
    }
    if (session == _session) {
      _planRenewal(session, wait);
    }
  }

  /// Joins again after the player gave up or the venue removed the phone.
  Future<void> _recover() async {
    final session = _startSession();
    _noteInterruption();
    _showInterruption();
    await _stopPlayer();
    if (session == _session) {
      _planRejoin(Duration.zero);
    }
  }

  /// Keeps the start of an interruption. The attempts of the player count too.
  void _noteInterruption() {
    if (_isReconnecting) {
      return;
    }
    if (_now() - _joinTime >= _steadySession) {
      _attempts = 0;
    }
    if (_attempts == 0) {
      _interruption = _now();
      _interruptionWallTime = _wallTime();
    }
  }

  /// The rest of [_rejoinLimit]. The clock that ran longer counts.
  Duration get _rejoinTimeLeft =>
      _rejoinLimit - _longer(_now() - _interruption, _wallTime().difference(_interruptionWallTime));

  /// Whether an attempt to join again outlasts the limit. The phone can sleep
  /// during any step of it. A tap on "Play" starts without attempts.
  bool get _isAttemptOverdue => _attempts > 0 && _rejoinTimeLeft <= Duration.zero;

  void _planRejoin(Duration pause) {
    final regular = _rejoinWaits[min(_attempts, _rejoinWaits.length - 1)] * (1 - _random() / 2);
    final wait = _shorter(_longer(regular, pause), _rejoinTimeLeft);
    _attempts++;
    if (wait <= Duration.zero) {
      unawaited(_rejoin());
      return;
    }
    _timer = Timer(wait, () => unawaited(_rejoin()));
  }

  /// Joins with a new token. The event service refuses it to a phone without
  /// access.
  Future<void> _rejoin() async {
    if (_isAttemptOverdue) {
      await _leave(JoinProblem.connectionLost);
      return;
    }
    final session = _startSession();
    var pause = Duration.zero;
    try {
      await _join(session, _requestToken);
      return;
    } on Exception catch (error) {
      // After a refused token, the next request tells whether the access ended.
      final problem = error is ProgramRefusedException ? JoinProblem.connectionLost : _accessProblemOf(error);
      if (session == _session && !_passingProblems.contains(problem)) {
        await _leave(problem);
        return;
      }
      pause = _pauseOf(error);
    }
    if (session != _session) {
      return;
    }
    _showInterruption();
    await _stopPlayer();
    if (session == _session) {
      _planRejoin(pause);
    }
  }

  void _showInterruption() {
    _hasProgram = false;
    _isReconnecting = true;
    _publishPlaying();
  }

  void _handle(int session, PlayerEvent event) {
    if (session != _session) {
      return;
    }
    switch (event) {
      case ProgramChanged(:final isAudible):
        _hasProgram = isAudible;
      case ConnectionChanged(isReconnecting: true):
        _noteInterruption();
        _isReconnecting = true;
      case ConnectionChanged():
        if (_isReconnecting && _rejoinTimeLeft <= Duration.zero) {
          unawaited(_leave(JoinProblem.connectionLost));
          return;
        }
        _isReconnecting = false;
      case PlayerEnded(end: PlayerEnd.displaced):
        unawaited(_leave(JoinProblem.usedElsewhere));
        return;
      case PlayerEnded():
        unawaited(_recover());
        return;
    }
    if (_state is ListeningPlaying) {
      _publishPlaying();
    }
  }

  /// Asks the event service why a start failed. LiveKit does not tell a
  /// revocation from a closed room.
  Future<void> _explainEnd() async {
    final session = _startSession();
    var problem = JoinProblem.connectionLost;
    try {
      await _stopPlayer();
      await _service.requestChallenge();
    } on Exception catch (error) {
      problem = _accessProblemOf(error);
    }
    if (session == _session) {
      _publishEnd(problem);
    }
  }

  /// Ends the current session and shows [problem].
  Future<void> _leave(JoinProblem? problem) async {
    if (_state is ListeningEnded) {
      return;
    }
    _startSession();
    _publishEnd(problem);
    await _stopPlayer();
  }

  /// Stops the current player and completes when it is closed.
  Future<void> _stopPlayer() {
    final player = _player;
    _player = null;
    if (player != null) {
      // A failed stop leaves nothing to recover. The next session uses a new
      // room.
      _closed = Future.wait([_closed, player.stop().then((_) {}, onError: (_) {})]);
    }
    return _closed;
  }

  /// Returns the current token, or a new one when the service asks for a
  /// refresh.
  Future<ListenerToken> _freshToken() async =>
      _now() - _tokenTime < _token.refreshAfter ? _token : await _requestToken();

  Future<ListenerToken> _requestToken() async {
    final requested = _now();
    final token = await _service.requestToken(await _service.requestChallenge());
    _token = token;
    _tokenTime = requested;
    return token;
  }

  void _publishEnd(JoinProblem? problem) =>
      _publish(_accessEnds.contains(problem) ? ListeningEnded(problem!) : ListeningReady(problem));

  void _publishPlaying() => _publish(ListeningPlaying(hasProgram: _hasProgram, isReconnecting: _isReconnecting));

  void _publish(ListeningState state) {
    _state = state;
    notifyListeners();
  }

  static Duration Function() _startClock() {
    final clock = Stopwatch()..start();
    return () => clock.elapsed;
  }
}

/// A phone that was admitted before and has no admission now lost it, for
/// example in a restart of the event service.
JoinProblem _accessProblemOf(Exception error) =>
    error is EventApiException && error.error == EventError.noAdmission ? JoinProblem.eventEnded : joinProblemOf(error);

/// How long the event service asks the app to wait.
Duration _pauseOf(Exception error) {
  final asked = error is EventApiException ? error.retryAfter : null;
  return asked ?? (joinProblemOf(error) == JoinProblem.busy ? _rateLimitPause : Duration.zero);
}

Duration _longer(Duration a, Duration b) => a > b ? a : b;

Duration _shorter(Duration a, Duration b) => a < b ? a : b;
