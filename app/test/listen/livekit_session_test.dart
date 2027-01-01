import 'dart:async';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:livekit_client/livekit_client.dart' hide TimeoutException;

import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_exceptions.dart';
import 'package:listener/join/venue_authority.dart';
import 'package:listener/listen/livekit_player.dart';
import 'package:listener/listen/program_player.dart';

/// Keeps the handlers and hands each event to the matching ones.
class FakeListener extends Fake implements EventsListener<RoomEvent> {
  final List<void Function(RoomEvent)> _handlers = [];

  @override
  CancelListenFunc on<E>(FutureOr<void> Function(E) then, {bool Function(E)? filter}) {
    void handle(RoomEvent event) {
      if (event is E) {
        then(event as E);
      }
    }

    _handlers.add(handle);
    return () async => _handlers.remove(handle);
  }

  @override
  Future<bool> dispose() async {
    _handlers.clear();
    return true;
  }

  void send(RoomEvent event) {
    for (final handle in List.of(_handlers)) {
      handle(event);
    }
  }
}

class FakeRoom extends Fake implements Room {
  FakeRoom(this.log);

  final List<String> log;
  final listener = FakeListener();
  Completer<void>? hold;
  Exception? failure;
  Exception? disconnectFailure;

  @override
  EventsListener<RoomEvent> createListener({bool synchronized = false}) => listener;

  @override
  Future<void> connect(
    String url,
    String token, {
    ConnectOptions? connectOptions,
    RoomOptions? roomOptions,
    FastConnectOptions? fastConnectOptions,
  }) async {
    log.add('connect $url');
    await hold?.future;
    if (failure != null) {
      throw failure!;
    }
    log.add('joined');
  }

  @override
  Future<void> disconnect() async {
    log.add('disconnect');
    if (disconnectFailure != null) {
      throw disconnectFailure!;
    }
  }

  @override
  Future<bool> dispose() async {
    log.add('dispose');
    return true;
  }
}

class FakeAudio implements ProgramAudio {
  FakeAudio(this.log);

  final List<String> log;

  @override
  Future<void> prepare() async => log.add('audio on');

  @override
  Future<void> release() async => log.add('audio off');
}

class FakeParticipant extends Fake implements RemoteParticipant {
  FakeParticipant(this.identity);

  @override
  final String identity;
}

class FakePublication extends Fake implements RemoteTrackPublication {}

class FakeTrack extends Fake implements Track {
  FakeTrack(this.kind);

  @override
  final TrackType kind;
}

void main() {
  final authority = VenueAuthority.fromCertificate(Uint8List.fromList([48, 1, 2]));
  final token = ListenerToken(
    token: 'secret',
    liveKitUrl: Uri.parse('wss://livekit.venue.test'),
    validFor: const Duration(minutes: 10),
    refreshAfter: const Duration(minutes: 5),
  );
  late List<String> log;
  late FakeRoom room;
  late LiveKitPlayer player;
  late List<PlayerEvent> seen;

  setUp(() {
    log = [];
    seen = [];
    room = FakeRoom(log);
    player = LiveKitPlayer(audio: FakeAudio(log), newRoom: (_) => room);
  });

  const closed = ['disconnect', 'dispose', 'audio off'];
  const joined = ['audio on', 'connect wss://livekit.venue.test', 'joined'];

  test('joins, leaves, and gives the audio back', () async {
    await player.play(token, authority, seen.add);
    expect(log, joined);

    await player.stop();
    await player.stop();
    expect(log, [...joined, ...closed]);
  });

  test('a stop during the connection leaves the room afterwards', () async {
    room.hold = Completer();
    final playing = player.play(token, authority, seen.add);
    await pumpEventQueue();
    final stopping = player.stop();
    room.hold!.complete();
    await Future.wait([playing, stopping]);

    expect(log, [...joined, ...closed]);
  });

  test('a stop before the connection joins no room', () async {
    final playing = player.play(token, authority, seen.add);
    await player.stop();
    await playing;

    expect(log, ['audio on', 'audio off']);
  });

  test('gives the audio back after a failed connection', () async {
    room.failure = const HandshakeException('bad');
    await expectLater(player.play(token, authority, seen.add), throwsA(isA<VenueCertificateException>()));
    await player.stop();

    expect(log, ['audio on', 'connect wss://livekit.venue.test', ...closed]);
  });

  test('gives the audio back when the room does not close', () async {
    room.disconnectFailure = TimeoutException('late');
    await player.play(token, authority, seen.add);
    await expectLater(player.stop(), throwsA(isA<TimeoutException>()));

    expect(log, [...joined, ...closed]);
  });

  TrackSubscribedEvent subscribed(String identity, TrackType kind) => TrackSubscribedEvent(
    participant: FakeParticipant(identity),
    publication: FakePublication(),
    track: FakeTrack(kind),
  );

  test('counts only the audio of the gateway as the program', () async {
    await player.play(token, authority, seen.add);
    room.listener.send(subscribed('gateway', TrackType.VIDEO));
    room.listener.send(subscribed('Gateway', TrackType.AUDIO));
    room.listener.send(subscribed('other', TrackType.AUDIO));
    expect(seen, isEmpty);

    room.listener.send(subscribed('gateway', TrackType.AUDIO));
    expect(seen.single, isA<ProgramChanged>().having((e) => e.isAudible, 'isAudible', isTrue));
    room.listener.send(
      TrackUnsubscribedEvent(
        participant: FakeParticipant('gateway'),
        publication: FakePublication(),
        track: FakeTrack(TrackType.AUDIO),
      ),
    );
    expect(seen.last, isA<ProgramChanged>().having((e) => e.isAudible, 'isAudible', isFalse));
  });

  test('reports the connection and the end of the session', () async {
    await player.play(token, authority, seen.add);
    room.listener.send(const RoomReconnectingEvent());
    room.listener.send(const RoomResumingEvent());
    room.listener.send(const RoomReconnectedEvent());
    expect(seen.map((event) => (event as ConnectionChanged).isReconnecting), [true, true, false]);

    room.listener.send(RoomDisconnectedEvent(reason: DisconnectReason.participantRemoved));
    expect(seen.last, isA<PlayerEnded>().having((e) => e.end, 'end', PlayerEnd.removed));
  });

  test('reports a failed connection only once', () async {
    room
      ..hold = Completer()
      ..failure = const SocketException('refused');
    final playing = expectLater(player.play(token, authority, seen.add), throwsA(isA<VenueUnreachableException>()));
    await pumpEventQueue();
    room.listener.send(RoomDisconnectedEvent(reason: DisconnectReason.signalingConnectionFailure));
    room.hold!.complete();
    await playing;

    expect(seen, isEmpty);
  });
}
