import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/join_link.dart';

const _event = '0123456789abcdef0123456789abcdef';
final _digest = List<int>.generate(32, (i) => i);
final _fingerprint = base64Url.encode(_digest).replaceAll('=', '');

String _link({String v = '0', String e = _event, String a = 'events.venue.test:8443', String? f}) =>
    'elysium://join?v=$v&e=$e&a=$a&f=${f ?? _fingerprint}';

void main() {
  test('reads every field', () {
    final link = JoinLink.parse(_link());

    expect(link.eventId, _event);
    expect(link.host, 'events.venue.test');
    expect(link.port, 8443);
    expect(link.address, 'events.venue.test:8443');
    expect(link.fingerprint, _digest);
  });

  test('accepts the fields in any order', () {
    final link = JoinLink.parse('elysium://join?f=$_fingerprint&a=10.30.0.2:443&e=$_event&v=0');

    expect(link.address, '10.30.0.2:443');
  });

  test('accepts the longest allowed host', () {
    final host = '${List.filled(3, 'a' * 63).join('.')}.${'b' * 63}';

    expect(JoinLink.parse(_link(a: '$host:65535')).host, host);
  });

  test('asks for an update for a newer version, whatever the other fields hold', () {
    for (final link in [
      _link(v: '1'),
      'elysium://join?v=2',
      'elysium://join?v=17&x=new&e=short',
      'elysium://join/path?v=1#fragment',
    ]) {
      expect(() => JoinLink.parse(link), throwsA(isA<UnsupportedJoinLinkException>()), reason: link);
    }
  });

  final broken = {
    'empty text': '',
    'another scheme': _link().replaceFirst('elysium', 'https'),
    'another action': _link().replaceFirst('join', 'leave'),
    'no query': 'elysium://join',
    'missing version': 'elysium://join?e=$_event&a=h:1&f=$_fingerprint',
    'version twice': '${_link()}&v=0',
    'version twice with a newer one': '${_link()}&v=1',
    'version not a number': _link(v: 'x'),
    'version with a leading zero': _link(v: '00'),
    'negative version': _link(v: '-1'),
    'missing event': 'elysium://join?v=0&a=h:1&f=$_fingerprint',
    'event twice': '${_link()}&e=$_event',
    'address twice': '${_link()}&a=h:1',
    'fingerprint twice': '${_link()}&f=$_fingerprint',
    'encoded event': _link(e: '%30${_event.substring(1)}'),
    'encoded fingerprint': _link(f: '%41${_fingerprint.substring(1)}'),
    'short event': _link(e: _event.substring(1)),
    'uppercase event': _link(e: _event.toUpperCase()),
    'address without a port': _link(a: 'events.venue.test'),
    'empty host': _link(a: ':443'),
    'port zero': _link(a: 'h:0'),
    'port too large': _link(a: 'h:65536'),
    'port with a leading zero': _link(a: 'h:0443'),
    'port not a number': _link(a: 'h:https'),
    'IPv6 address': _link(a: '[::1]:443'),
    'IPv4 octet too large': _link(a: '10.0.0.256:443'),
    'incomplete IPv4 address': _link(a: '10.0.1:443'),
    'empty host label': _link(a: 'a..b:443'),
    'host label with a hyphen at the end': _link(a: 'a-.b:443'),
    'host label too long': _link(a: '${'a' * 64}:443'),
    'host with a user name': _link(a: 'user@h:443'),
    'host with a slash': _link(a: 'h/x:443'),
    'encoded address': _link(a: 'h%3A443'),
    'short fingerprint': _link(f: _fingerprint.substring(1)),
    'padded fingerprint': _link(f: '$_fingerprint='),
    'fingerprint in plain base64': _link(f: '+${_fingerprint.substring(1)}'),
    'fingerprint with stray bits': _link(f: '${_fingerprint.substring(0, 42)}9'),
    'unknown field': '${_link()}&x=1',
    'empty field': '${_link()}&',
    'user name': _link().replaceFirst('join', 'user@join'),
    'path': _link().replaceFirst('join?', 'join/?'),
    'fragment': '${_link()}#top',
    'space': '${_link()} ',
    'non-ASCII text': _link(a: 'h\u00e4:443'),
    'too long': _link(a: '${List.filled(8, 'a' * 60).join('.')}:443'),
  };
  for (final MapEntry(key: name, value: link) in broken.entries) {
    test('refuses a broken link: $name', () {
      expect(() => JoinLink.parse(link), throwsA(isA<BrokenJoinLinkException>()));
    });
  }

  test('refuses an overlong link before it reads the version', () {
    expect(() => JoinLink.parse('elysium://join?v=1&x=${'a' * 512}'), throwsA(isA<BrokenJoinLinkException>()));
  });

  test('an error never repeats the link', () {
    try {
      JoinLink.parse(_link(e: 'secret-marker'));
      fail('the link was accepted');
    } on JoinLinkException catch (error) {
      expect(error.toString(), isNot(contains('secret-marker')));
    }
  });
}
