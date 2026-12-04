"""Tests for manifest.json, hacs.json, translations, and brand assets."""

from __future__ import annotations

import json
import struct
import unittest

try:
    from tests.common import REPO_ROOT
except ModuleNotFoundError:
    from common import REPO_ROOT


class TestIntegrationMetadata(unittest.TestCase):
    """Tests for manifest.json, hacs.json, and translation consistency."""

    def test_manifest_and_hacs_metadata(self) -> None:
        comp_dir = REPO_ROOT / "custom_components" / "greenely_energy"
        manifest = json.loads((comp_dir / "manifest.json").read_text(encoding="utf-8"))
        keys = list(manifest.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))
        self.assertEqual(manifest["domain"], "greenely_energy")
        self.assertEqual(manifest["name"], "Greenely Energy")
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")
        self.assertNotIn("translations", manifest)
        self.assertFalse((comp_dir / "strings.json").exists())

        hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], "Greenely Energy")
        self.assertNotIn("render_readme", hacs)
        self.assertIn("homeassistant", hacs)

    def test_translations_parity_and_entity_keys(self) -> None:
        trans_dir = REPO_ROOT / "custom_components" / "greenely_energy" / "translations"
        en = json.loads((trans_dir / "en.json").read_text(encoding="utf-8"))
        sv = json.loads((trans_dir / "sv.json").read_text(encoding="utf-8"))

        def key_tree(obj: object) -> object:
            if isinstance(obj, dict):
                return {k: key_tree(v) for k, v in sorted(obj.items())}
            return None

        self.assertEqual(key_tree(en), key_tree(sv))
        for section, steps in (
            ("config", ("user", "facility", "reauth_confirm")),
            ("options", ("init",)),
        ):
            for step_id in steps:
                step = en[section]["step"][step_id]
                self.assertIn("data_description", step)
                self.assertEqual(
                    set(step["data_description"].keys()),
                    set(step["data"].keys()),
                )
                for desc in step["data_description"].values():
                    self.assertIsInstance(desc, str)
                    self.assertTrue(desc.strip())
        self.assertIn("price_level", en["entity"]["sensor"])
        self.assertEqual(
            set(en["entity"]["sensor"]["price_level"]["state"].keys()),
            {"very_cheap", "cheap", "normal", "expensive", "very_expensive"},
        )
        self.assertIn("prices", en["entity"]["sensor"])
        self.assertIn("yesterday_usage", en["entity"]["sensor"])

    def test_brand_assets_exist_with_expected_dimensions(self) -> None:
        brand_dir = REPO_ROOT / "custom_components" / "greenely_energy" / "brand"

        def read_png_size(filename: str) -> tuple[int, int]:
            raw = (brand_dir / filename).read_bytes()
            self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
            return struct.unpack(">II", raw[16:24])

        for filename, expected_size in (
            ("icon.png", 256),
            ("icon@2x.png", 512),
            ("dark_icon.png", 256),
            ("dark_icon@2x.png", 512),
        ):
            self.assertEqual(read_png_size(filename), (expected_size, expected_size))

        for base_name, hidpi_name in (
            ("logo.png", "logo@2x.png"),
            ("dark_logo.png", "dark_logo@2x.png"),
        ):
            w1, h1 = read_png_size(base_name)
            w2, h2 = read_png_size(hidpi_name)
            self.assertGreater(w1, h1)
            self.assertGreaterEqual(h1, 128)
            self.assertLessEqual(h1, 256)
            self.assertEqual((w2, h2), (w1 * 2, h1 * 2))


if __name__ == "__main__":
    unittest.main()
