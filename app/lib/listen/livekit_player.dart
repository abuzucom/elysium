import 'dart:io';

import 'package:flutter/services.dart';
import 'package:livekit_client/livekit_client.dart';

import '../join/event_client.dart';
import '../join/join_exceptions.dart';
import '../join/venue_authority.dart';
import 'program_player.dart';

/// The only participant whose audio is the program.
const _gatewayIdentity = 'gateway';

/// Audio settings of the phone. The program counts as media and pauses other
/// apps. The LiveKit default would mix both on iOS.
const programAudio = AudioSessionOptions.mediaPlayback(
  apple: AppleAudioSessionConfiguration(
    category: AppleAudioCategory.playback,
    categoryOptions: {},
    mode: AppleAudioMode.default_,
  ),
);

/// Room options that trust only the venue authority, whatever host the
/// LiveKit client calls.
RoomOptions roomOptionsFor(VenueAuthority authority) => RoomOptions(
  networkOptions: NetworkOptions(
    certificatePinning: CertificatePinningOptions(
      rules: [
        CertificatePinningRule(trustedCertificates: [CertificateBytes.der(authority.certificate)]),
      ],
    ),
  ),
);

PlayerEnd playerEndOf(DisconnectReason? reason) => switch (reason) {
  DisconnectReason.participantRemoved || DisconnectReason.roomDeleted => PlayerEnd.removed,
  DisconnectReason.duplicateIdentity => PlayerEnd.displaced,
  _ => PlayerEnd.lost,
};

/// Names the failure of a connection. The original text can hold the address
/// of the venue. A failure of the phone itself passes unchanged.
Exception programExceptionOf(Exception error) => switch (error) {
  ConnectException(reason: ConnectionErrorReason.NotAllowed) => const ProgramRefusedException(),
  CertificatePinningException() || TlsException() => const VenueCertificateException(),
  PlatformException() || MissingPluginException() => error,
  _ => const VenueUnreachableException(),
};

/// The audio output of the phone.
abstract interface class ProgramAudio {
  Future<void> prepare();

  /// Lets other audio apps play again.
  Future<void> release();
}

/// Controls the audio of the phone through LiveKit. The native part runs on
/// a phone only. No automatic test covers this class, so it holds no decision.
class PhoneAudio implements ProgramAudio {
  const PhoneAudio();

  static bool _isInitialized = false;

  @override
  Future<void> prepare() async {
    if (!_isInitialized) {
      await LiveKitClient.initialize(bypassVoiceProcessing: true, initialAudioSessionOptions: programAudio);
      _isInitialized = true;
    }
    await AudioManager.instance.setAudioSessionOptions(programAudio);
  }

  @override
  Future<void> release() => AudioManager.instance.deactivateAudioSession();
}

/// Plays the program through the normal WebRTC output. This is the temporary
/// exception to D-012 and D-013 (docs/decisions.md).
class LiveKitPlayer implements ProgramPlayer {
  LiveKitPlayer({this._audio = const PhoneAudio(), this._newRoom = _createRoom});

  final ProgramAudio _audio;
  final Room Function(RoomOptions) _newRoom;

  Room? _room;
  EventsListener<RoomEvent>? _listener;
  Future<void>? _starting;
  Future<void>? _closing;

  @override
  Future<void> play(ListenerToken token, VenueAuthority authority, void Function(PlayerEvent) onEvent) =>
      _starting = _start(token, authority, onEvent);

  @override
  Future<void> stop() => _closing ??= _close();

  Future<void> _start(ListenerToken token, VenueAuthority authority, void Function(PlayerEvent) onEvent) async {
    await _audio.prepare();
    if (_closing != null) {
      return;
    }
    final room = _newRoom(roomOptionsFor(authority));
    var isJoined = false;
    _room = room;
    _listener = room.createListener()
      ..on<TrackSubscribedEvent>((event) => _reportProgram(event.participant, event.track, true, onEvent))
      ..on<TrackUnsubscribedEvent>((event) => _reportProgram(event.participant, event.track, false, onEvent))
      ..on<ReconnectingEvent>((_) => onEvent(const ConnectionChanged(isReconnecting: true)))
      ..on<RoomReconnectedEvent>((_) => onEvent(const ConnectionChanged(isReconnecting: false)))
      ..on<RoomDisconnectedEvent>((event) {
        // A failed join throws below and needs no second report.
        if (isJoined) {
          onEvent(PlayerEnded(playerEndOf(event.reason)));
        }
      });
    try {
      await room.connect(token.liveKitUrl.toString(), token.token);
    } on Exception catch (error) {
      throw programExceptionOf(error);
    }
    isJoined = true;
  }

  /// Closes the session once the start is over. LiveKit cannot leave a room
  /// that it still joins. The timeouts of LiveKit bound the wait.
  Future<void> _close() async {
    // The caller of play() receives a failure of the start.
    await _starting?.then((_) {}, onError: (_) {});
    try {
      await _listener?.dispose();
      await _room?.disconnect();
    } finally {
      try {
        await _room?.dispose();
      } finally {
        await _audio.release();
      }
    }
  }

  void _reportProgram(Participant participant, Track track, bool isAudible, void Function(PlayerEvent) onEvent) {
    if (participant.identity == _gatewayIdentity && track.kind == TrackType.AUDIO) {
      onEvent(ProgramChanged(isAudible: isAudible));
    }
  }
}

Room _createRoom(RoomOptions options) => Room(roomOptions: options);
