import 'dart:async';

import 'package:flutter/material.dart';

import 'join_controller.dart';
import 'join_link.dart';
import 'join_problem.dart';
import 'step_widgets.dart';

const _codeGroup = 3;

/// How long the consent stays locked after another address replaced the one
/// on the screen.
const _changedAddressLock = Duration(seconds: 1);

/// Shows the step of the join flow that [controller] reached.
class JoinScreen extends StatelessWidget {
  const JoinScreen({required this.controller, required this.buildListening, super.key});

  final JoinController controller;

  /// Builds the step after the approval. The callback leaves the event.
  final Widget Function(JoinAdmitted admitted, VoidCallback onLeave) buildListening;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Elysium')),
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ListenableBuilder(
              listenable: controller,
              builder: (context, _) => switch (controller.state) {
                JoinIdle(:final problem, :final link) => _LinkStep(
                  problem: problem,
                  onOpen: controller.open,
                  onRetry: link == null ? null : controller.retry,
                ),
                JoinConfirming(:final link) => _ConfirmStep(
                  link: link,
                  onConfirm: controller.confirm,
                  onCancel: controller.cancel,
                ),
                JoinConnecting() => _ConnectStep(onCancel: controller.cancel),
                final JoinWaiting state => _WaitStep(
                  state: state,
                  onCheck: controller.checkNow,
                  onCancel: controller.cancel,
                ),
                final JoinAdmitted state => buildListening(state, controller.cancel),
              },
            ),
          ),
        ),
      ),
    );
  }
}

class _LinkStep extends StatefulWidget {
  const _LinkStep({required this.problem, required this.onOpen, required this.onRetry});

  final JoinProblem? problem;
  final ValueChanged<String> onOpen;
  final VoidCallback? onRetry;

  @override
  State<_LinkStep> createState() => _LinkStepState();
}

class _LinkStepState extends State<_LinkStep> {
  final _text = TextEditingController();

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final problem = widget.problem;
    return StepColumn(
      title: 'Not joined to an event',
      children: [
        if (problem != null) ProblemNote(problem),
        if (widget.onRetry != null) FilledButton(onPressed: widget.onRetry, child: const Text('Try again')),
        const Text(
          'Scan the code at the venue with the camera app of the phone. You can also paste the link here.',
          textAlign: TextAlign.center,
        ),
        TextField(
          controller: _text,
          decoration: const InputDecoration(labelText: 'Join link', border: OutlineInputBorder()),
          keyboardType: TextInputType.url,
          autocorrect: false,
          enableSuggestions: false,
          onSubmitted: widget.onOpen,
        ),
        FilledButton.tonal(onPressed: () => widget.onOpen(_text.text), child: const Text('Continue')),
      ],
    );
  }
}

class _ConfirmStep extends StatefulWidget {
  const _ConfirmStep({required this.link, required this.onConfirm, required this.onCancel});

  final JoinLink link;
  final ValueChanged<JoinLink> onConfirm;
  final VoidCallback onCancel;

  @override
  State<_ConfirmStep> createState() => _ConfirmStepState();
}

class _ConfirmStepState extends State<_ConfirmStep> {
  Timer? _lock;

  /// Another app can send a link while the listener reaches for the button.
  /// The lock gives the listener time to see the new address.
  @override
  void didUpdateWidget(_ConfirmStep oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.link, widget.link)) {
      _lock?.cancel();
      _lock = Timer(_changedAddressLock, () => setState(() => _lock = null));
    }
  }

  @override
  void dispose() {
    _lock?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final link = widget.link;
    return StepColumn(
      title: 'Connect to this venue?',
      children: [
        Text(link.address, style: Theme.of(context).textTheme.headlineSmall, textAlign: TextAlign.center),
        const Text('Continue only with a code from the staff of the venue.', textAlign: TextAlign.center),
        FilledButton(onPressed: _lock == null ? () => widget.onConfirm(link) : null, child: const Text('Connect')),
        TextButton(onPressed: widget.onCancel, child: const Text('Cancel')),
      ],
    );
  }
}

class _ConnectStep extends StatelessWidget {
  const _ConnectStep({required this.onCancel});

  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    return StepColumn(
      title: 'Connecting to the venue',
      children: [
        const CircularProgressIndicator(),
        TextButton(onPressed: onCancel, child: const Text('Cancel')),
      ],
    );
  }
}

class _WaitStep extends StatelessWidget {
  const _WaitStep({required this.state, required this.onCheck, required this.onCancel});

  final JoinWaiting state;
  final VoidCallback onCheck;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final problem = state.problem;
    return StepColumn(
      title: 'Show this code to staff',
      children: [
        FittedBox(
          child: Text(
            '${state.code.substring(0, _codeGroup)} ${state.code.substring(_codeGroup)}',
            style: Theme.of(context).textTheme.displayLarge,
            semanticsLabel: state.code.split('').join(' '),
          ),
        ),
        const Text('The app checks for the approval every 15 seconds while it is open.', textAlign: TextAlign.center),
        if (problem != null) ProblemNote(problem),
        FilledButton(onPressed: state.canCheck ? onCheck : null, child: const Text('Check now')),
        TextButton(onPressed: onCancel, child: const Text('Cancel')),
      ],
    );
  }
}
