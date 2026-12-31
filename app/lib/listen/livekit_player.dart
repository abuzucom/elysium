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

/// Plays the program through the normal WebRTC output. This is the temporary
/// exception to D-012 and D-013 (docs/decisions.md).
///
/// The native part of LiveKit runs on a phone only. No automatic test
/// covers this class. The functions above hold its decisions.
class LiveKitPlayer implements ProgramPlayer {
  static bool _isInitialized = false;

  Room? _room;
  EventsListener<RoomEvent>? _listener;

  @override
  Future<void> play(ListenerToken token, VenueAuthority authority, void Function(PlayerEvent) onEvent) async {
    if (!_isInitialized) {
      await LiveKitClient.initialize(bypassVoiceProcessing: true, initialAudioSessionOptions: programAudio);
      _isInitialized = true;
    }
    await AudioManager.instance.setAudioSessionOptions(programAudio);
    final room = Room(roomOptions: roomOptionsFor(authority));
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

  @override
  Future<void> stop() async {
    final room = _room;
    if (room == null) {
      return;
    }
    _room = null;
    await _listener?.dispose();
    await room.disconnect();
    await room.dispose();
    await AudioManager.instance.deactivateAudioSession();
  }

  void _reportProgram(Participant participant, Track track, bool isAudible, void Function(PlayerEvent) onEvent) {
    if (participant.identity == _gatewayIdentity && track.kind == TrackType.AUDIO) {
      onEvent(ProgramChanged(isAudible: isAudible));
    }
  }
}
