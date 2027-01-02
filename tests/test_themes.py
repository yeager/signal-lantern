import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from signallantern import themes


class ThemeTests(unittest.TestCase):
    def test_builtin_themes_are_readable(self):
        for theme in themes.BUILTIN:
            with self.subTest(theme=theme.name):
                self.assertGreaterEqual(themes.contrast(theme.foreground, theme.background), 7)
                self.assertGreaterEqual(themes.contrast(theme.dim, theme.background), 4.5)
                self.assertGreaterEqual(themes.contrast(theme.foreground, theme.selected), 4.5)
        self.assertFalse(themes.BUILTIN[1].dark)

    def test_btop_formats(self):
        theme = themes.parse_btop(
            'theme[main_bg]="#00"\ntheme[main_fg]="200 200 200"\ntheme[cpu_start]="#ff0000"\ntheme[cpu_mid]=""\n'
            'theme[cpu_end]="#0000ff"\ntheme[selected_bg]="#ffffff"\n# theme[title]="#123456"\n', "X")
        self.assertEqual((theme.background, theme.foreground), ("#000000", "#c8c8c8"))
        self.assertEqual(theme.load, ("#ff0000", "#800080", "#0000ff"))
        self.assertGreaterEqual(themes.contrast(theme.foreground, theme.selected), 4.5)
        self.assertEqual(theme.cpu_title, themes.BUILTIN[0].cpu_title)
        self.assertIsNone(themes.parse_btop("nothing here", "X"))

    def test_files_are_found_and_a_missing_theme_falls_back(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"XDG_CONFIG_HOME": folder}):
            target = Path(folder) / "btop/themes"
            target.mkdir(parents=True)
            (target / "my_theme.theme").write_text('theme[main_bg]="#101010"\n')
            self.assertEqual(themes.select("My Theme (btop)").background, "#101010")
            self.assertEqual(themes.select("gone").name, "Lantern")


if __name__ == "__main__":
    unittest.main()
