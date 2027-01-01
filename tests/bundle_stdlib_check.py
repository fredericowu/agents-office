"""The plugin's bundled copy on a bare Python: ``python tests/bundle_stdlib_check.py``. Standard library only (unittest), Python 3.9 or newer.

CI runs it on Python 3.9 with nothing installed with pip (the ``no-pip-packages`` leg). It is not collected by pytest (the name has no
``test_`` prefix); tests/test_plugin_launcher.py holds the pytest side. Imports the copy under plugins/agents-office/lib only, never the
package, and blocks the optional libraries so a passing run proves the copy needs none of them."""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parent.parent / "plugins" / "agents-office" / "lib"
for blocked in ("cryptography", "fastapi", "uvicorn", "starlette", "keyring", "httpx"):
    sys.modules[blocked] = None
sys.path.insert(0, str(LIB))
emitter = importlib.import_module("agents_office.emitter")
plugin = importlib.import_module("agents_office.plugin")
login = importlib.import_module("agents_office.login")
transcript = importlib.import_module("agents_office.transcript")
tower = importlib.import_module("agents_office.tower")
events = importlib.import_module("agents_office.events")
adapters = importlib.import_module("agents_office.adapters")
registered = adapters.each()   # every registered CLI adapter imports on a bare Python


class BundledCopy(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="bundle-check-"))

    def test_it_is_the_bundle_and_runs_unsealed(self):
        self.assertTrue(emitter.bundled())
        self.assertFalse(emitter.sealing_available())

    def test_every_module_came_from_the_copy(self):
        for mod in (emitter, plugin, login, transcript, tower, events, adapters,
                    *(sys.modules[type(a).__module__] for a in registered)):
            self.assertTrue(str(Path(mod.__file__).resolve()).startswith(str(LIB.resolve())), mod.__file__)

    def test_status_before_setup_and_doctor_name_what_is_missing(self):
        lines = []
        env = {"AGENTS_OFFICE_HOME": str(self.home)}
        self.assertEqual(plugin.main(["status"], out=lines.append, env=env), 1)
        self.assertIn("not set up yet", lines[0])
        old = os.environ.get("AGENTS_OFFICE_HOME")
        os.environ["AGENTS_OFFICE_HOME"] = str(self.home)
        try:
            checks = {name: (ok, detail) for name, ok, detail in plugin.doctor(self.home)}
        finally:
            os.environ.pop("AGENTS_OFFICE_HOME") if old is None else os.environ.update(AGENTS_OFFICE_HOME=old)
        self.assertTrue(checks["python"][0])
        self.assertIn("sealing is off", checks["crypto"][1])
        self.assertIn("cryptography>=47,<49", checks["crypto"][1])
        self.assertNotIn("—", checks["crypto"][1])

    def test_a_hook_with_no_config_sends_nothing_and_prints_nothing(self):
        import io
        os.environ["AGENTS_OFFICE_HOME"] = str(self.home)
        sys.stdin = io.StringIO("{}")
        self.assertEqual(emitter.main(["Stop"]), 0)
        self.assertFalse((self.home / "spool").exists())

    def test_small_helpers(self):
        self.assertEqual(tower.clean_tower_name("AW's Office"), "AW's Office")
        self.assertEqual(login.install_label("my host"), "my host")
        self.assertEqual(len(plugin.sealing_commands(self.home, windows=False)), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
