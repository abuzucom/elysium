import 'package:flutter/material.dart';

import '../join/join_controller.dart';
import '../join/step_widgets.dart';
import 'listening_controller.dart';
import 'program_player.dart';

/// The step after the approval. It owns the session and ends it when the
/// listener leaves.
class ListeningStep extends StatefulWidget {
  const ListeningStep({required this.admitted, required this.newPlayer, required this.onLeave, this.now, super.key});

  final JoinAdmitted admitted;
  final ProgramPlayer Function() newPlayer;
  final VoidCallback onLeave;

  /// The monotonic clock of the session. Null selects the system one.
  final Duration Function()? now;

  @override
  State<ListeningStep> createState() => _ListeningStepState();
}

class _ListeningStepState extends State<ListeningStep> {
  late final ListeningController _controller = ListeningController(
    service: widget.admitted.service,
    firstToken: widget.admitted.token,
    newPlayer: widget.newPlayer,
    now: widget.now,
  );

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: _controller,
      builder: (context, _) {
        final leave = TextButton(onPressed: widget.onLeave, child: const Text('Leave'));
        return switch (_controller.state) {
          ListeningReady(:final problem) => StepColumn(
            title: 'Staff approved this phone',
            children: [
              if (problem != null) ProblemNote(problem),
              const Text('Connect headphones first. The program starts at once.', textAlign: TextAlign.center),
              FilledButton(onPressed: _controller.play, child: const Text('Play')),
              leave,
            ],
          ),
          ListeningConnecting() => StepColumn(
            title: 'Connecting to the program',
            children: [
              const CircularProgressIndicator(),
              TextButton(onPressed: _controller.stop, child: const Text('Stop')),
            ],
          ),
          final ListeningPlaying state => StepColumn(
            title: _playingTitle(state),
            children: [
              FilledButton(onPressed: _controller.stop, child: const Text('Stop')),
              leave,
            ],
          ),
          ListeningEnded(:final problem) => StepColumn(
            title: 'The program ended for this phone',
            children: [ProblemNote(problem), leave],
          ),
        };
      },
    );
  }
}

String _playingTitle(ListeningPlaying state) {
  if (state.isReconnecting) {
    return 'The connection broke. The app tries again.';
  }
  return state.hasProgram ? 'The program is playing' : 'Waiting for the program';
}
