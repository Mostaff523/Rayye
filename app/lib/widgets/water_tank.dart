import 'package:flutter/material.dart';
import '../models/sensor_reading.dart';
import '../theme/app_theme.dart';

/// A tank gauge showing the last known [level] and its [age]. A level older
/// than [oldAfter] is greyed and marked "Old reading", so it never looks live.
/// A `null` [level] (never had one) draws an empty tank saying "No reading".
class WaterTank extends StatelessWidget {
  /// The Pi sends the tank levels every few seconds, so a value this old is
  /// no longer live.
  static const Duration oldAfter = Duration(minutes: 1);

  final double? level;
  final Duration? age;
  final String label;
  final double height;
  final double width;
  const WaterTank(
      {Key? key,
      required this.level,
      this.age,
      this.label = 'Tank',
      this.height = 80,
      this.width = 36})
      : super(key: key);

  @override
  Widget build(BuildContext context) {
    final level = this.level;
    final age = this.age;
    final old = level != null && age != null && age > oldAfter;
    final color = level == null || old
        ? AppTheme.bark
        : level > 40
            ? AppTheme.water
            : level > 20
                ? AppTheme.amber
                : Colors.red;
    return Column(children: [
      SizedBox(
          width: width,
          height: height,
          child:
              CustomPaint(
                  painter: _TankPainter(
                      level: level ?? 0, color: color, old: old))),
      const SizedBox(height: 4),
      Text(
          level == null
              ? 'No reading'
              : '${level.toInt()}%'
                  '${age == null ? '' : ', ${SensorReading.agoText(age)}'}',
          style: TextStyle(
              fontSize: 11, fontWeight: FontWeight.w600, color: color)),
      if (old)
        const Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(Icons.history, size: 11, color: AppTheme.bark),
          SizedBox(width: 2),
          Text('Old reading',
              style: TextStyle(
                  fontSize: 10,
                  fontStyle: FontStyle.italic,
                  color: AppTheme.bark)),
        ]),
      Text(label, style: const TextStyle(fontSize: 10, color: AppTheme.bark)),
    ]);
  }
}

class _TankPainter extends CustomPainter {
  final double level;
  final Color color;
  final bool old;
  _TankPainter({required this.level, required this.color, required this.old});

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width;
    final h = size.height;
    const r = 6.0;
    final shell = RRect.fromRectAndRadius(
        Rect.fromLTWH(0, 0, w, h), const Radius.circular(r));
    canvas.drawRRect(shell, Paint()..color = AppTheme.mist);
    canvas.drawRRect(
        shell,
        Paint()
          ..color = AppTheme.leaf.withOpacity(0.3)
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.5);
    final fillH = h * (level / 100);
    if (fillH > 1) {
      canvas.drawRRect(
        RRect.fromRectAndRadius(
            Rect.fromLTWH(0, h - fillH, w, fillH), const Radius.circular(r)),
        // An old level is a flat, faded fill: no live-water gradient.
        old
            ? (Paint()..color = color.withAlpha(64))
            : (Paint()
              ..shader = LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: [color.withOpacity(0.7), color])
                  .createShader(Rect.fromLTWH(0, h - fillH, w, fillH))),
      );
    }
  }

  @override
  bool shouldRepaint(_TankPainter before) =>
      before.level != level || before.color != color || before.old != old;
}
