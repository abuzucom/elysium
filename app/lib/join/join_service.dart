import 'dart:typed_data';

import 'event_client.dart';
import 'join_link.dart';
import 'venue_authority.dart';

/// The calls that the join flow makes to one venue.
abstract interface class JoinService {
  /// The certificate authority that every connection to the venue trusts.
  VenueAuthority get authority;

  Future<AdmissionReceipt> requestAdmission();
  Future<Uint8List> requestChallenge();
  Future<ListenerToken> requestToken(Uint8List challenge);
}

/// Connects to the venue that a confirmed link names.
typedef JoinConnector = Future<JoinService> Function(JoinLink link);
