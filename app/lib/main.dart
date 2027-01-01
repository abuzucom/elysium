import 'package:flutter/material.dart';

import 'join/event_client.dart';
import 'join/join_controller.dart';
import 'join/join_screen.dart';
import 'join/join_service.dart';
import 'listen/listening_step.dart';
import 'listen/livekit_player.dart';
import 'listen/program_player.dart';
import 'native/native_device_key.dart';

const _linkScheme = 'elysium';

/// Entry point of the Elysium listener app.
///
/// This shell holds the UI only. Audio never flows through Dart (D-013).
/// Native code owns WebRTC and rendering.
void main() => runApp(
  ListenerApp(connect: (link) => EventClient.connect(link, const NativeDeviceKey()), newPlayer: LiveKitPlayer.new),
);

/// Root widget of the listener app.
class ListenerApp extends StatefulWidget {
  const ListenerApp({required this.connect, required this.newPlayer, this.now, super.key});

  final JoinConnector connect;
  final ProgramPlayer Function() newPlayer;

  /// The monotonic clock of the join flow and of listening. Null selects the system one.
  final Duration Function()? now;

  @override
  State<ListenerApp> createState() => _ListenerAppState();
}

/// Passes app links and the visibility of the app to the join flow.
class _ListenerAppState extends State<ListenerApp> with WidgetsBindingObserver {
  late final JoinController _controller = JoinController(connect: widget.connect, now: widget.now);

  @override
  void initState() {
    super.initState();
    // This observer registers before the one of MaterialApp. A link
    // therefore never reaches the navigator as an unknown route.
    WidgetsBinding.instance.addObserver(this);
    _openLink(Uri.tryParse(WidgetsBinding.instance.platformDispatcher.defaultRouteName));
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _controller.dispose();
    super.dispose();
  }

  @override
  Future<bool> didPushRouteInformation(RouteInformation routeInformation) async {
    _openLink(routeInformation.uri);
    // The app has one screen and no other route.
    return true;
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _controller.setVisible(state == AppLifecycleState.resumed || state == AppLifecycleState.inactive);
  }

  void _openLink(Uri? uri) {
    if (uri != null && uri.isScheme(_linkScheme)) {
      _controller.open(uri.toString());
    }
  }

  Route<void> _newHomeRoute() => MaterialPageRoute(
    builder: (_) => JoinScreen(
      controller: _controller,
      buildListening: (admitted, onLeave) =>
          ListeningStep(admitted: admitted, newPlayer: widget.newPlayer, onLeave: onLeave, now: widget.now),
    ),
  );

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Elysium',
      theme: ThemeData(colorSchemeSeed: Colors.indigo, useMaterial3: true),
      // A link that starts the app arrives as the initial route. The home
      // property would make the navigator look that route up.
      onGenerateInitialRoutes: (_) => [_newHomeRoute()],
      onGenerateRoute: (_) => _newHomeRoute(),
    );
  }
}
