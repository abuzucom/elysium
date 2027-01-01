import 'dart:async';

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

/// Starts and stops the program for one admitted phone.
class ListeningController extends ChangeNotifier {
  ListeningController({
    required this._service,
    required ListenerToken firstToken,
    required this._newPlayer,
    Duration Function()? now,
  }) : _token = firstToken,
       _now = now ?? _startClock() {
    _tokenTime = _now();
  }

  final JoinService _service;
  final ProgramPlayer Function() _newPlayer;
  final Duration Function() _now;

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
  bool _hasProgram = false;
  bool _isReconnecting = false;

  /// Joins the event room and plays the program.
  Future<void> play() async {
    if (_state is! ListeningReady) {
      return;
    }
    final session = ++_session;
    _hasProgram = false;
    _isReconnecting = false;
    _publish(const ListeningConnecting());
    try {
      final token = await _freshToken();
      await _closed;
      if (session != _session) {
        return;
      }
      final player = _newPlayer();
      _player = player;
      await player.play(token, _service.authority, (event) => _handle(session, event));
      if (session != _session) {
        return;
      }
      _publishPlaying();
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
    _session++;
    unawaited(_stopPlayer());
    super.dispose();
  }

  void _handle(int session, PlayerEvent event) {
    if (session != _session) {
      return;
    }
    switch (event) {
      case ProgramChanged(:final isAudible):
        _hasProgram = isAudible;
      case ConnectionChanged(:final isReconnecting):
        _isReconnecting = isReconnecting;
      case PlayerEnded(end: PlayerEnd.displaced):
        unawaited(_leave(JoinProblem.usedElsewhere));
        return;
      case PlayerEnded():
        unawaited(_explainEnd());
        return;
    }
    if (_state is ListeningPlaying) {
      _publishPlaying();
    }
  }

  /// Asks the event service whether the access still holds. LiveKit does not
  /// tell a revocation from a closed room.
  Future<void> _explainEnd() async {
    final session = ++_session;
    _publish(const ListeningConnecting());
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
    _session++;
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
  Future<ListenerToken> _freshToken() async {
    if (_now() - _tokenTime < _token.refreshAfter) {
      return _token;
    }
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
