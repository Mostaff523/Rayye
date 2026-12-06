import 'package:flutter/material.dart';

import '../theme/app_theme.dart';

/// A one-line progress / result box: blue drop while working or on success,
/// amber warning when [warning] is set (rejected, failed, expired, error).
class StatusBanner extends StatelessWidget {
  final String label;
  final bool warning;
  final EdgeInsetsGeometry margin;

  const StatusBanner({
    Key? key,
    required this.label,
    this.warning = false,
    this.margin = const EdgeInsets.only(bottom: 16),
  }) : super(key: key);

  @override
  Widget build(BuildContext context) {
    final color = warning ? AppTheme.amber : AppTheme.water;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      margin: margin,
      decoration: BoxDecoration(
        color: color.withAlpha(38),
        borderRadius: BorderRadius.circular(10),
      ),
      child: Row(children: [
        Icon(warning ? Icons.warning_amber_rounded : Icons.water_drop_outlined,
            color: color),
        const SizedBox(width: 8),
        Expanded(child: Text(label)),
      ]),
    );
  }
}
