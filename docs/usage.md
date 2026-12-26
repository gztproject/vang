# Using the tuner

All pictures on this page come from the built-in simulator.

## The idea

A belt span under tension rings at a frequency that rises with the tension.
The Voron guide gives the frequency to aim for on a span of a known length:
about 110 Hz for the A and B belts and 140 Hz for the Z belts of a V2, both
on a 150 mm span. Pluck the span, read the frequency, turn the tensioner,
pluck again.

Belts on a CoreXY machine share the load. Tightening A changes B, and the
tension does not spread along the whole belt path until the head has moved.
That is why the tuner works in passes and moves the head between them
instead of chasing the final number in one go.

## Once: set the parking position

The target frequency only means something on a span of the right length, so
the head has to stand in the same, measured place every time. That place is
different on every printer, so the tuner ships without one and will not
park until you have saved yours.

![First run, before a parking position is saved](images/web-first-run.png)

1. Home the printer.
2. With your usual interface, jog the gantry until the span you are going to
   pluck has the reference length between the centres of its two pulleys.
   On a Voron 2.4 or Trident that is 150 mm from the centres of the front
   idlers to the centres of the X/Y joint idlers
   ([Voron guide](https://docs.vorondesign.com/tuning/secondary_printer_tuning.html)).
   Measure it with a ruler or calipers.
3. In the tuner open **Parking position and single moves** and press
   **Use current position** (on KlipperScreen: More, then **Park = here**).

The position is kept for next time. There is one for the A/B belts and a
separate one for the Z belts.

As an example only: on the 350 mm Voron 2.4 this tool was developed for, the
span measured 150 mm with the head near X175 Y100. Do not copy that. Measure
your own.

If you cannot get the reference length, measure what you have and enter it
under **Target and span for this belt**. The target is scaled to match (a
shorter span rings higher).

## The routine

![The routine and a held reading](images/web-tuner.png)

The right-hand side of the page (or the buttons on KlipperScreen) follows
these steps. The default passes are 10 Hz under, 5 Hz under, then the
target: 100, 105 and 110 Hz for the A/B belts.

**1. Loosen both belts a little.** Only before the first pass. Enough to be
clearly below the first target, not so much that the belts flap or skip.

**2. Settle, park, motors off.** Press **Run this step**. The tuner lists
what it is about to do and waits for you to confirm. It then:

- homes, if the printer is not homed,
- sweeps the head along both diagonals of the bed so the tension evens out
  (each diagonal runs one belt on a CoreXY machine),
- moves to your parking position,
- switches the motors off, if **Motors off afterwards** is ticked.

Motors off is worth it. With the steppers released the drivers go quiet and,
on most machines, the electronics fans stop after about half a minute. The
tuner relearns the background noise by itself as things quieten down.

**3. Pluck and adjust.** Press **Start listening** if it is not already
listening, choose the belt you are plucking and pluck the parked span with a
fingernail, once, like a guitar string. Read the number, turn the tensioner
a little, pluck again. Go back and forth between A and B until both read on
target for this pass. Each belt keeps its own last three plucks.

**4. Next pass.** Press **Go to next target** and run step 2 again. Because
the motors were off, the printer homes again first. Repeat until the final
target.

On the last pass, run step 2 once more after you think you are done and
pluck again. If the readings hold, press **Save reading** for each belt.

You do not have to follow the routine. The target buttons, the single moves
and the listening button all work on their own.

## Reading the screen

| On screen | Meaning |
|---|---|
| Big number | Frequency of the last pluck that was counted. It stays until the next one. |
| Low, tighten / High, loosen / On target | Where it is against the target for this pass. Each has its own colour and symbol. |
| Gauge | The same thing as a picture: a belt with a tooth per Hz, the green zone is the tolerance (1 Hz either side by default). |
| Signal quality | How cleanly the pluck stood out: the share of the vibration that sat in the one peak, and how far it rose above the background. |
| Vibration now | How much the printer is shaking at this moment. It should read "quiet" before you pluck. |
| Last three plucks, median | Separate plucks, not repeated analysis of one. The median is what **Save reading** stores. |
| Spectrum | Solid line: now. Dotted line: the last counted pluck, held. Grey line: the learned background. Shaded: the range being searched. |

A fainter number with "Measuring…" is a pluck still ringing. It becomes
final a moment later.

### Search ranges

| Range | A/B belts | Z belts | Use it when |
|---|---|---|---|
| Coarse | 60 to 220 Hz | 80 to 250 Hz | you have no idea where the belt is |
| Medium | 80 to 150 Hz | 105 to 185 Hz | normal tuning |
| Fine | 90 to 130 Hz | 120 to 160 Hz | the last few Hz, with other noises kept out |

A narrower range ignores more of what is not your belt. If you pluck and get
a note saying it heard something outside the range, either the belt is
further off than you thought (go wider) or you plucked a different span.

![A pluck outside the search range](images/web-phone.png)

### What it cannot tell you

- **Which belt.** The accelerometer hears a frequency. The reading is filed
  under whichever belt is selected on screen.
- **Which span.** Other spans of the same belt ring too, at other
  frequencies (shorter spans higher). Pluck the parked, measured span.
- **Whether a reading is the belt's own note or twice it.** A vibrating belt
  also tugs on its ends at double its frequency, and the toolhead can pick
  that up. If a reading is about double what you expect, look at the
  spectrum: with a partner peak at half the frequency, the lower one is the
  belt. Medium and Fine keep the double of a normal A/B belt (about 220 Hz)
  out of the search.

## Z belts

Select Z0 to Z3. The target becomes 140 Hz and the ranges shift up. The
differences from A/B:

- **Motors off** is unticked by default. With the Z motors released a
  Voron 2.4 gantry is held only by friction and can sink.
- The settling move takes the gantry down and back up instead of sweeping
  the bed.
- The Z parking position is separate, and may include a height.

The Voron guide measures Z belts on the fixed side of the belt, 150 mm from
the Z idler centres. A toolhead accelerometer is further from the Z belts
than from A/B, so expect weaker signals. This has not been tried on a
printer yet.

## Saved readings and tension

![Saved readings](images/web-tuner-light.png)

**Save reading** stores the median of the last plucks for the selected belt.
The table at the bottom of the page compares them:

- **From target**: how far each is from its target.
- **Tension**: an estimate in newtons from the ideal-string formula,
  tension = 4 × mass per metre × span² × frequency². Real belts are stiff
  and the mass per metre is a catalogue figure, so treat the newtons as
  rough.
- **Vs. pair**: each belt's tension against the average of its group (A
  with B, the Z belts with each other). Tension goes with the square of
  frequency, so 1 % more Hz is about 2 % more tension. This comparison is
  the number to trust.

## On KlipperScreen

![The KlipperScreen panel](images/klipperscreen-tuner.png)

Open **More**, then **Belt Tuner**. The panel shows the same reading, gauge
and spectrum. The buttons:

| Button | Does |
|---|---|
| Belt | steps through A, B, Z0 to Z3, Custom |
| the range button | steps through Coarse, Medium, Fine |
| Pass | steps through the targets of the routine |
| Start / Stop listening | opens or closes a session |
| Save | stores the reading for the selected belt |
| Settle and park | step 2 of the routine, after a confirmation screen |
| Motors off after | whether that step ends by switching the motors off |
| More | single moves (Home, Park, Settle move, Motors off), **Park = here**, relearn the noise, clear the plucks |

![Confirmation before moving](images/klipperscreen-confirm.png)

Leaving the panel ends a session it started. The screen is kept awake while
plucks are coming in. Target and span editing, saved-reading comparison and
diagnostics are on the web page only.

## Tips for clean readings

- Pluck once and let it ring. Rapid repeated plucks blur into one.
- Keep hands off the printer for the two seconds after **Start listening**
  while it learns the background. It says so on screen.
- Motors off and a cold hotend give the quietest printer. If a fan has to
  run, the tuner learns its hum as background within a few seconds; a hum
  right at your target frequency will still mask weak plucks.
- If the left and right belts differ in loudness, that is normal. One of
  them has a more direct path to the toolhead.
- A knock on the frame is ignored. So is a steady tone that does not die
  away.
- Stop listening when you are done. It also stops by itself after ten
  minutes without a pluck.

## When something is off

See [troubleshooting.md](troubleshooting.md). The **Diagnostics** section at
the bottom of the web page lists each moment the tuner heard something and
why it did or did not count it.

![Diagnostics](images/web-diagnostics.png)
