import 'device_key.dart';
import 'event_client.dart';
import 'join_exceptions.dart';

/// Why joining or listening stopped or stalls. The screen names each one.
enum JoinProblem {
  brokenLink,
  updateNeeded,
  unreachable,
  certificate,
  wrongVenue,
  unsupportedPhone,
  lockedPhone,
  unknownEvent,
  revoked,
  eventEnded,
  requestExpired,
  busy,
  notReady,
  connectionLost,
  usedElsewhere,
  failed,
}

/// Names the problem behind a failed call to the venue.
JoinProblem joinProblemOf(Exception error) => switch (error) {
  VenueUnreachableException() => JoinProblem.unreachable,
  VenueCertificateException() => JoinProblem.certificate,
  VenueFingerprintException() => JoinProblem.wrongVenue,
  DeviceKeyException(error: DeviceKeyError.unsupported) => JoinProblem.unsupportedPhone,
  DeviceKeyException(error: DeviceKeyError.locked) => JoinProblem.lockedPhone,
  EventApiException(:final error) => _problemOfCode(error),
  _ => JoinProblem.failed,
};

JoinProblem _problemOfCode(EventError error) => switch (error) {
  EventError.unknownEvent => JoinProblem.unknownEvent,
  EventError.revoked => JoinProblem.revoked,
  EventError.admissionExpired => JoinProblem.eventEnded,
  EventError.rateLimited || EventError.challengeRateLimited || EventError.challengeFailures => JoinProblem.busy,
  // A used challenge or nonce needs a new one. The next check brings it.
  EventError.challengeInvalid ||
  EventError.challengeReplayed ||
  EventError.internal ||
  EventError.tooManyOpenRequests ||
  EventError.tooManyChallenges ||
  EventError.codeSpaceExhausted ||
  EventError.venueTimeUnavailable ||
  EventError.clockOffset => JoinProblem.notReady,
  _ => JoinProblem.failed,
};
