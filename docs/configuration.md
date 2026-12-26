# Configuration

The tuner works without any configuration. Everything here is optional.

There are two places where settings live:

- **`~/printer_data/config/belt_tuner.conf`** is for things you set once.
  Edit it in Mainsail's config editor, then restart the `belt-tuner` service
  from Mainsail's power menu. The installed file lists every option with its
  default, commented out; [config/belt_tuner.conf](../config/belt_tuner.conf)
  is the same file.
- **The tuner's own screens** store what you change while tuning: a belt's
  target and measured span, the parking positions, saved readings, and any
  detection thresholds you adjust under Diagnostics. Those are kept in
  `~/printer_data/belt_tuner/state.json`.

A mistyped option or section name stops the service from starting, with the
reason in `~/printer_data/logs/belt-tuner.log`. It does not get silently
ignored.

## Sections

| Section | What it holds |
|---|---|
| `[server]` | address and port of the web page |
| `[klipper]` | Klipper's API socket and which accelerometer to use |
| `[session]` | when a listening session ends by itself |
| `[tuning]` | tolerance, the passes of the routine, what the gauge and spectrum show |
| `[motion]` | whether the tuner may move the printer, and how |
| `[belts ab]`, `[belts z]`, `[belts custom]` | target, reference span, belt mass and search ranges per belt group |
| `[detector]` | signal-processing thresholds |

## Examples

### A different target

A printer whose builder recommends 120 Hz on a 150 mm span for A/B, tuned in
four passes:

```ini
[belts ab]
target: 120

[tuning]
stages: -15, -10, -5, 0
```

The search ranges move with the target in proportion, unless you set
`coarse`, `medium` or `fine` yourself. Use `stages: 0` to skip the passes
and aim straight at the target.

### 9 mm A/B belts

Only the tension estimate depends on this:

```ini
[belts ab]
belt_mass: 12.6
```

### Your own homing or parking macros

If homing needs more than `G28` on your machine, or you already have a macro
that parks for belt tuning:

```ini
[motion]
home_gcode: MY_HOME_ALL
park_gcode: PARK_FOR_BELTS
```

With `park_gcode` set, the tuner calls it instead of moving to its own saved
position. These three options (`home_gcode`, `park_gcode`,
`motors_off_gcode`) are the only way to make the tuner send anything other
than plain moves, and only you can set them, in this file.

### Keeping the Z motors on while tuning A/B

`M84` releases every motor, including Z. If your gantry sinks when that
happens, either untick **Motors off afterwards** on screen, or change the
default:

```ini
[belts ab]
motors_off: false
```

### Never move the printer

```ini
[motion]
allow_motion: false
```

The tuner then only listens. The buttons for homing, parking and motors off
are disabled, and the service refuses those requests whoever sends them.

### Choosing the accelerometer

By default the tuner uses the chip named by `accel_chip` in
`[resonance_tester]`, or the only one configured. With several chips, name
the section from `printer.cfg`:

```ini
[klipper]
accel_chip: adxl345 hotend
```

### Reachable from the printer only

To let only KlipperScreen on the printer itself reach the tuner, and not
other devices on your network:

```ini
[server]
host: 127.0.0.1
```

The Mainsail link stops working with this setting.

### Echo readings to the Klipper console

```ini
[session]
console_output: true
```

Each counted pluck then also appears in the console as a line such as
`Belt tuner: A 109.6 Hz (-0.4 Hz, on target)`. This needs `[respond]` in
`printer.cfg`.

### Stricter or looser detection

Better done live on the web page (Diagnostics, Detection thresholds), where
you can see the effect at once and go back with one button. Once you have
values you like, make them permanent here:

```ini
[detector]
min_concentration: 0.30
require_onset: true
```

What the main ones mean:

| Option | Default | Meaning |
|---|---|---|
| `min_concentration` | 0.25 | share of the vibration energy between 20 and 300 Hz that must sit within 5 Hz of the peak. On the printer the prototype was tried on, real plucks scored 0.26 to 0.43; 0.55 rejected nearly all of them |
| `min_snr_db` | 9 | how far the peak must rise above the learned background |
| `min_prominence_db` | 9 | how far the peak must rise above the typical level across 20 to 300 Hz |
| `require_onset` | false | only count a peak that follows a sudden rise in vibration |
| `max_bandwidth_hz` | 0 (off) | reject peaks wider than this |
| `max_event_s` | 2.5 | a tone lasting longer than this is treated as a fan or motor, not a pluck |
| `axes` | xyz | which accelerometer axes to use |
| `window_s` | 0.8 | length of signal analysed each time |

## Where the park position is

Not in this file, on purpose. The right position depends on the printer and
has to be measured ([usage.md](usage.md#once-set-the-parking-position)). It
is saved from the tuner's screen into `state.json`.

## Environment variable for the panel

The KlipperScreen panel finds the service on the same machine and reads the
port from `belt_tuner.conf`. If your service runs somewhere unusual, set
`BELT_TUNER_URL` (for example `http://127.0.0.1:7200`) in KlipperScreen's
service environment.
