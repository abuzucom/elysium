import '../join/event_client.dart';
import '../join/join_exceptions.dart';
import '../join/venue_authority.dart';

/// Why a player lost its session.
enum PlayerEnd {
  /// The venue removed this phone or closed the room.
  removed,

  /// Another device joined with the access of this phone.
  displaced,

  /// The connection broke, and the player gave up.
  lost,
}

sealed class PlayerEvent {
  const PlayerEvent();
}

/// The program started or stopped in the room.
class ProgramChanged extends PlayerEvent {
  const ProgramChanged({required this.isAudible});

  final bool isAudible;
}

/// The player lost its connection and tries again, or found it again.
class ConnectionChanged extends PlayerEvent {
  const ConnectionChanged({required this.isReconnecting});

  final bool isReconnecting;
}

/// The session is over. No event follows.
class PlayerEnded extends PlayerEvent {
  const PlayerEnded(this.end);

  final PlayerEnd end;
}

/// LiveKit or the entrance of the event service refused the token. Only the
/// event service can tell why.
class ProgramRefusedException implements Exception {
  const ProgramRefusedException();

  @override
  String toString() => 'ProgramRefusedException: the venue refused the token';
}

/// Plays the program of one event room. One player serves one session.
abstract interface class ProgramPlayer {
  /// Joins the room and plays. [onEvent] can run before this call returns.
  ///
  /// Throws a [VenueException] or a [ProgramRefusedException] when the
  /// session does not start.
  Future<void> play(ListenerToken token, VenueAuthority authority, void Function(PlayerEvent) onEvent);

  /// Leaves the room and gives the audio back. During a start, the call waits
  /// for the end of the start. A repeated call is safe.
  Future<void> stop();
}
