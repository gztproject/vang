# SPDX-License-Identifier: GPL-3.0-or-later
"""Helpers for ``scripts/install.sh`` and ``scripts/uninstall.sh``.

Each helper makes one small, clearly marked change to a file that belongs to
another program (KlipperScreen, Moonraker, Mainsail) and has an exact
opposite, so an install can be undone without leaving traces.

Standard library only: this runs before NumPy has been installed.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from typing import Callable, List, Optional

SERVICE = "belt-tuner"
DEFAULT_PORT = 7136

BEGIN_PREFIX = "#>>> belt-tuner"
END_PREFIX = "#<<< belt-tuner"
BEGIN = (BEGIN_PREFIX + ": added by the Belt Tuner installer; its uninstaller "
         "removes this block")
END = END_PREFIX
KS_AUTOGEN = ("#~# --- Do not edit below this line. "
              "This section is auto generated --- #~#")
KS_MENU = """[menu __main more belt_tuner]
name: Belt Tuner
icon: fine-tune
panel: belt_tuner
"""
PANEL_NAME = "belt_tuner.py"
EXCLUDE_LINE = "/panels/" + PANEL_NAME

NAVI_TITLE = "Belt Tuner"
NAVI_ICON = ("M3,17V19H9V17H3M3,5V7H13V5H3M13,21V19H21V17H13V15H11V21H13"
             "M7,9V11H3V13H7V15H9V9H7M21,13V11H11V13H21"
             "M15,9H17V7H21V5H17V3H15V9Z")

UNIT = """[Unit]
Description=Vang belt tuner for Klipper (live belt readings from the accelerometer)
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={repo}
ExecStart={python} -m belt_tuner serve --data-path {printer_data}
Restart=on-failure
RestartSec=5
# Stay out of Klipper's way.
Nice=10
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
"""


class SetupError(Exception):
    pass


# ----------------------------------------------------------------------
# text edits (pure functions, covered by the tests)
# ----------------------------------------------------------------------
def _block_span(text: str):
    """Character range of our marked block, or None."""
    pos, start = 0, None
    for line in text.splitlines(keepends=True):
        if start is None and line.startswith(BEGIN_PREFIX):
            start = pos
        elif start is not None and line.startswith(END_PREFIX):
            return start, pos + len(line)
        pos += len(line)
    if start is not None:
        raise SetupError("found the start of a belt-tuner block but not its "
                         "end; fix the file by hand")
    return None


def remove_block(text: str) -> str:
    """Take our marked block out again, with the blank line that came with
    it, so that add followed by remove gives back the original text."""
    span = _block_span(text)
    if span is None:
        return text
    start, end = span
    if end >= len(text):
        # The block was appended: drop the separating blank line before it.
        head = text[:start]
        if head.endswith("\n\n"):
            head = head[:-1]
        return head
    tail = text[end:]
    if tail.startswith("\n"):
        tail = tail[1:]
    return text[:start] + tail


def add_block(text: str, body: str, before: Optional[str] = None) -> str:
    """Insert ``body`` between our markers: ahead of the line ``before`` if
    the text has one, else at the end.  An older block is replaced."""
    text = remove_block(text)
    block = "%s\n%s%s\n" % (BEGIN, body if body.endswith("\n") else body + "\n",
                            END)
    if before is not None:
        pos = 0
        for line in text.splitlines(keepends=True):
            if line.rstrip("\r\n") == before:
                return text[:pos] + block + "\n" + text[pos:]
            pos += len(line)
    if not text:
        return block
    return text + ("\n" if text.endswith("\n") else "\n\n") + block


def add_line(text: str, line: str) -> str:
    if line in text.splitlines():
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    return text + line + "\n"


def remove_line(text: str, line: str) -> str:
    return "".join(ln for ln in text.splitlines(keepends=True)
                   if ln.rstrip("\r\n") != line)


def _navi_items(text: Optional[str]) -> list:
    if text is None or not text.strip():
        return []
    try:
        items = json.loads(text)
    except ValueError as e:
        raise SetupError("navi.json is not valid JSON (%s); leaving it alone" % e)
    if not isinstance(items, list):
        raise SetupError("navi.json is not a list; leaving it alone")
    return items


def _is_ours(item) -> bool:
    return isinstance(item, dict) and item.get("title") == NAVI_TITLE


def navi_add(text: Optional[str], href: str, embed: bool = False) -> str:
    items = [i for i in _navi_items(text) if not _is_ours(i)]
    items.append({"title": NAVI_TITLE, "href": href,
                  "target": "embed" if embed else "_blank",
                  "position": 85, "icon": NAVI_ICON})
    return json.dumps(items, indent=2, ensure_ascii=False) + "\n"


def navi_remove(text: Optional[str]) -> Optional[str]:
    """Without our entry.  ``None`` means nothing is left, so the file can
    go; the unchanged text comes back if we had no entry in it."""
    items = _navi_items(text)
    kept = [i for i in items if not _is_ours(i)]
    if len(kept) == len(items):
        return text
    if not kept:
        return None
    return json.dumps(kept, indent=2, ensure_ascii=False) + "\n"


def _unit_arg(value: str) -> str:
    value = value.replace("%", "%%")
    if any(c.isspace() for c in value) or '"' in value:
        value = '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')
    return value


def render_unit(user: str, repo: str, python: str, printer_data: str) -> str:
    return UNIT.format(user=user, repo=repo.replace("%", "%%"),
                       python=_unit_arg(python),
                       printer_data=_unit_arg(printer_data))


def read_port(conf_path: str) -> int:
    parser = configparser.ConfigParser(delimiters=(":", "="),
                                       inline_comment_prefixes=("#", ";"),
                                       interpolation=None)
    try:
        parser.read(conf_path)
        return parser.getint("server", "port", fallback=DEFAULT_PORT)
    except (configparser.Error, ValueError):
        return DEFAULT_PORT


def find_ks_conf(printer_data: str, ks_dir: str, home: str) -> str:
    """The KlipperScreen.conf that KlipperScreen itself would load (same
    search order), or where to create one."""
    candidates = [os.path.join(printer_data, "config", "KlipperScreen.conf"),
                  os.path.join(home, ".config", "KlipperScreen",
                               "KlipperScreen.conf"),
                  os.path.join(ks_dir, "KlipperScreen.conf")]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


# ----------------------------------------------------------------------
# files
# ----------------------------------------------------------------------
class Files:
    """Applies the edits, or only reports them when ``dry`` is set."""

    def __init__(self, dry: bool = False, out=None):
        self.dry = dry
        self.out = out or sys.stdout
        self.changed = False

    def say(self, text: str) -> None:
        print("   " + text, file=self.out)

    def _read(self, path: str) -> Optional[str]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def _write(self, path: str, text: str) -> None:
        real = os.path.realpath(path)            # keep symlinked configs
        os.makedirs(os.path.dirname(real), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real),
                                   prefix=".belt-tuner-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            if os.path.exists(real):
                shutil.copymode(real, tmp)
            else:
                os.chmod(tmp, 0o644)
            os.replace(tmp, real)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def edit(self, path: str, fn: Callable[[Optional[str]], Optional[str]],
             done: str, create: bool = True) -> bool:
        """Run ``fn`` over the file's text.  A result of ``None`` deletes the
        file.  Returns True when something changed (or would)."""
        old = self._read(path)
        if old is None and not create:
            return False
        new = fn(old)
        if new == old:
            return False
        self.changed = True
        self.say(("would: " if self.dry else "") + done)
        if self.dry:
            return True
        if new is None:
            os.unlink(os.path.realpath(path))
        else:
            self._write(path, new)
        return True


def apply(files: Files, a) -> None:
    home = os.path.expanduser("~")
    if a.klipperscreen:
        panels = os.path.join(a.ks_dir, "panels")
        if not os.path.isdir(panels):
            files.say("KlipperScreen not found in %s: skipping its panel "
                      "(pass --klipperscreen-dir if it lives elsewhere)" % a.ks_dir)
        else:
            _link_panel(files, a.repo, a.ks_dir)
            conf = a.ks_conf or find_ks_conf(a.printer_data, a.ks_dir, home)
            files.edit(conf,
                       lambda t: add_block(t or "", KS_MENU, before=KS_AUTOGEN),
                       'KlipperScreen: "Belt Tuner" added to the More menu (%s)' % conf)
    if a.moonraker:
        asvc = os.path.join(a.printer_data, "moonraker.asvc")
        files.edit(asvc, lambda t: add_line(t, SERVICE),
                   "Moonraker: may now restart the %s service (%s)" % (SERVICE, asvc),
                   create=False)
    if a.mainsail:
        navi = os.path.join(a.printer_data, "config", ".theme", "navi.json")
        files.edit(navi, lambda t: navi_add(t, a.url, a.embed),
                   "Mainsail: sidebar entry pointing to %s (%s)" % (a.url, navi))


def _link_panel(files: Files, repo: str, ks_dir: str) -> None:
    src = os.path.join(repo, "klipperscreen", PANEL_NAME)
    dst = os.path.join(ks_dir, "panels", PANEL_NAME)
    if os.path.islink(dst):
        if os.path.realpath(dst) == os.path.realpath(src):
            pass
        else:
            files.changed = True
            files.say(("would: " if files.dry else "")
                      + "KlipperScreen: panel link updated (%s)" % dst)
            if not files.dry:
                os.unlink(dst)
                os.symlink(src, dst)
    elif os.path.exists(dst):
        raise SetupError("%s exists and was not made by this installer; "
                         "move it away first" % dst)
    else:
        files.changed = True
        files.say(("would: " if files.dry else "")
                  + "KlipperScreen: panel linked (%s)" % dst)
        if not files.dry:
            os.symlink(src, dst)
    # Keeps Moonraker's update manager from calling KlipperScreen "dirty".
    exclude = os.path.join(ks_dir, ".git", "info", "exclude")
    if os.path.isdir(os.path.join(ks_dir, ".git", "info")):
        files.edit(exclude, lambda t: add_line(t or "", EXCLUDE_LINE),
                   "KlipperScreen: panel hidden from its git status (%s)" % exclude)


def revert(files: Files, a) -> None:
    home = os.path.expanduser("~")
    dst = os.path.join(a.ks_dir, "panels", PANEL_NAME)
    if os.path.islink(dst):
        files.changed = True
        files.say(("would: " if files.dry else "")
                  + "KlipperScreen: panel link removed (%s)" % dst)
        if not files.dry:
            os.unlink(dst)
    exclude = os.path.join(a.ks_dir, ".git", "info", "exclude")
    files.edit(exclude, lambda t: remove_line(t, EXCLUDE_LINE),
               "KlipperScreen: git exclude entry removed", create=False)
    seen = set()
    for conf in filter(None, [a.ks_conf,
                              find_ks_conf(a.printer_data, a.ks_dir, home),
                              os.path.join(a.printer_data, "config",
                                           "KlipperScreen.conf")]):
        if conf in seen:
            continue
        seen.add(conf)
        files.edit(conf, remove_block,
                   "KlipperScreen: menu entry removed (%s)" % conf, create=False)
    asvc = os.path.join(a.printer_data, "moonraker.asvc")
    files.edit(asvc, lambda t: remove_line(t, SERVICE),
               "Moonraker: %s removed from moonraker.asvc" % SERVICE, create=False)
    navi = os.path.join(a.printer_data, "config", ".theme", "navi.json")
    if files.edit(navi, navi_remove, "Mainsail: sidebar entry removed",
                  create=False) and not files.dry:
        theme = os.path.dirname(navi)
        if not os.path.exists(navi) and not os.listdir(theme):
            os.rmdir(theme)


# ----------------------------------------------------------------------
# small probes
# ----------------------------------------------------------------------
def printing(moonraker: str, timeout: float = 2.0) -> Optional[bool]:
    """True/False if Moonraker says a print is (not) running; None if it
    could not be asked."""
    url = moonraker.rstrip("/") + "/printer/objects/query?print_stats"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        state = data["result"]["status"]["print_stats"]["state"]
    except Exception:
        return None
    return state in ("printing", "paused")


def wait_for_service(port: int, timeout: float) -> Optional[dict]:
    deadline = time.monotonic() + timeout
    url = "http://127.0.0.1:%d/api/state" % port
    while True:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.5)


# ----------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="belt_tuner.setup_helpers")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("unit", help="print the systemd unit")
    for name in ("user", "repo", "python", "printer-data"):
        p.add_argument("--" + name, required=True)

    p = sub.add_parser("port", help="print the configured port")
    p.add_argument("--printer-data", required=True)

    for name in ("apply", "revert"):
        p = sub.add_parser(name)
        p.add_argument("--printer-data", required=True)
        p.add_argument("--ks-dir", required=True)
        p.add_argument("--ks-conf", default="")
        p.add_argument("--repo", required=True)
        p.add_argument("--url", default="")
        p.add_argument("--embed", action="store_true")
        p.add_argument("--no-klipperscreen", dest="klipperscreen",
                       action="store_false")
        p.add_argument("--no-mainsail", dest="mainsail", action="store_false")
        p.add_argument("--no-moonraker", dest="moonraker", action="store_false")
        p.add_argument("--dry-run", action="store_true")

    p = sub.add_parser("printing", help="exit 0 if a print is running")
    p.add_argument("--moonraker", default="http://127.0.0.1:7125")

    p = sub.add_parser("wait", help="wait for the service to answer")
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--timeout", type=float, default=20.0)

    a = ap.parse_args(argv)
    try:
        if a.command == "unit":
            sys.stdout.write(render_unit(a.user, a.repo, a.python, a.printer_data))
        elif a.command == "port":
            print(read_port(os.path.join(a.printer_data, "config",
                                         "belt_tuner.conf")))
        elif a.command in ("apply", "revert"):
            files = Files(dry=a.dry_run)
            (apply if a.command == "apply" else revert)(files, a)
            if not files.changed:
                files.say("nothing to change")
        elif a.command == "printing":
            return 0 if printing(a.moonraker) else 1
        elif a.command == "wait":
            state = wait_for_service(a.port, a.timeout)
            if state is None:
                return 1
            print(state.get("version", "?"))
    except SetupError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
