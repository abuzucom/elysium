import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/device_key.dart';
import 'package:listener/native/native_device_key.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
  const DeviceKey key = NativeDeviceKey();
  final publicKey = Uint8List.fromList(List.generate(91, (i) => i));
  final calls = <MethodCall>[];

  void answer(Object? Function(MethodCall call) handler) {
    messenger.setMockMethodCallHandler(NativeDeviceKey.channel, (call) async {
      calls.add(call);
      return handler(call);
    });
  }

  setUp(calls.clear);
  tearDown(() => messenger.setMockMethodCallHandler(NativeDeviceKey.channel, null));

  test('uses the channel of the contract', () {
    expect(NativeDeviceKey.channel.name, 'com.abuzucom.listener/device_key');
  });

  test('reads the public key', () async {
    answer((_) => publicKey);

    expect(await key.publicKey(), publicKey);
    expect(calls.single.method, 'getPublicKey');
    expect(calls.single.arguments, isNull);
  });

  test('passes the full message and returns the signature', () async {
    final message = Uint8List.fromList(List.generate(1024, (i) => i & 0xff));
    final signature = Uint8List.fromList(List.filled(72, 7));
    answer((_) => signature);

    expect(await key.sign(message), signature);
    expect(calls.single.method, 'sign');
    expect(calls.single.arguments, message);
  });

  for (final length in [0, 1025]) {
    test('refuses a message of $length bytes without a native call', () async {
      answer((_) => Uint8List(70));

      await expectLater(key.sign(Uint8List(length)), throwsArgumentError);
      expect(calls, isEmpty);
    });
  }

  const codes = {
    'unsupported': DeviceKeyError.unsupported,
    'locked': DeviceKeyError.locked,
    'no_key': DeviceKeyError.noKey,
    'bad_arguments': DeviceKeyError.badArguments,
    'failed': DeviceKeyError.failed,
    'a_later_code': DeviceKeyError.failed,
  };
  for (final MapEntry(key: code, value: error) in codes.entries) {
    test('names the native error $code', () async {
      answer((_) => throw PlatformException(code: code, message: 'text', details: -25300));
      final matcher = throwsA(
        isA<DeviceKeyException>().having((e) => e.error, 'error', error).having((e) => e.status, 'status', -25300),
      );

      await expectLater(key.publicKey(), matcher);
      await expectLater(key.sign(Uint8List(1)), matcher);
    });
  }

  test('covers every error of the contract', () {
    expect(codes.values.toSet(), DeviceKeyError.values.toSet());
  });

  test('ignores error details that are no number', () async {
    answer((_) => throw PlatformException(code: 'failed', details: 'text'));

    await expectLater(key.publicKey(), throwsA(isA<DeviceKeyException>().having((e) => e.status, 'status', isNull)));
  });

  test('counts a missing native side as a failure', () async {
    await expectLater(
      key.publicKey(),
      throwsA(isA<DeviceKeyException>().having((e) => e.error, 'error', DeviceKeyError.failed)),
    );
  });

  final brokenKeys = {'nothing': null, 'a short key': Uint8List(90), 'a long key': Uint8List(92), 'text': 'key'};
  for (final MapEntry(key: name, value: result) in brokenKeys.entries) {
    test('refuses $name as the public key', () async {
      answer((_) => result);

      await expectLater(key.publicKey(), throwsA(isA<DeviceKeyException>()));
    });
  }

  final brokenSignatures = {'nothing': null, 'no bytes': Uint8List(0), 'too many bytes': Uint8List(73), 'text': 'x'};
  for (final MapEntry(key: name, value: result) in brokenSignatures.entries) {
    test('refuses $name as the signature', () async {
      answer((_) => result);

      await expectLater(key.sign(Uint8List(1)), throwsA(isA<DeviceKeyException>()));
    });
  }
}
