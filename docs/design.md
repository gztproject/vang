# Design notes

How the tuner is put together, and why. Useful if you want to change it,
audit it before letting it near your printer, or compare it with other
tools.

## The shape of it

```
 KlipperScreen panel ──┐                          ┌── klippy.sock (control: status, G-code)
 (GTK, on the printer) │   HTTP + event stream    │
                       ├──►  belt-tuner service ──┤
 Web page ─────────────┘     (one Python process) └── klippy.sock (accelerometer stream,
 (any browser, linked                                  open only during a session)
  from Mainsail)
```

One small service owns everything that matters: the connection to Klipper,
the signal processing, the rules about when the printer may move, and the
saved data. The two screens are thin. They show what the service reports
and send it requests; neither contains tuning logic, so they cannot disagree
with each other.

| Part | File | Job |
|---|---|---|
| Signal processing | `belt_tuner/dsp.py` | turns accelerometer samples into "a pluck at 109.6 Hz" or a reason why not |
| Klipper link | `belt_tuner/klippy.py` | Klipper's API socket: JSON messages ending in byte 0x03 |
| Session and motion rules | `belt_tuner/tuner.py` | when to listen, what may move, state shown on screen |
| Web server | `belt_tuner/httpd.py` | serves the page, the state and a live event stream |
| Settings and saved data | `belt_tuner/config.py`, `store.py` | `belt_tuner.conf`, `state.json` |
| Recording and replay | `belt_tuner/capture.py` | raw data to a file and back through the detector |
| Simulated printer | `belt_tuner/simulator.py`, `synth.py` | a stand-in Klipper socket for demos and tests |
| Web page | `belt_tuner/web/` | plain HTML, CSS and JavaScript, no build step, nothing loaded from the internet |
| KlipperScreen panel | `klipperscreen/belt_tuner.py` | GTK panel drawn with cairo |
| Installer | `scripts/`, `belt_tuner/setup_helpers.py` | reversible edits to the printer's setup |

The only dependency beyond Python's standard library is NumPy.

## Why a separate service

Three places could have held the logic.

**Inside Klipper, as an extras module.** This is what Chordata does. It gets
direct access to the accelerometer, but the code then runs inside the
process that drives the motors, it has to be linked into Klipper's source
folder, it needs a section in `printer.cfg`, and a Klipper restart to load
or remove. A mistake there is a printer fault.

**Inside Moonraker, as a component.** Moonraker would then forward data to
the screens, which is neat, but it again means linking code into another
project's folder and editing `moonraker.conf`, and FFT work on Moonraker's
event loop.

**A process of its own.** Klipper already offers everything needed over its
API socket: the accelerometer stream, printer status, and running G-code.
A separate process can crash, be stopped or be uninstalled without Klipper
or Moonraker noticing. That matched the brief ("minimal and reversible") and
is the choice made here. The cost is one more service and one more port.

## Why these two screens

**KlipperScreen** loads panels by file name from its `panels` folder and
menu entries from `KlipperScreen.conf`, so a panel can be added with a link
and four lines of config. No fork is needed. The panel talks to the service
over HTTP on the same machine rather than through Moonraker, so it keeps
working whatever Moonraker is doing.

**Mainsail** has no plugin system, but it reads extra sidebar links from
`.theme/navi.json`. The link opens the service's own page. Because that page
is on another port the link must contain the printer's address, which is the
one thing the installer has to guess (and `--host` corrects).

## Listening sessions

The accelerometer stream is the costly part, so it is tied to a session:

- A screen asks to start listening. The service opens a second connection
  to Klipper and subscribes to the accelerometer's dump endpoint (for
  example `adxl345/dump_adxl345`), the same one Klipper's own resonance
  tools use.
- Klipper keeps the chip measuring for as long as that connection has a
  subscriber, and stops it when the connection closes. Ending a session is
  therefore just closing the connection; there is no "stop" command that
  could get lost.
- A session ends when the user stops it, when no screen has asked for state
  for 20 seconds, after 10 minutes without a pluck, after 30 minutes in
  total, when a print starts, or when Klipper goes away for more than two
  minutes.

With no screen open the service holds no connection to Klipper at all. With
a screen open but not listening, it asks Klipper for status once a second.

While the printer is moving, whether on the tuner's request or anyone
else's, incoming data is thrown away and the background noise is learned
afresh afterwards.

## From samples to a reading

Klipper sends batches of `[time, x, y, z]` roughly ten times a second. The
detector works on its own fixed-size blocks so that results do not depend
on how the batches happen to be cut.

1. **Sample rate** is measured from the timestamps, not assumed.
2. **Window.** About five times a second, the most recent 0.8 s is taken,
   its average removed, shaped with a Hann window, and transformed with an
   8192-point FFT. The power of the chosen axes is added together.
3. **Background.** A per-frequency background level is learned at the start
   (about two seconds) and kept up to date from quiet moments. A steady
   tone that appears later, such as a fan spinning up, is absorbed into it.
4. **Candidate.** The strongest peak inside the search range is located,
   with interpolation between FFT bins.
5. **Gates.** The candidate must rise above the background (9 dB), stand
   out from the typical level across 20–300 Hz (9 dB), hold at least 25 %
   of that band's energy within 5 Hz of itself, and not sit on the edge of
   the search range. Optional gates check peak width and whether a sudden
   rise in vibration came first.
6. **Events.** Consecutive windows that pass with nearly the same frequency
   are one pluck, not several. The pluck's frequency is taken from its best
   window. It is reported once, when it has faded or been replaced. A tone
   that never fades is not a pluck.

Steps 2, 4 and the 25 % figure in step 5 are the prototype's method, kept as
it was validated. The background per frequency, the event grouping and the
onset detector are additions.

### What was looked into, and what was left out

*Telling plucks from knocks.* A knock spreads its energy over many
frequencies; a pluck concentrates it. Concentration is therefore the main
defence, with the onset detector and the "must fade" rule beside it. The
brief asked not to rely on concentration alone to tell spans apart, and the
tuner does not try to: it reports the frequency it heard and leaves the
question of which span to the user, with a visible note when a clean tone
arrives from outside the search range.

*Requiring several windows in a row.* Tried by the prototype on the printer
and found too strict, so a single good window counts. The event grouping
gives the benefit (one reading per pluck) without the cost.

*Harmonics.* A belt tugs on its anchors at twice its own frequency, and a
toolhead sensor can pick up either. The tuner lists the strongest peaks in
the spectrum so that this can be seen, but it does not yet try to decide
between a note and its double by itself. Doing that well needs recordings
from real printers.

*Automatic belt identification.* Not attempted. With a CoreXY toolhead
sensor the two belts produce similar signals, and the brief was explicit
that the tool must not suggest otherwise.

## Rules about movement

The service is the only thing that sends G-code, and only in these cases:

| Request | What is sent |
|---|---|
| Home | `G28`, or your `home_gcode` |
| Settle move | saved-state wrapper, absolute `G0` moves along both bed diagonals inside the axis limits Klipper reports (for Z belts: down and back up), `M400` |
| Park | saved-state wrapper, optional Z lift, one `G0` to the position you saved, `M400`; or your `park_gcode` |
| Motors off | `M84`, or your `motors_off_gcode` |
| Routine step | the above in order, each only if needed |
| Console echo (off by default) | `RESPOND` with the reading |

Every one of these needs a request that carries an explicit confirmation,
which the screens send only after showing what will happen. The service
refuses when a print is running or paused, when Klipper is not ready, when
an axis that would move is not homed, when the target lies outside the axis
limits, and when `allow_motion` is off. Screens cannot supply G-code:
requests name an action, and the service builds the commands.

Requests that change anything must come from the tuner's own page (the
`Origin` header is checked) so that another website open in your browser
cannot drive the printer through it. There is no login. Like Mainsail in
its default setup, the page is meant for a trusted home network and should
not be exposed to the internet.

## Load on the printer

- The stream is the same one input shaper measurements use: about 3200
  samples a second from an ADXL345, sent by the toolhead board in the same
  way. The tuner adds nothing to CAN traffic beyond that, and sends the
  chip no commands.
- Klipper's own share of the work is forwarding batches to one more socket.
- The analysis is five FFTs of 8192 points a second per axis. Fed synthetic
  data at real-time rate, the detector used about 1.5 % of one core of a
  2017 laptop processor. It has not been measured on a Raspberry Pi.
- The service runs at reduced priority (`Nice=10`) so that Klipper always
  wins when the two compete.

## Saved data

`~/printer_data/belt_tuner/state.json` holds parking positions, per-belt
targets and spans, saved readings and threshold overrides. It is written to
a temporary file and renamed, so a power cut cannot leave half a file.
Recordings go to `captures/` beside it; the newest 30 are kept and older
ones are removed.

## Related projects

Looked at before starting, so as not to rebuild something that exists.

| Project | What it is | Relation to this one |
|---|---|---|
| [Chordata](https://github.com/HydrateFrequently/Chordata) | live pluck tuner using the accelerometer; Klipper extras module plus Moonraker component plus web page | same idea, different shape. Runs inside Klipper and Moonraker; no KlipperScreen panel or guided routine at the time of writing. If that shape suits you, use it |
| [Klippain ShakeTune](https://github.com/Frix-x/klippain-shaketune) | belt comparison graphs from a motor-driven frequency sweep | compares the two belt paths' response; does not give a pluck frequency to tune against. Complementary |
| Klipper's `TEST_RESONANCES` and belt graphs | built-in sweep and plots | as above, and offline |
| Phone apps and microphones | the usual way | what this replaces; no toolhead sensor needed, but fiddly and easily confused by room noise |

No code from any of them is used here. Chordata's documentation of the
double-frequency effect is the source for the note on harmonics above.

The decision to build separately rather than extend Chordata came down to
wanting the logic outside Klipper's process, a KlipperScreen panel, and the
staged routine, which together would have meant restructuring rather than
extending it.

## Names

The project is called Vang, in keeping with Klipper's sailing vocabulary.
The pieces it installs keep plain names so that they explain themselves on
a printer: the `belt-tuner` service, `belt_tuner.conf`, and "Belt Tuner" in
the KlipperScreen menu and the Mainsail sidebar.

## Not done yet

- Any run on a real printer ([testing.md](testing.md)).
- Telling a belt's note from its double automatically.
- A Fluidd entry point. Only the plain browser address works there.
- Translations; the panel and page are English only.
- Printers other than CoreXY. Nothing prevents use on other kinematics with
  the Custom belt, but the settling move and the defaults assume CoreXY.
