"""Run the Hygiene entry point against isolated UTF-8 catalogs."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "locale_check.py"
KEY = "setting.rt_local_shadows.about"
EN = {"messages": {KEY: "Medium and above", "ask": "Apply settings?"}}


def check(files):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "locales"
        folder.mkdir()
        for tag, data in files.items():
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            (folder / f"{tag}.json").write_bytes(data)
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(SCRIPT)], cwd=tmp,
            capture_output=True, encoding="utf-8",
        )


class LocaleTests(unittest.TestCase):
    def assert_rejected(self, data, reason, tag="de"):
        result = check({"en": EN, tag: data})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"::error file=locales/{tag}.json::", result.stdout)
        self.assertIn(reason, result.stdout)

    def test_valid_catalogs(self):
        result = check({
            "en": EN,
            "es": {"messages": {"ask": "¿Aplicar cambios?"}},
            "fr": {"name": "Français", "messages": {"ask": "Appliquer ?"}},
            "ru": {"messages": {KEY: "Чёрный, Тёмный, Рёбра"}},
            "zh-TW": {"messages": {"ask": "套用設定？"}},
            "de": {"messages": {KEY: "Höher – https://example.org/help?lang=de"}},
        })
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cyrillic_pairs_are_not_mojibake(self):
        for text in ("Гёте", "Вё", "Ещё о Гёте"):
            with self.subTest(text=text):
                result = check({"en": EN, "ru": {"messages": {KEY: text}}})
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_lossy_shadow_translations(self):
        for tag, text in {
            "ru": "??????? ? ???? ???? ??????? ???? (#2806); ??????????? ???????? ??? ???????? ?? ?????????.",
            "zh-CN": "????????????#2806?????????????",
            "zh-TW": "????????????#2806?????????????",
        }.items():
            with self.subTest(tag=tag):
                self.assert_rejected({"messages": {KEY: text}}, KEY, tag)

    def test_question_marks(self):
        for tag, key, text in [
            ("en", KEY, "The driver?s memory"), ("de", "ask", "Zur?cksetzen?"),
            ("de", "ask", "Anwenden??"), ("pt", KEY, "op??es"),
            ("it", KEY, "Qualit?"), ("de", KEY, "?ber das Menü"),
        ]:
            with self.subTest(text=text):
                self.assert_rejected({"messages": {key: text}}, key, tag)

    def test_mojibake_in_mixed_text(self):
        for codec, text in [
            ("latin1", "café"), ("cp1252", "it’s"), ("cp1251", "Привет"),
            ("cp1251", "café"),
            ("cp1252", "中文"), ("cp1251", "中文"),
        ]:
            with self.subTest(codec=codec, text=text):
                bad = text.encode("utf-8").decode(codec)
                self.assert_rejected({"messages": {KEY: "正常 " + bad}}, "mojibake")

    def test_keys_and_metadata(self):
        for field, value in [("name", "Fran?ais"), ("tag", "??"), ("aliases", ["fr", "\ufffd"])]:
            with self.subTest(field=field):
                self.assert_rejected({**EN, field: value}, field)
        self.assert_rejected({"messages": {"bad\ufffd": "Valid"}}, "U+FFFD")
        self.assert_rejected({"messages": {KEY: "\u0085text"}}, "C1")
        self.assert_rejected({"messages": {KEY: "bad\ufffd"}}, "U+FFFD")

    def test_duplicate_keys(self):
        for raw in [b'{"messages":{"a":"x"},"messages":{"b":"y"}}',
                    b'{"messages":{"a":"first","a":"last"}}']:
            with self.subTest(raw=raw):
                self.assert_rejected(raw, "Duplicate key")

    def test_bad_catalogs(self):
        for data in [None, {}, {"messages": None}, {"messages": {}}, {**EN, "aliases": [None]},
                     b"{", b'{"messages":{"a":"\xff"}}', b'{"messages":{"a":"\\ud800"}}']:
            with self.subTest(data=data):
                self.assert_rejected(data, "Invalid")
        for value in [None, "", "  ", 42, False]:
            with self.subTest(value=value):
                self.assert_rejected({"messages": {KEY: value}}, KEY)

    def test_missing_english(self):
        for files in [{}, {"de": EN}]:
            with self.subTest(files=files):
                result = check(files)
                self.assertEqual(result.returncode, 1)
                self.assertIn("en.json", result.stdout)

    def test_errors_stay_on_one_line_per_file(self):
        result = check({"en": None, "de": {"messages": {"bad\n%0A": ""}}})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stdout.splitlines()), 2)
        self.assertIn("de.json", result.stdout)
        self.assertIn("en.json", result.stdout)
        self.assertNotIn("%0A", result.stdout)


if __name__ == "__main__":
    unittest.main()
