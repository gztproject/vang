# Changelog

## 0.1.0 (unreleased)

First version, named Vang after the line that holds a sailing boat's boom
down. Tested by simulation only; not yet run on a printer.

- Background service that reads the printer's accelerometer through
  Klipper's API socket during a listening session and reports belt pluck
  frequencies.
- Web page with a large reading, tuner gauge, signal quality, live spectrum
  with the last pluck held, last three plucks and their median.
- KlipperScreen panel with the same reading, gauge and spectrum.
- Guided routine in passes (10 Hz under, 5 Hz under, target) with a settling
  move, parking and motors off between passes. Nothing moves without a
  confirmed request.
- Belts A, B, Z0 to Z3 and Custom, each with target, span, saved reading and
  tension comparison.
- Coarse, medium and fine search ranges, adjusted for Z belts.
- Diagnostics: reasons for uncounted plucks, live thresholds, raw recordings
  and offline replay.
- Installer and uninstaller that leave Klipper, Moonraker, Mainsail and
  KlipperScreen unmodified.
- Simulated printer for demos and tests.
