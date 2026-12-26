# Troubleshooting

Two places tell you most of what you need:

- **Diagnostics**, at the bottom of the web page: sample rate, lost samples,
  and a row for every moment the tuner heard something, with the reason it
  was or was not counted.
- **The log**, `~/printer_data/logs/belt-tuner.log`, readable from
  Mainsail's file browser. If the service does not start at all, look at
  `sudo journalctl -u belt-tuner -n 40` instead.

## The page does not open

| Check | How |
|---|---|
| Is the service running? | Mainsail power menu lists `belt-tuner`; or `systemctl status belt-tuner` |
| Did it refuse its config? | the log says which option or section it did not recognise |
| Is something else on the port? | change `[server] port` ([installation.md](installation.md#changing-the-port)) |
| Does the Mainsail link point at the wrong address? | run `./scripts/install.sh --host <name or IP you use in the browser>` |

## "Belt tuner service not reachable" on KlipperScreen

The panel could not reach the service on the printer. Start it from
Mainsail's power menu. If you changed the port, restart KlipperScreen so
the panel reads the new one.

## KlipperScreen shows an error instead of the panel

KlipperScreen shows "Unable to load panel belt_tuner" with the reason
underneath. "No such file or directory" means the link in
`~/KlipperScreen/panels/` is missing or points at a folder that has moved:
run the installer again. Any other text shown there is worth keeping, since
the panel has only been tried in a stand-in for KlipperScreen so far
([testing.md](testing.md)).

## "Klipper is not reachable"

The tuner talks to Klipper through `~/printer_data/comms/klippy.sock`. If
your Klipper uses another path (older installs used `/tmp/klippy_uds`), set
`[klipper] socket`. If Klipper is restarting, the tuner reconnects by itself.

## "No accelerometer is configured in Klipper"

The tuner uses the accelerometer from `printer.cfg`. If
`ACCELEROMETER_QUERY` works in the console, the tuner should find it. With
more than one chip, set `[klipper] accel_chip` to the section name.

## It listens but never shows a reading

Work down this list.

1. **Does "Vibration now" move when you tap the toolhead?** If not, the
   stream is not arriving: check Diagnostics for "Samples received" going
   up, and the log for accelerometer errors.
2. **Is it still "Learning the background noise"?** Hands off for two
   seconds. If something keeps disturbing it, it gives up waiting after
   about eight seconds and listens anyway.
3. **Is there a note about a sound outside the search range?** Switch to
   Coarse, or check that you are plucking the parked span.
4. **Open Diagnostics and pluck.** Each pluck should add rows:
   - *energy too spread out*: the pluck was weak against everything else
     that was vibrating. Switch the motors off, let fans stop, pluck more
     firmly. If your printer's plucks sit just under the limit, lower
     "Minimum concentration" a little.
   - *too close to the background* or *does not stand out*: the pluck
     barely rose above the noise. Same remedies. A fan humming near the
     target frequency can do this.
   - *does not decay, so not a pluck*: a steady tone, usually a fan or a
     motor holding position.
   - no rows at all: nothing reached the accelerometer. Pluck closer to the
     toolhead end of the span, or try the other belt to compare.
5. **Record it.** "Record 10 s of raw data" saves the raw signal while you
   pluck. The file can be replayed offline
   ([testing.md](testing.md#recordings)).

## Readings jump between two values

- **About double or half:** the belt's own note and its double are both
  present ([usage.md](usage.md#what-it-cannot-tell-you)). Use Medium or
  Fine.
- **A few Hz apart:** you may be plucking differently each time, or
  touching the belt while it rings. Pluck once, in the middle of the span,
  and let go.
- **Unrelated values:** another span or another part of the machine is
  ringing. Narrow the range.

## Readings drift down after a pass

That is the tension spreading along the belt path, and it is why the routine
moves the head and has you check again. Run step 2 and re-pluck.

## Readings differ from a phone app

A few Hz of difference between methods is normal: a phone app listens to
sound near where you hold it, this listens to the toolhead. What matters is
that both belts are measured the same way and end up equal. If the
difference is close to a factor of two, see above.

## "Home the printer before parking", or the routine stops

The tuner will not move an unhomed axis and will not move outside the axis
limits Klipper reports. After **Motors off** the printer has to home again,
which **Run this step** does for you. If a step fails, the message Klipper
gave is shown on screen and nothing further is sent.

## The gantry sinks when the motors go off

`M84` releases the Z motors too. Untick **Motors off afterwards**, or see
[configuration.md](configuration.md#keeping-the-z-motors-on-while-tuning-ab).

## "Lost-sample gaps" or "Buffer overflows" above zero

A few gaps do no harm; the tuner discards the damaged stretch and carries
on. Steadily rising numbers mean the accelerometer link is struggling: on a
CAN toolhead check the bus speed and wiring, the same things that would
trouble input shaper measurements.

## Listening stops by itself

By design: when no screen has shown the tuner for 20 seconds, after ten
minutes without a pluck, after 30 minutes in total, or when a print starts.
The reason is shown on screen. The limits are in `[session]`.

## Input shaper calibration while the tuner is open

Stop listening first. If you forget, the tuner stands by while the printer
is busy and resumes afterwards. It reads the same accelerometer stream
Klipper uses and does not send the chip any commands of its own.

## Removing it

[installation.md](installation.md#uninstalling).
