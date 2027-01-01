import 'dart:async';
import 'dart:typed_data';

import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_link.dart';
import 'package:listener/join/join_service.dart';
import 'package:listener/join/venue_authority.dart';

import 'test_venue.dart';

final testLink =
    'elysium://join?v=0&e=$testEventId&a=events.venue.test:8443&f=${encodeBinary(List.generate(32, (i) => i))}';

/// The answer before staff approve the phone.
const refused = EventApiException(EventError.noAdmission, null);

/// A venue whose answers the test sets. Each answer is a value or an
/// exception to throw.
class FakeVenue implements JoinService {
  @override
  final VenueAuthority authority = VenueAuthority.fromCertificate(Uint8List.fromList([48, 1, 2]));

  Object connection = 0;
  Object receipt = const AdmissionReceipt(code: '012345', expiresIn: Duration(hours: 1));
  Object challenge = refused;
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

  /// Lets the next check succeed.
  void approve() => challenge = Uint8List(32);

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
