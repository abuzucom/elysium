import 'package:flutter_test/flutter_test.dart';

import 'package:listener/join/event_client.dart';
import 'package:listener/join/join_controller.dart';

import 'test_venue.dart';

const _deviceId = '58d29459b2130a2e151252d408b95e6dac424c564062eb911cc76440cb926ca0';

void main() {
  test('goes from a link to a token against a TLS server', () async {
    final venue = await TestVenue.create();
    addTearDown(venue.delete);
    var isApproved = false;
    final server = await TestServer.start(venue, (request, _) {
      switch (request.uri.pathSegments.last) {
        case 'venue-ca':
          answerJson(request, 200, {'certificate': encodeBinary(venue.authorityDer)});
        case 'admission-requests':
          answerJson(request, 200, {'device_id': _deviceId, 'code': '012345', 'expires_in_s': 3600});
        case 'challenges' when !isApproved:
          answerJson(request, 403, {
            'error': {'code': 'no_admission'},
          });
        case 'challenges':
          answerJson(request, 200, {'challenge': encodeBinary(List.filled(32, 7))});
        case 'tokens':
          answerJson(request, 200, {
            'token': 'secret',
            'room': testEventId,
            'identity': _deviceId,
            'livekit_url': 'wss://livekit.venue.test',
            'valid_for_s': 600,
            'refresh_after_s': 300,
          });
      }
    });
    addTearDown(server.stop);
    final key = RecordingKey();
    final controller = JoinController(connect: (link) => EventClient.connect(link, key));
    addTearDown(controller.dispose);

    controller.open('elysium://join?v=0&e=$testEventId&a=127.0.0.1:${server.port}&f=${encodeBinary(venue.digest)}');
    await controller.confirm((controller.state as JoinConfirming).link);
    expect(controller.state, isA<JoinWaiting>().having((s) => s.code, 'code', '012345'));
    await controller.checkNow();
    expect(controller.state, isA<JoinWaiting>().having((s) => s.problem, 'problem', null));
    isApproved = true;
    await controller.checkNow();

    expect(controller.state, isA<JoinAdmitted>().having((s) => s.token.token, 'token', 'secret'));
    expect(server.seen.map((request) => request.path.split('/').last), [
      'venue-ca',
      'admission-requests',
      'challenges',
      'challenges',
      'tokens',
    ]);
    final keys = server.seen.skip(1).map((request) => request.json['public_key']).toSet();
    expect(keys, {encodeBinary(RecordingKey.key)});
  });
}
