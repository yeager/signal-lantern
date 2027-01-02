import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/sync-translations.py"
HEADER = 'msgid ""\nmsgstr ""\n"Project-Id-Version: x\\n"\n"Content-Type: text/plain; charset=UTF-8\\n"\n"Language: sv\\n"\n\n'


def catalog(**messages):
    return HEADER + "\n".join(f'msgid "{key}"\nmsgstr "{value}"\n' for key, value in messages.items())


@unittest.skipUnless(shutil.which("msgmerge"), "needs gettext")
class SyncTests(unittest.TestCase):
    def test_finished_translations_survive(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / "in", Path(folder) / "po"
            source.mkdir()
            target.mkdir()
            incoming = catalog(Disk="Hårddisk", Memory="", Old="Gammal") + '\n#, fuzzy\nmsgid "Network"\nmsgstr "Fel"\n'
            (source / "sv.po").write_text(incoming, encoding="utf-8")
            (target / "sv.po").write_text(catalog(Memory="Minne", Disk="Disk", Network="Nätverk"), encoding="utf-8")
            command = [sys.executable, SCRIPT, "--source-dir", source, "--target-dir", target, "--min-completion", "20"]
            subprocess.run(command, check=True, capture_output=True)
            result = (target / "sv.po").read_text(encoding="utf-8")
            self.assertIn('msgstr "Hårddisk"', result)
            self.assertIn('msgstr "Minne"', result)
            self.assertIn('msgstr "Nätverk"', result)
            self.assertNotIn('"Fel"', result)
            self.assertNotIn('\nmsgid "Old"', result)
            output = subprocess.run(command, check=True, capture_output=True, text=True).stdout
            self.assertIn("unchanged", output)


if __name__ == "__main__":
    unittest.main()
