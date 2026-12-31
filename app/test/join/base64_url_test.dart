import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/base64_url.dart';

void main() {
  test('uses the URL alphabet without padding', () {
    expect(encodeBase64Url([251, 255, 191]), '-_-_');
    expect(encodeBase64Url([1]), 'AQ');
    expect(decodeBase64Url('-_-_'), [251, 255, 191]);
    expect(decodeBase64Url('AQ'), [1]);
  });

  test('returns every byte value unchanged', () {
    final bytes = List.generate(256, (i) => i);

    expect(decodeBase64Url(encodeBase64Url(bytes)), bytes);
  });

  for (final text in ['', 'AQ==', '+/+/', 'AR', 'A', 'AQ\n', 'A Q']) {
    test('refuses ${Uri.encodeComponent(text)}', () {
      expect(() => decodeBase64Url(text), throwsFormatException);
    });
  }
}
