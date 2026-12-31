import 'dart:typed_data';

/// The ECDSA P-256 key of this device.
///
/// The private key stays in the secure hardware of the phone
/// (docs/design/event-flow-v0.md). Native code implements this interface.
abstract interface class DeviceKey {
  /// Returns the PKIX DER encoding of the public key.
  Future<Uint8List> publicKey();

  /// Returns the ASN.1 DER signature over the SHA-256 digest of [message].
  Future<Uint8List> sign(Uint8List message);
}
