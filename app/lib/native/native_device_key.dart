import 'package:flutter/services.dart';

import '../join/device_key.dart';

const _publicKeyBytes = 91;
const _maxSignatureBytes = 72;

/// The device key behind the native bridge
/// (docs/contracts/device-key-v0.md).
///
/// Each call throws [DeviceKeyException] when the key is not usable.
class NativeDeviceKey implements DeviceKey {
  const NativeDeviceKey();

  static const channel = MethodChannel('com.abuzucom.listener/device_key');

  @override
  Future<Uint8List> publicKey() async {
    final key = await _invoke('getPublicKey');
    if (key.length != _publicKeyBytes) {
      throw const DeviceKeyException(DeviceKeyError.failed);
    }
    return key;
  }

  /// Throws [ArgumentError] for an empty or overlong [message].
  @override
  Future<Uint8List> sign(Uint8List message) async {
    if (message.isEmpty || message.length > DeviceKey.maxMessageBytes) {
      throw ArgumentError.value(message.length, 'message', 'must hold 1 to ${DeviceKey.maxMessageBytes} bytes');
    }
    final signature = await _invoke('sign', message);
    if (signature.isEmpty || signature.length > _maxSignatureBytes) {
      throw const DeviceKeyException(DeviceKeyError.failed);
    }
    return signature;
  }

  Future<Uint8List> _invoke(String method, [Uint8List? argument]) async {
    try {
      final result = await channel.invokeMethod<Object?>(method, argument);
      if (result is Uint8List) {
        return result;
      }
    } on PlatformException catch (error) {
      final details = error.details;
      throw DeviceKeyException(DeviceKeyError.fromCode(error.code), details is int ? details : null);
    } on MissingPluginException {
      // The exception below covers a build without the native side.
    }
    throw const DeviceKeyException(DeviceKeyError.failed);
  }
}
