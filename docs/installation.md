# Installation and removal

## What you need

- A printer running Klipper and Moonraker, with an accelerometer in
  `printer.cfg` (the one you use for input shaping).
- SSH access once, to install. Day-to-day use needs no SSH.
- Python 3.8 or newer. NumPy is installed for you.
- About 80 MB of disk space for the tuner's own Python environment (none if
  you let it use Klipper's).

Install while the printer is idle. Nothing in the installation touches a
running print, but KlipperScreen is restarted at the end so the new menu
entry shows up (it is left alone if a print is running).

## Get the code onto the printer

The folder has to live on the printer's computer, by convention at
`~/klipper-belt-tuner`.

From a git repository the printer can reach:

```bash
git clone <address-of-your-repository> ~/klipper-belt-tuner
```

Or copy the folder from your computer:

```bash
scp -r klipper-belt-tuner pi@your-printer.local:~/
```

## Install

```bash
cd ~/klipper-belt-tuner
```

```bash
./scripts/install.sh --dry-run
```

The dry run lists what would be done and changes nothing. When you are happy
with it:

```bash
./scripts/install.sh
```

Run it as the user that runs Klipper, not with `sudo`. It asks for your
sudo password itself for the system service.

When it finishes it prints the address of the web page. You then have:

- **KlipperScreen:** More, then Belt Tuner.
- **Mainsail:** reload the page; Belt Tuner is in the sidebar and opens in a
  new tab.
- **Any browser:** `http://<your-printer>:7136/`

### What the installer changes

| What | Where | Why |
|---|---|---|
| Python environment with NumPy | `~/belt-tuner-env` | the service's only dependency |
| Settings file (only if missing) | `~/printer_data/config/belt_tuner.conf` | editable from Mainsail; everything in it starts commented out |
| System service | `/etc/systemd/system/belt-tuner.service` | starts the tuner at boot; needs sudo |
| One line | `~/printer_data/moonraker.asvc` | lets you restart the service from Mainsail |
| A link to the panel | `~/KlipperScreen/panels/belt_tuner.py` | KlipperScreen only loads panels from that folder |
| One line | `~/KlipperScreen/.git/info/exclude` | keeps KlipperScreen's update check from reporting the link as a change |
| A marked block of four lines | `KlipperScreen.conf` | the menu entry, placed above KlipperScreen's auto-generated part |
| One entry | `~/printer_data/config/.theme/navi.json` | the sidebar link in Mainsail |

`printer.cfg` and `moonraker.conf` are not touched. Klipper is not
restarted.

The service keeps its data in `~/printer_data/belt_tuner/` (saved readings,
your parking position, recordings) and writes its log to
`~/printer_data/logs/belt-tuner.log`, which you can read from Mainsail.

### Options

| Option | Effect |
|---|---|
| `--dry-run` | show what would be done, change nothing |
| `--host NAME` | the printer's name or address as you type it in your browser, used for the Mainsail link. Default: `<hostname>.local` if the printer announces itself that way, else its IP address |
| `--embed` | open the tuner inside Mainsail instead of in a new tab (needs a recent Mainsail; its documentation lists the `embed` target from version 2.20) |
| `--use-klippy-env` | run with Klipper's Python environment instead of creating `~/belt-tuner-env` |
| `--python PATH` | run with a Python of your choice that has NumPy |
| `--no-klipperscreen` | skip the KlipperScreen panel |
| `--no-mainsail` | skip the Mainsail link |
| `--no-service` | skip the system service (no sudo needed; you start the tuner yourself) |
| `--no-restart` | do not restart KlipperScreen |
| `--printer-data DIR`, `--klipperscreen-dir DIR`, `--klipperscreen-conf FILE` | for installations in unusual places |

### About the Python environment

The installer tries these in order and uses the first that works:

1. `--python PATH`, if you gave one.
2. `~/belt-tuner-env`, creating it and installing NumPy from a ready-made
   package. It never compiles NumPy on the printer; if no ready-made package
   exists for your system it gives up on this step.
3. Klipper's own environment, `~/klippy-env`, which has NumPy on any printer
   that does input shaper calibration. It is only used, never changed.
4. The system Python, if it has NumPy (`sudo apt install python3-numpy`).

### About the Mainsail link

Mainsail's sidebar can only link to a full address, so the link contains
your printer's name or IP. If the printer's address changes, or the link
does not open, run the installer again with the right `--host`, for example
`./scripts/install.sh --host 192.168.1.50`. Running the installer again is
always safe.

The installer does not add a link to Fluidd. Use the browser address there,
or bookmark it.

## Check that it works

1. Open the web page. The header should read "Printer idle" and name your
   accelerometer.
2. Press **Start listening**, keep your hands off for a couple of seconds,
   then tap the toolhead with a finger. The "Vibration now" bar should jump.
3. Press **Stop listening**.

Then follow the first-run procedure in [testing.md](testing.md) before you
let it move the printer.

A command-line check is also available:

```bash
cd ~/klipper-belt-tuner && ~/belt-tuner-env/bin/python -m belt_tuner check --stream 3
```

It connects to Klipper, reports which accelerometer it would use, and reads
it for three seconds.

## Changing the port

Edit `[server] port` in `belt_tuner.conf` (from Mainsail's config editor),
restart the `belt-tuner` service from Mainsail's power menu, then run
`./scripts/install.sh` again so the Mainsail link follows. The KlipperScreen
panel picks the port up by itself the next time it is opened after
KlipperScreen restarts.

## Updating

Replace the folder's contents with the new version (`git pull` if it is a
clone), then:

```bash
./scripts/install.sh
```

Your settings and saved readings are kept.

Once the project lives in a repository the printer can reach, Moonraker can
do the updating for you. See `config/moonraker_update_manager.conf`.

## Uninstalling

```bash
~/klipper-belt-tuner/scripts/uninstall.sh
```

This stops and removes the service, the KlipperScreen panel link and menu
entry, the Moonraker line, the Mainsail link, and `~/belt-tuner-env`. Your
settings, saved readings and logs stay. To remove those too:

```bash
~/klipper-belt-tuner/scripts/uninstall.sh --purge
```

Then delete the folder itself if you no longer want it:

```bash
rm -rf ~/klipper-belt-tuner
```

`--dry-run` works here as well.

## Installing by hand

If you would rather not run the script, the pieces are:

1. A Python with NumPy.
2. Start the service from the project folder:
   `python -m belt_tuner serve --data-path ~/printer_data`
3. For KlipperScreen: link `klipperscreen/belt_tuner.py` into
   `~/KlipperScreen/panels/` and add the lines from
   `config/klipperscreen_menu.conf` to `KlipperScreen.conf`.
4. For Mainsail: add the entry from `config/mainsail_navi.json` to
   `~/printer_data/config/.theme/navi.json`, with your printer's address.
