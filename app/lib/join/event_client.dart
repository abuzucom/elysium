import 'dart:io';
import 'dart:math';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

import 'base64_url.dart';
import 'device_key.dart';
import 'join_exceptions.dart';
import 'join_link.dart';
import 'join_service.dart';
import 'signed_messages.dart';
import 'venue_authority.dart';
import 'venue_exchange.dart';

const _nonceBytes = 16;
const _challengeBytes = 32;
const _maxAnswerBytes = 16384;
const _secondsPerDay = 86400;

/// The service bounds a request to 15 seconds.
const _requestTimeout = Duration(seconds: 15);

final _confirmationCode = RegExp(r'^[0-9]{6}$');
final _wholeSeconds = RegExp(r'^[0-9]{1,5}$');

/// Error codes of the listener API (docs/contracts/event-api-v0.md).
enum EventError {
  invalidArgument('invalid_argument'),
  badSignature('bad_signature'),
  noAdmission('no_admission'),
  revoked('revoked'),
  admissionExpired('admission_expired'),
  challengeInvalid('challenge_invalid'),
  unknownEvent('unknown_event'),
  notFound('not_found'),
  methodNotAllowed('method_not_allowed'),
  challengeReplayed('challenge_replayed'),
  bodyTooLarge('body_too_large'),
  unsupportedMediaType('unsupported_media_type'),
  rateLimited('rate_limited'),
  challengeRateLimited('challenge_rate_limited'),
  challengeFailures('challenge_failures'),
  internal('internal'),
  tooManyOpenRequests('too_many_open_requests'),
  tooManyChallenges('too_many_challenges'),
  codeSpaceExhausted('code_space_exhausted'),
  venueTimeUnavailable('venue_time_unavailable'),
  clockOffset('clock_offset'),

  /// A code this app version does not know.
  unknown('');

  const EventError(this.code);

  final String code;

  static final Map<String, EventError> _byCode = {for (final error in values) error.code: error};

  static EventError fromCode(String code) => _byCode[code] ?? unknown;
}

/// The event service refused a call.
class EventApiException implements Exception {
  const EventApiException(this.error, this.retryAfter);

  final EventError error;

  /// How long the service asks the app to wait. Null without a usable value.
  final Duration? retryAfter;

  @override
  String toString() => 'EventApiException: ${error.name}';
}

/// An open admission request.
class AdmissionReceipt {
  const AdmissionReceipt({required this.code, required this.expiresIn});

  /// Six digits that the listener shows to staff. Not a secret.
  final String code;
  final Duration expiresIn;
}

/// A LiveKit token for one event room.
class ListenerToken {
  const ListenerToken({
    required this.token,
    required this.liveKitUrl,
    required this.validFor,
    required this.refreshAfter,
  });

  /// A bearer credential. The app never logs it.
  final String token;
  final Uri liveKitUrl;
  final Duration validFor;

  /// Delay before the app requests the next token, on a monotonic clock.
  final Duration refreshAfter;
}

/// Client for the listener routes of the event service.
///
/// Every connection trusts only the venue authority. Every signature names
/// that authority, so a forged join link cannot relay this phone to the
/// real venue.
class EventClient implements JoinService {
  /// Throws [ArgumentError] when [authority] is not the one [link] names.
  EventClient({required this.link, required this.authority, required this.key, this.timeout = _requestTimeout}) {
    if (!authority.matches(link)) {
      throw ArgumentError('the join link names another venue authority');
    }
  }

  /// Downloads the authority that [link] names and returns a client for it.
  static Future<EventClient> connect(JoinLink link, DeviceKey key) async =>
      EventClient(link: link, authority: await VenueAuthority.download(link), key: key);

  final JoinLink link;
  @override
  final VenueAuthority authority;
  final DeviceKey key;
  final Duration timeout;
  final Random _random = Random.secure();

  /// Opens an admission request or returns the open one of this device.
  @override
  Future<AdmissionReceipt> requestAdmission() async {
    final publicKey = await key.publicKey();
    final signature = await key.sign(admissionRequestMessage(link.eventId, authority.digest, publicKey));
    final answer = await _post('admission-requests', {
      'public_key': encodeBase64Url(publicKey),
      'signature': encodeBase64Url(signature),
    });
    if (answer['device_id'] != _deviceId(publicKey)) {
      throw const UnexpectedResponseException('admission request of another device');
    }
    final code = _readText(answer, 'code');
    if (!_confirmationCode.hasMatch(code)) {
      throw const UnexpectedResponseException('broken confirmation code');
    }
    return AdmissionReceipt(code: code, expiresIn: _readSeconds(answer, 'expires_in_s'));
  }

  /// Requests a single-use challenge. The service refuses with
  /// [EventError.noAdmission] until staff approve this device.
  @override
  Future<Uint8List> requestChallenge() async {
    final publicKey = await key.publicKey();
    final nonce = Uint8List.fromList(List.generate(_nonceBytes, (_) => _random.nextInt(256)));
    final signature = await key.sign(challengeRequestMessage(link.eventId, authority.digest, publicKey, nonce));
    final answer = await _post('challenges', {
      'public_key': encodeBase64Url(publicKey),
      'nonce': encodeBase64Url(nonce),
      'signature': encodeBase64Url(signature),
    });
    try {
      final challenge = decodeBase64Url(_readText(answer, 'challenge'));
      if (challenge.length == _challengeBytes) {
        return challenge;
      }
    } on FormatException {
      // The exception below covers every broken challenge.
    }
    throw const UnexpectedResponseException('broken challenge');
  }

  /// Answers [challenge] and returns a listener token. Any attempt uses up
  /// the challenge.
  @override
  Future<ListenerToken> requestToken(Uint8List challenge) async {
    final publicKey = await key.publicKey();
    final signature = await key.sign(challengeAnswerMessage(link.eventId, authority.digest, challenge));
    final answer = await _post('tokens', {
      'public_key': encodeBase64Url(publicKey),
      'challenge': encodeBase64Url(challenge),
      'signature': encodeBase64Url(signature),
    });
    if (answer['room'] != link.eventId || answer['identity'] != _deviceId(publicKey)) {
      throw const UnexpectedResponseException('token for another room or device');
    }
    final validFor = _readSeconds(answer, 'valid_for_s');
    final refreshAfter = _readSeconds(answer, 'refresh_after_s');
    if (refreshAfter > validFor) {
      throw const UnexpectedResponseException('refresh after the end of the token');
    }
    return ListenerToken(
      token: _readText(answer, 'token'),
      liveKitUrl: _readLiveKitUrl(answer),
      validFor: validFor,
      refreshAfter: refreshAfter,
    );
  }

  Future<Map<String, Object?>> _post(String route, Map<String, Object?> body) async {
    final reply = await exchangeJson(
      () => HttpClient(context: authority.newSecurityContext()),
      method: 'POST',
      uri: Uri(scheme: 'https', host: link.host, port: link.port, path: '/v0/events/${link.eventId}/$route'),
      maxBytes: _maxAnswerBytes,
      timeout: timeout,
      body: body,
    );
    if (reply.status == HttpStatus.ok) {
      return reply.body;
    }
    final detail = reply.body['error'];
    final code = detail is Map<String, Object?> ? detail['code'] : null;
    if (code is! String) {
      throw UnexpectedResponseException('status ${reply.status} without an error code');
    }
    throw EventApiException(EventError.fromCode(code), _readRetryAfter(reply.retryAfter));
  }
}

/// The device identifier is the lowercase hex digest of the public key.
String _deviceId(Uint8List publicKey) => sha256.convert(publicKey).toString();

Duration? _readRetryAfter(String? header) =>
    header != null && _wholeSeconds.hasMatch(header) ? Duration(seconds: int.parse(header)) : null;

String _readText(Map<String, Object?> answer, String field) {
  final value = answer[field];
  if (value is! String || value.isEmpty) {
    throw UnexpectedResponseException('broken field $field');
  }
  return value;
}

/// Reads whole seconds of at most one day. A longer value would be a
/// mistake, since the contract grants at most an hour.
Duration _readSeconds(Map<String, Object?> answer, String field) {
  final value = answer[field];
  if (value is! int || value < 0 || value > _secondsPerDay) {
    throw UnexpectedResponseException('broken field $field');
  }
  return Duration(seconds: value);
}

/// Reads the LiveKit address. Plain ws works only on a loopback host.
Uri _readLiveKitUrl(Map<String, Object?> answer) {
  final url = Uri.tryParse(_readText(answer, 'livekit_url'));
  final isValid =
      url != null &&
      url.host.isNotEmpty &&
      url.userInfo.isEmpty &&
      !url.hasQuery &&
      !url.hasFragment &&
      (url.scheme == 'wss' || (url.scheme == 'ws' && _isLoopback(url.host)));
  if (!isValid) {
    throw const UnexpectedResponseException('broken LiveKit address');
  }
  return url;
}

bool _isLoopback(String host) => host == 'localhost' || (InternetAddress.tryParse(host)?.isLoopback ?? false);
