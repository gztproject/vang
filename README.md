# Vang

A live belt-tension tuner for Klipper printers, built for CoreXY machines
such as the Voron 2.4. You pluck a belt like a guitar string and read its
frequency on the printer's touchscreen or in a browser. It listens through
the accelerometer the printer already has for input shaping, so there is no
phone app and no microphone to hold against the belt.

On a sailing boat the vang is the line that pulls the boom down and keeps
the sail in tension. This one looks after belts.

![The tuner in a browser](docs/images/web-tuner.png)

*Picture from the built-in simulator, not from a printer.*

> **Status: 0.1.0, not yet run on a printer.** The signal processing follows
> a prototype that measured real belts on a Voron 2.4. This code base itself
> has so far only been tested against synthetic signals and a simulated
> printer. [docs/testing.md](docs/testing.md) says exactly what has and has
> not been checked, and how to try it safely on a machine.

## What it does

- Shows the plucked frequency in large figures with a tuner-style gauge and
  a plain verdict: low (tighten), high (loosen) or on target.
- Counts each pluck once, keeps the last three with their median, and holds
  the reading and its spectrum on screen until the next pluck.
- Walks you through a staged routine: loosen, settle the belts, park, switch
  the motors off, pluck, and work up to the target in passes (100, 105, then
  110 Hz by default), moving the head between passes.
- Three search ranges (coarse, medium, fine) for the A/B belts, with their
  own defaults for Z belts. Targets, span lengths and ranges are adjustable.
- Saves one reading per belt (A, B, Z0 to Z3, custom) and compares them,
  with an estimate of tension.
- A KlipperScreen panel and a web page that is linked from Mainsail. Both
  are thin screens over one small background service.
- Diagnostics that show why a pluck was or was not counted, live threshold
  adjustment, and raw recordings you can replay offline.

It cannot tell which belt or which span you plucked. It hears a frequency;
you tell it which belt you are working on.

## How it behaves on your printer

- Nothing moves when the tuner opens. Homing, parking, the settling move and
  switching the motors off happen only after you press the button and
  confirm what it lists.
- The accelerometer is read only while a listening session is open, and the
  session ends by itself when you leave, when nothing is plucked for a
  while, or when a print starts. With no screen open the service does not
  talk to Klipper at all.
- It refuses to listen or move during a print, and stands by while the
  printer is busy with anything else, such as a resonance test.
- It sends only a fixed set of commands (home, plain moves, motors off, or
  macros you name in its config). Screens cannot make it run other G-code.
- Klipper, Moonraker, Mainsail and KlipperScreen are not modified or forked.
  The installer adds a service, one panel link, one menu entry and one
  sidebar link, and the uninstaller removes exactly those.

## Install

On the printer's computer, as the user that runs Klipper:

```bash
git clone https://github.com/gztproject/vang.git ~/vang
```

```bash
cd ~/vang
```

```bash
./scripts/install.sh
```

Then open **More, Belt Tuner** on KlipperScreen, or **Belt Tuner** in
Mainsail's sidebar, or `http://<your-printer>:7136/` in any browser.
[docs/installation.md](docs/installation.md) has the details, the options
and how to remove it again.

To look at it first without a printer, in a clone on any computer with
Python and NumPy:

```bash
python3 -m belt_tuner demo --auto-pluck 3
```

and open `http://127.0.0.1:7136/`. Everything in the demo is simulated.

## Documentation

| | |
|---|---|
| [Installation and removal](docs/installation.md) | requirements, what the installer changes, updating, uninstalling |
| [Using the tuner](docs/usage.md) | the routine, the screens, Z belts, saved readings |
| [Configuration](docs/configuration.md) | `belt_tuner.conf`, with examples |
| [Troubleshooting](docs/troubleshooting.md) | when it does not hear a pluck, and other problems |
| [Testing](docs/testing.md) | automated tests, the simulator, and a first-run procedure for a real printer |
| [Design notes](docs/design.md) | how it works, why it is built this way, related projects |

## Requirements

- Klipper with an accelerometer in its config (`adxl345`, `lis2dw`, `lis3dh`,
  `mpu9250`, `icm20948` or `bmi160`), mounted on the toolhead.
- Python 3.8 or newer and NumPy. The installer sets NumPy up.
- Optional: KlipperScreen for the touchscreen panel, and a Mainsail that
  supports custom sidebar links (`.theme/navi.json`) for the link there.

Developed against Klipper v0.14 on Python 3.12 with NumPy 1.26 and 2.5.

## Related work

[Chordata](https://github.com/HydrateFrequently/Chordata) is an independent
project with the same core idea, built as a Klipper plugin with a Moonraker
component. If you prefer that shape, use it. This project differs in being
a separate service that leaves Klipper's and Moonraker's code and configs
alone, in having a KlipperScreen panel, and in the guided routine. No code
was taken from Chordata; its notes on belts sounding at twice their
frequency informed the documentation here. More in
[docs/design.md](docs/design.md#related-projects).

Target frequencies and the measuring method come from the
[Voron belt tensioning guide](https://docs.vorondesign.com/tuning/secondary_printer_tuning.html).

## Licence

Copyright (C) 2026 the Vang contributors. Licensed under the GNU General
Public License, version 3 or later. See [LICENSE](LICENSE).
