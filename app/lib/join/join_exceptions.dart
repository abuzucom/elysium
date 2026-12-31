/// Failures between the app and the venue.
///
/// No message holds the join link, a signature, or a token.
sealed class VenueException implements Exception {
  const VenueException(this.message);

  final String message;

  @override
  String toString() => '$runtimeType: $message';
}

/// The venue did not answer in time or at all.
class VenueUnreachableException extends VenueException {
  const VenueUnreachableException() : super('the venue did not answer');
}

/// The server certificate does not verify against the venue authority. A
/// wrong date on the phone is a possible cause.
class VenueCertificateException extends VenueException {
  const VenueCertificateException() : super('the server certificate does not verify');
}

/// The served authority certificate does not match the join link.
class VenueFingerprintException extends VenueException {
  const VenueFingerprintException() : super('the venue certificate does not match the join link');
}

/// The venue answered outside the event API contract.
class UnexpectedResponseException extends VenueException {
  const UnexpectedResponseException(String detail) : super('unexpected answer: $detail');
}
