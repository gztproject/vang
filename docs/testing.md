# Testing

This page keeps three things apart:

1. what was measured **on a real printer** (with an earlier prototype),
2. what has been checked **by simulation** (this code base), and
3. what **still has to be tried on a printer**, with a procedure for it.

## What is known from a real printer

Before this project existed, a prototype script using the same method was
run on a Voron 2.4 350 with an ADXL345 on a CAN toolhead board. From that:

- Tightening a belt step by step gave a steadily rising series of readings
  (103.3, 104.5, 105.6 … 110.3, 110.7 Hz), repeatable near the target.
- Real plucks put 26 to 43 % of the 20–300 Hz vibration energy within 5 Hz
  of the peak. A 25 % limit worked; 55 % rejected nearly everything, and so
  did demanding two valid analysis windows in a row.
- One belt was easier to hear than the other.
- Other spans rang at other frequencies (77.9 and 177.6 Hz were seen), so a
  clean peak does not identify the belt or the span.
- Readings were cleaner with the motors off, and a routine of small passes
  with a head move between them worked well.

The defaults and the routine in this project are built on those findings.
The prototype's code is not part of this repository.

## What has been checked by simulation

Nothing below involved a printer.

| Area | How it was checked |
|---|---|
| Detector | synthetic accelerometer signals: sensor noise at the ADXL345's data-sheet level, decaying plucks, knocks, steady tones, lost samples, odd sample rates (`tests/test_dsp.py`) |
| Service | the real service code talking to a simulated Klipper API socket that streams synthetic data and obeys G-code (`tests/test_service.py`) |
| KlipperScreen panel | the real panel file inside a stand-in for KlipperScreen, on GTK 3, against the simulated service (`tests/test_panel.py`) |
| Installer | the helper functions and both shell scripts on a throw-away folder shaped like a printer's home, without the sudo steps (`tests/test_setup.py`) |
| Config and recordings | the example config, error reporting, and replay of recordings in both file formats (`tests/test_config.py`) |
| Web page | looked at in a browser against the simulator; screenshots in `docs/images` |

Among the behaviours the tests pin down:

- silence gives no readings; the prototype's tightening series is tracked to
  within 0.3 Hz; synthetic plucks made as weak as the real ones
  (concentration just above 25 %) are still counted, at least 27 of 30
- one pluck gives one reading; a second pluck gives a second
- knocks, steady tones and peaks outside the search range are not counted
- the accelerometer is read only during a session, and the stream closes
  when the session ends, when no screen is connected, or when a print starts
- nothing moves without a confirmed request; parking needs a saved position
  and a homed printer; moves are refused during a print
- listening pauses while the printer moves and relearns the noise afterwards
- a Klipper restart or a lost accelerometer is survived
- installing and then uninstalling leaves a folder byte-for-byte as it was

Run them with:

```bash
python3 -m pytest
```

They need NumPy and pytest. The panel tests are skipped where GTK 3 or a
display is missing. The suite was run on Linux with Python 3.12 under both
NumPy 1.26 and NumPy 2.5.

### Limits of the simulation

The synthetic pluck is a decaying sine with a short burst at the start. A
real belt on a real frame has harmonics, a toolhead with resonances of its
own, cross-talk between belts and whatever your fans do. The simulation
shows the logic is right; it cannot show that the thresholds suit your
machine. That is what the diagnostics and recordings are for.

## Trying it without a printer

```bash
python3 -m belt_tuner demo --auto-pluck 3 --freq 107 --drift 0.4
```

starts the service together with a simulated printer and opens
`http://127.0.0.1:7136/`. Plucks arrive every three seconds and creep up to
110 Hz. The simulated printer homes, parks and switches its motors off when
asked.

To see the KlipperScreen panel on a desktop, with the demo running:

```bash
python3 tools/preview_panel.py
```

`python3 tools/make_screenshots.py` regenerates the pictures in
`docs/images`.

## First run on a printer

Not yet done. This is the order to do it in, safest steps first. Stop at
the first step that does not behave as described and note what happened.

Have the printer idle, cold, with nothing on the bed.

**A. Install, listen only**

1. `./scripts/install.sh --dry-run`, read it, then `./scripts/install.sh`.
   *Expect:* it ends with "Belt Tuner 0.1.0 is running" and the page
   address.
2. Open the web page. *Expect:* "Printer idle …" and the name of your
   accelerometer in the header. Nothing has moved.
3. Check Klipper's log or console: nothing new should appear from opening
   the page.
4. Press **Start listening**. *Expect:* "Learning the background noise" for
   about two seconds, then "Listening". Open Diagnostics: the sample rate
   should be near 3200 Hz for an ADXL345, with "Samples received" rising
   and gaps, errors and overflows at zero.
5. Tap the toolhead. *Expect:* "Vibration now" jumps; no reading is counted.
6. Pluck a belt by hand, anywhere. *Expect:* a reading, or a row in
   Diagnostics saying why not.
7. Press **Stop listening**. Close the page, wait a minute, and confirm that
   the printer behaves as usual (run `ACCELEROMETER_QUERY`).

If plucks are not counted at this stage, press **Record 10 s of raw data**
while plucking a few times and keep the file. See *Recordings* below.

**B. Compare with what you know**

8. Park the head where you tuned before, switch the motors off from your
   usual interface, start listening and pluck the measured span.
   *Expect:* a reading close to what the prototype or a phone app gave.
9. Pluck the same span five times. *Expect:* readings within about 1 Hz of
   each other, and one reading per pluck.
10. Pluck a different span. *Expect:* a different frequency, or the note
    about a sound outside the range.

**C. Let it move**

Keep a hand near the emergency stop the first time.

11. Home from your usual interface and jog to your measured position. In
    the tuner press **Use current position**.
12. Jog the head somewhere else, then in the tuner press **Park** under
    "Parking position and single moves". *Expect:* a confirmation that
    names the coordinates, then one move to that position, lifting Z first
    if the nozzle is below 10 mm.
13. Press **Settle move**. *Expect:* after confirmation, two laps along
    both diagonals of the bed, staying 30 mm inside the axis limits.
14. Press **Run this step** with "Motors off afterwards" ticked. *Expect:*
    the list of steps, then settle, park, motors off. Listening pauses
    during the moves and relearns the noise afterwards.
15. Press **Run this step** again. *Expect:* it homes first this time,
    because the motors were off.

**D. A real tuning session**

16. Follow [usage.md](usage.md#the-routine) from a slightly loosened state
    through 100, 105 and 110 Hz.
17. Save a reading for A and B and look at the comparison.

**E. KlipperScreen**

18. Open More, Belt Tuner. *Expect:* the panel as in the pictures. If
    KlipperScreen shows an error box instead, copy its text.
19. Repeat steps 4 to 6 and 14 from the touchscreen.
20. Leave the panel. *Expect:* listening stops.

**F. Things to watch for and report**

- CPU load of the `belt-tuner` process while listening (`top`). On a 2017
  laptop processor the detector used about 1.5 % of one core on synthetic
  data. A Raspberry Pi 4 is several times slower, so somewhere under 10 %
  of one core is the expectation. This has not been measured on a Pi.
- Any "Timer too close", "MCU shutdown" or CAN errors in Klipper's log. None
  are expected: the tuner reads the same stream that input shaper
  measurements use and sends the chip nothing.
- Whether the Z gantry stays put with the motors off.
- Z belts: whether plucks are heard at all from the toolhead.
- Start a print with the page open. *Expect:* listening stops and the tuner
  refuses to start again until the print is over.

## Recordings

A recording is the raw accelerometer signal, saved so that the detector can
be re-run on it later with different settings. Two ways to make one:

- on the web page: Diagnostics, **Record 10 s of raw data** (during a
  session). The file appears as a download link there and is kept in
  `~/printer_data/belt_tuner/captures/` (the newest 30 are kept).
- from a shell: `python -m belt_tuner record --seconds 15 plucks.npz`

Replay it anywhere, no printer needed:

```bash
python3 -m belt_tuner replay plucks.npz --band 80-150 --windows
```

This prints every analysis window that saw something, why it was or was not
counted, and the plucks found. Try other settings with `--set`, for example
`--set min_concentration=0.2`. Klipper's own raw CSV files (from
`ACCELEROMETER_MEASURE`) can be replayed the same way.

A few recordings from a real printer, with the frequencies you expected,
are the most useful thing to add to this project: they would turn the
thresholds from "matches the prototype's notes" into "tested on data".
