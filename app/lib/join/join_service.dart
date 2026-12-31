import 'dart:typed_data';

import 'event_client.dart';
import 'join_link.dart';

/// The calls that the join flow makes to one venue.
abstract interface class JoinService {
  Future<AdmissionReceipt> requestAdmission();
  Future<Uint8List> requestChallenge();
  Future<ListenerToken> requestToken(Uint8List challenge);
}

/// Connects to the venue that a confirmed link names.
typedef JoinConnector = Future<JoinService> Function(JoinLink link);
