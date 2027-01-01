import 'dart:async';

import 'package:listener/join/event_client.dart';
import 'package:listener/join/venue_authority.dart';
import 'package:listener/listen/program_player.dart';

/// A player without sound. The test sends its events.
class FakePlayer implements ProgramPlayer {
  FakePlayer(this._onPlay);

  final Future<void> Function(FakePlayer)? _onPlay;
  ListenerToken? token;
  VenueAuthority? authority;
  int stops = 0;
  late void Function(PlayerEvent) emit;

  @override
  Future<void> play(ListenerToken token, VenueAuthority authority, void Function(PlayerEvent) onEvent) async {
    this.token = token;
    this.authority = authority;
    emit = onEvent;
    await _onPlay?.call(this);
  }

  /// Holds each stop until the test completes it.
  Completer<void>? holdStop;

  @override
  Future<void> stop() async {
    stops++;
    await holdStop?.future;
  }
}

/// Creates players and keeps them for the test.
class FakePlayers {
  final List<FakePlayer> created = [];
  Future<void> Function(FakePlayer)? onPlay;

  ProgramPlayer create() {
    final player = FakePlayer(onPlay);
    created.add(player);
    return player;
  }
}
