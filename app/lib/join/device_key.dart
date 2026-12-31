import 'dart:typed_data';

/// The ECDSA P-256 key of this device.
///
/// The private key stays in the secure hardware of the phone
/// (docs/design/event-flow-v0.md). Native code implements this interface.
abstract interface class DeviceKey {
  /// Longest message that [sign] accepts (docs/contracts/device-key-v0.md).
  static const maxMessageBytes = 1024;

  /// Returns the PKIX DER encoding of the public key.
  Future<Uint8List> publicKey();

  /// Returns the ASN.1 DER signature over the SHA-256 digest of [message].
  Future<Uint8List> sign(Uint8List message);
}

/// Why the device key is not usable (docs/contracts/device-key-v0.md).
enum DeviceKeyError {
  /// The phone has no secure hardware for the key. It cannot join.
  unsupported('unsupported'),

  /// The phone was not unlocked since its start.
  locked('locked'),

  /// The phone holds no key. The join flow must start again.
  noKey('no_key'),

  /// The app broke the contract.
  badArguments('bad_arguments'),

  /// Any other failure. A new attempt may work.
  failed('failed');

  const DeviceKeyError(this.code);

  final String code;

  static final Map<String, DeviceKeyError> _byCode = {for (final error in values) error.code: error};

  static DeviceKeyError fromCode(String code) => _byCode[code] ?? failed;
}

/// The device key is not usable.
class DeviceKeyException implements Exception {
  const DeviceKeyException(this.error, [this.status]);

  final DeviceKeyError error;

  /// Status number of the platform. Null when it gave none.
  final int? status;

  @override
  String toString() => 'DeviceKeyException: ${error.name}${status == null ? '' : ' ($status)'}';
}
