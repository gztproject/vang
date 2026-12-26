# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the installer's helpers.  They work on temporary folders made
to look like a printer's home directory; nothing real is touched."""
import filecmp
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

from belt_tuner import setup_helpers as sh  # noqa: E402

KS_CONF = """[main]
job_complete_timeout: 30

[preheat PLA]
bed = 60

%s
#~#
#~# [main]
#~# theme = material-darker
#~#
""" % sh.KS_AUTOGEN


class Blocks(unittest.TestCase):
    def test_goes_above_the_auto_generated_part(self):
        out = sh.add_block(KS_CONF, sh.KS_MENU, before=sh.KS_AUTOGEN)
        self.assertLess(out.index("[menu __main more belt_tuner]"),
                        out.index(sh.KS_AUTOGEN))
        self.assertIn("panel: belt_tuner", out)

    def test_round_trips_exactly(self):
        for original in (KS_CONF, "", "[main]\n", "[main]", "[main]\n\n\n",
                         "a\r\nb\r\n"):
            for before in (sh.KS_AUTOGEN, None):
                added = sh.add_block(original, sh.KS_MENU, before=before)
                back = sh.remove_block(added)
                expect = original if original.endswith("\n") or not original \
                    else original + "\n"
                self.assertEqual(back, expect, repr(original))

    def test_adding_twice_is_the_same_as_once(self):
        once = sh.add_block(KS_CONF, sh.KS_MENU, before=sh.KS_AUTOGEN)
        twice = sh.add_block(once, sh.KS_MENU, before=sh.KS_AUTOGEN)
        self.assertEqual(once, twice)
        self.assertEqual(twice.count(sh.BEGIN_PREFIX), 1)

    def test_an_older_block_is_replaced(self):
        old = sh.add_block(KS_CONF, "[menu __main old]\nname: Old\n",
                           before=sh.KS_AUTOGEN)
        new = sh.add_block(old, sh.KS_MENU, before=sh.KS_AUTOGEN)
        self.assertNotIn("name: Old", new)
        self.assertEqual(sh.remove_block(new), KS_CONF)

    def test_user_text_is_never_dropped(self):
        added = sh.add_block(KS_CONF, sh.KS_MENU, before=sh.KS_AUTOGEN)
        for line in KS_CONF.splitlines():
            self.assertIn(line, added)

    def test_a_damaged_block_is_refused(self):
        broken = "[main]\n%s\n[menu x]\nname: y\n" % sh.BEGIN
        with self.assertRaises(sh.SetupError):
            sh.remove_block(broken)
        with self.assertRaises(sh.SetupError):
            sh.add_block(broken, sh.KS_MENU)

    def test_result_is_valid_klipperscreen_config(self):
        import configparser
        out = sh.add_block(KS_CONF, sh.KS_MENU, before=sh.KS_AUTOGEN)
        cp = configparser.ConfigParser()
        cp.read_string(out)
        self.assertEqual(cp["menu __main more belt_tuner"]["panel"], "belt_tuner")
        # Only options KlipperScreen accepts in a menu section.
        self.assertLessEqual(set(cp["menu __main more belt_tuner"]),
                             {"name", "icon", "panel", "method", "params",
                              "enable", "confirm", "style"})


class Lines(unittest.TestCase):
    def test_add_and_remove(self):
        text = "klipper_mcu\nKlipperScreen\n"
        added = sh.add_line(text, "belt-tuner")
        self.assertEqual(added, text + "belt-tuner\n")
        self.assertEqual(sh.add_line(added, "belt-tuner"), added)
        self.assertEqual(sh.remove_line(added, "belt-tuner"), text)

    def test_missing_final_newline(self):
        self.assertEqual(sh.add_line("a", "b"), "a\nb\n")

    def test_only_whole_lines_match(self):
        text = "belt-tuner-extra\nx belt-tuner\n"
        self.assertEqual(sh.remove_line(text, "belt-tuner"), text)
        self.assertIn("\nbelt-tuner\n", sh.add_line(text, "belt-tuner"))


class Navi(unittest.TestCase):
    URL = "http://printer.local:7136/"

    def test_new_file(self):
        items = json.loads(sh.navi_add(None, self.URL))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Belt Tuner")
        self.assertEqual(items[0]["href"], self.URL)
        self.assertEqual(items[0]["target"], "_blank")
        self.assertTrue(items[0]["icon"].startswith("M"))

    def test_existing_entries_are_kept(self):
        mine = [{"title": "Spoolman", "href": "http://x:7912", "position": 55},
                {"title": "Ž", "href": "/y"}]
        text = json.dumps(mine)
        added = sh.navi_add(text, self.URL, embed=True)
        items = json.loads(added)
        self.assertEqual(items[:2], mine)
        self.assertEqual(items[2]["target"], "embed")
        self.assertIn("Ž", added)
        self.assertEqual(json.loads(sh.navi_remove(added)), mine)

    def test_adding_again_updates_instead_of_duplicating(self):
        once = sh.navi_add(None, self.URL)
        twice = sh.navi_add(once, "http://10.0.0.5:7200/")
        items = json.loads(twice)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["href"], "http://10.0.0.5:7200/")

    def test_removing_the_last_entry_removes_the_file(self):
        self.assertIsNone(sh.navi_remove(sh.navi_add(None, self.URL)))

    def test_untouched_when_we_are_not_in_it(self):
        text = '[{"title": "Other", "href": "/"}]'
        self.assertIs(sh.navi_remove(text), text)

    def test_bad_files_are_left_alone(self):
        for bad in ("{not json", '{"title": "x"}'):
            with self.assertRaises(sh.SetupError):
                sh.navi_add(bad, self.URL)


class Unit(unittest.TestCase):
    def test_contents(self):
        unit = sh.render_unit("pi", "/home/pi/vang",
                              "/home/pi/belt-tuner-env/bin/python",
                              "/home/pi/printer_data")
        self.assertIn("User=pi\n", unit)
        self.assertIn("WorkingDirectory=/home/pi/vang\n", unit)
        self.assertIn("ExecStart=/home/pi/belt-tuner-env/bin/python -m belt_tuner "
                      "serve --data-path /home/pi/printer_data\n", unit)
        self.assertNotIn("root", unit)

    def test_awkward_paths_are_quoted(self):
        unit = sh.render_unit("pi", "/r", "/opt/my env/python", "/data/50%")
        self.assertIn('ExecStart="/opt/my env/python" -m', unit)
        self.assertIn("--data-path /data/50%%\n", unit)


class Tree(unittest.TestCase):
    """apply() and revert() on a fake home folder."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.data = os.path.join(self.home, "printer_data")
        self.ks = os.path.join(self.home, "KlipperScreen")
        os.makedirs(os.path.join(self.data, "config"))
        os.makedirs(os.path.join(self.ks, "panels"))
        os.makedirs(os.path.join(self.ks, ".git", "info"))
        self.write(os.path.join(self.ks, ".git", "info", "exclude"), "# x\n")
        self.write(os.path.join(self.data, "moonraker.asvc"),
                   "klipper_mcu\nKlipperScreen\n")
        self.conf = os.path.join(self.data, "config", "KlipperScreen.conf")
        self.write(self.conf, KS_CONF)
        self._home = os.environ.get("HOME")
        os.environ["HOME"] = self.home
        self.before = os.path.join(self.tmp.name, "before")
        shutil.copytree(self.home, self.before, symlinks=True)

    def tearDown(self):
        if self._home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._home
        self.tmp.cleanup()

    @staticmethod
    def write(path, text):
        with open(path, "w") as f:
            f.write(text)

    @staticmethod
    def read(path):
        with open(path) as f:
            return f.read()

    def args(self, **kw):
        base = dict(printer_data=self.data, ks_dir=self.ks, ks_conf="",
                    repo=os.path.abspath(ROOT), url="http://p.local:7136/",
                    embed=False, klipperscreen=True, mainsail=True,
                    moonraker=True)
        base.update(kw)
        return types.SimpleNamespace(**base)

    def files(self, dry=False):
        return sh.Files(dry=dry, out=open(os.devnull, "w"))

    def same_as_before(self):
        cmp = filecmp.dircmp(self.before, self.home)
        stack, clean = [cmp], True
        while stack:
            c = stack.pop()
            if c.left_only or c.right_only or c.diff_files or c.funny_files:
                clean = False
            stack.extend(c.subdirs.values())
        return clean

    def test_install_then_uninstall_leaves_no_trace(self):
        files = self.files()
        sh.apply(files, self.args())
        self.assertTrue(files.changed)
        panel = os.path.join(self.ks, "panels", "belt_tuner.py")
        self.assertTrue(os.path.islink(panel))
        self.assertTrue(os.path.samefile(
            panel, os.path.join(ROOT, "klipperscreen", "belt_tuner.py")))
        self.assertIn("/panels/belt_tuner.py\n",
                      self.read(os.path.join(self.ks, ".git", "info", "exclude")))
        self.assertIn("[menu __main more belt_tuner]", self.read(self.conf))
        self.assertIn("belt-tuner\n",
                      self.read(os.path.join(self.data, "moonraker.asvc")))
        navi = os.path.join(self.data, "config", ".theme", "navi.json")
        self.assertEqual(json.loads(self.read(navi))[0]["href"],
                         "http://p.local:7136/")
        self.assertFalse(self.same_as_before())

        again = self.files()
        sh.apply(again, self.args())
        self.assertFalse(again.changed)

        sh.revert(self.files(), self.args())
        self.assertTrue(self.same_as_before())
        self.assertEqual(self.read(self.conf), KS_CONF)

    def test_dry_run_changes_nothing(self):
        files = self.files(dry=True)
        sh.apply(files, self.args())
        self.assertTrue(files.changed)
        self.assertTrue(self.same_as_before())

    def test_parts_can_be_left_out(self):
        sh.apply(self.files(), self.args(klipperscreen=False, mainsail=False,
                                         moonraker=False))
        self.assertTrue(self.same_as_before())

    def test_a_foreign_panel_file_is_not_overwritten(self):
        panel = os.path.join(self.ks, "panels", "belt_tuner.py")
        self.write(panel, "# someone else's\n")
        with self.assertRaises(sh.SetupError):
            sh.apply(self.files(), self.args())
        self.assertEqual(self.read(panel), "# someone else's\n")
        sh.revert(self.files(), self.args())
        self.assertEqual(self.read(panel), "# someone else's\n")

    def test_uses_the_config_klipperscreen_would_load(self):
        os.remove(self.conf)
        xdg = os.path.join(self.home, ".config", "KlipperScreen")
        os.makedirs(xdg)
        xdg_conf = os.path.join(xdg, "KlipperScreen.conf")
        self.write(xdg_conf, "[main]\n")
        sh.apply(self.files(), self.args())
        self.assertFalse(os.path.exists(self.conf))
        self.assertIn("panel: belt_tuner", self.read(xdg_conf))
        sh.revert(self.files(), self.args())
        self.assertEqual(self.read(xdg_conf), "[main]\n")

    def test_creates_the_config_when_there_is_none(self):
        os.remove(self.conf)
        sh.apply(self.files(), self.args())
        self.assertIn("panel: belt_tuner", self.read(self.conf))

    def test_symlinked_config_stays_a_symlink(self):
        real = os.path.join(self.tmp.name, "elsewhere.conf")
        os.replace(self.conf, real)
        os.symlink(real, self.conf)
        sh.apply(self.files(), self.args())
        self.assertTrue(os.path.islink(self.conf))
        self.assertIn("panel: belt_tuner", self.read(real))

    def test_missing_klipperscreen_is_skipped(self):
        shutil.rmtree(self.ks)
        sh.apply(self.files(), self.args())
        self.assertNotIn("belt_tuner", self.read(self.conf))

    def test_existing_mainsail_links_survive(self):
        theme = os.path.join(self.data, "config", ".theme")
        os.makedirs(theme)
        navi = os.path.join(theme, "navi.json")
        self.write(navi, '[{"title": "Mine", "href": "/x"}]')
        sh.apply(self.files(), self.args())
        self.assertEqual(len(json.loads(self.read(navi))), 2)
        sh.revert(self.files(), self.args())
        self.assertEqual(json.loads(self.read(navi)),
                         [{"title": "Mine", "href": "/x"}])

    def test_port_comes_from_the_config(self):
        conf = os.path.join(self.data, "config", "belt_tuner.conf")
        self.assertEqual(sh.read_port(conf), 7136)
        self.write(conf, "[server]\nport: 7200   # mine\n")
        self.assertEqual(sh.read_port(conf), 7200)


class Scripts(unittest.TestCase):
    """The shell scripts themselves, without the parts that need sudo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(os.path.join(self.home, "printer_data", "config"))
        os.makedirs(os.path.join(self.home, "KlipperScreen", "panels"))
        self.before = os.path.join(self.tmp.name, "before")
        shutil.copytree(self.home, self.before)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, name, *args, path_first=None):
        env = dict(os.environ, HOME=self.home)
        if path_first:
            env["PATH"] = path_first + os.pathsep + env["PATH"]
        return subprocess.run(
            ["bash", os.path.join(ROOT, "scripts", name), *args], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=120)

    def identical(self):
        c = filecmp.dircmp(self.before, self.home)
        return not (c.left_only or c.right_only or c.diff_files)

    def test_install_and_uninstall(self):
        common = ["--no-service", "--python", sys.executable,
                  "--host", "printer.local"]
        r = self.run_script("install.sh", *common, "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(self.identical(), r.stdout)

        r = self.run_script("install.sh", *common)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("http://printer.local:7136/", r.stdout)
        conf = os.path.join(self.home, "printer_data", "config")
        self.assertTrue(os.path.exists(os.path.join(conf, "belt_tuner.conf")))
        self.assertTrue(os.path.islink(os.path.join(
            self.home, "KlipperScreen", "panels", "belt_tuner.py")))

        # The user's settings survive a second install and a plain uninstall.
        with open(os.path.join(conf, "belt_tuner.conf"), "a") as f:
            f.write("\n# my note\n")
        r = self.run_script("install.sh", *common)
        self.assertEqual(r.returncode, 0, r.stdout)
        r = self.run_script("uninstall.sh")
        self.assertEqual(r.returncode, 0, r.stdout)
        with open(os.path.join(conf, "belt_tuner.conf")) as f:
            self.assertIn("# my note", f.read())

        r = self.run_script("uninstall.sh", "--purge")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(self.identical(), r.stdout)

    def test_dry_run_says_which_python_a_real_run_would_use(self):
        # A printer as found: Klipper's environment has NumPy, ours is absent.
        os.makedirs(os.path.join(self.home, "klippy-env", "bin"))
        klippy = os.path.join(self.home, "klippy-env", "bin", "python")
        os.symlink(sys.executable, klippy)
        shutil.rmtree(self.before)
        shutil.copytree(self.home, self.before, symlinks=True)
        own = os.path.join(self.home, "belt-tuner-env")

        # Default: a real run would first build its own environment.
        r = self.run_script("install.sh", "--no-service", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("would create %s" % own, r.stdout)
        self.assertIn("would use %s instead" % klippy, r.stdout)
        self.assertIn("Would run the service with %s/bin/python" % own, r.stdout)
        self.assertFalse(os.path.exists(own))

        # Asked to use Klipper's: nothing would be created.
        r = self.run_script("install.sh", "--no-service", "--dry-run",
                            "--use-klippy-env")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("would create", r.stdout)
        self.assertIn("Would run the service with %s" % klippy, r.stdout)

        # ... and the real run then does exactly that.
        r = self.run_script("install.sh", "--no-service", "--use-klippy-env",
                            "--host", "printer.local")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Using %s" % klippy, r.stdout)
        self.assertFalse(os.path.exists(own))
        r = self.run_script("uninstall.sh", "--purge")
        self.assertEqual(r.returncode, 0, r.stdout)
        c = filecmp.dircmp(self.before, self.home)
        self.assertFalse(c.left_only or c.right_only or c.diff_files, r.stdout)

    def test_dry_run_lists_the_klipperscreen_restart(self):
        # Stand-ins: KlipperScreen "is active", and sudo must never be reached.
        fake = os.path.join(self.tmp.name, "bin")
        os.makedirs(fake)
        log = os.path.join(self.tmp.name, "calls.log")
        for name, body in (
                ("systemctl", 'echo "systemctl $*" >> "%s"\n'
                              '[ "$1" = is-active ] && exit 0\nexit 1\n' % log),
                ("sudo", 'echo "sudo $*" >> "%s"\nexit 1\n' % log)):
            with open(os.path.join(fake, name), "w") as f:
                f.write("#!/bin/sh\n" + body)
            os.chmod(os.path.join(fake, name), 0o755)
        common = ["--no-service", "--python", sys.executable, "--dry-run"]
        r = self.run_script("install.sh", *common, path_first=fake)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("would run: sudo systemctl restart KlipperScreen", r.stdout)
        r = self.run_script("install.sh", *common, "--no-restart", path_first=fake)
        self.assertNotIn("restart KlipperScreen", r.stdout)
        r = self.run_script("install.sh", *common, "--no-klipperscreen",
                            path_first=fake)
        self.assertNotIn("restart KlipperScreen", r.stdout)
        with open(log) as f:
            calls = f.read()
        self.assertNotIn("sudo", calls)               # a dry run runs nothing
        self.assertNotIn("restart", calls)
        self.assertTrue(self.identical(), r.stdout)

    def test_refuses_unknown_options_and_missing_folders(self):
        r = self.run_script("install.sh", "--bogus")
        self.assertNotEqual(r.returncode, 0)
        r = self.run_script("install.sh", "--no-service", "--printer-data",
                            os.path.join(self.home, "nope"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not found", r.stdout)
        self.assertTrue(self.identical())


if __name__ == "__main__":
    unittest.main()
