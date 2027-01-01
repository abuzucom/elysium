import 'package:flutter/material.dart';

import 'join_problem.dart';

/// The text that tells the listener what went wrong and what helps.
String problemText(JoinProblem problem) => switch (problem) {
  JoinProblem.brokenLink => 'This is not a valid join link. Scan the code again.',
  JoinProblem.updateNeeded => 'This link needs a newer version of the app. Update the app.',
  JoinProblem.unreachable =>
    'The app cannot reach the venue. Check that the phone uses the network of the venue. '
        'The app may also need access to the local network in the phone settings.',
  JoinProblem.certificate =>
    'The app cannot verify the venue. The date of the phone may be wrong. '
        'Correct the date and try again. Otherwise ask staff.',
  JoinProblem.wrongVenue => 'This link does not belong to the server that answered. Do not join. Tell staff.',
  JoinProblem.unsupportedPhone => 'This phone has no secure hardware for its key. It cannot join.',
  JoinProblem.lockedPhone => 'The key of this phone is locked. Unlock the phone once and try again.',
  JoinProblem.unknownEvent => 'The venue does not know this event. Scan the current code.',
  JoinProblem.revoked => 'Staff ended the access of this phone.',
  JoinProblem.eventEnded => 'The access of this phone has ended.',
  JoinProblem.requestExpired => 'The request expired before staff approved it. Send a new one.',
  JoinProblem.busy => 'The venue received too many requests. The app has to wait before the next one.',
  JoinProblem.notReady => 'The venue cannot answer right now. Try again soon.',
  JoinProblem.connectionLost => 'The connection to the venue broke. Start the program again.',
  JoinProblem.usedElsewhere => 'Another device uses the access of this phone. Start the program again to take it back.',
  JoinProblem.failed => 'Something went wrong. Try again or ask staff.',
};

/// A column with even gaps.
class StepColumn extends StatelessWidget {
  const StepColumn({required this.title, required this.children, super.key});

  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      spacing: 16,
      children: [
        Text(title, style: Theme.of(context).textTheme.titleLarge, textAlign: TextAlign.center),
        ...children,
      ],
    );
  }
}

/// Announces the problem to a screen reader when it appears.
class ProblemNote extends StatelessWidget {
  const ProblemNote(this.problem, {super.key});

  final JoinProblem problem;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Semantics(
      liveRegion: true,
      child: Text(
        problemText(problem),
        style: theme.textTheme.bodyLarge?.copyWith(color: theme.colorScheme.error),
        textAlign: TextAlign.center,
      ),
    );
  }
}
