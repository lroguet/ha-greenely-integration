"""Tests for manifest.json, hacs.json, translations, and brand assets."""

from __future__ import annotations

import ast
import importlib
import json
import re
import struct
import unittest

import yaml

try:
    from tests.common import REPO_ROOT, install_ha_stubs
except ModuleNotFoundError:
    from common import REPO_ROOT, install_ha_stubs

install_ha_stubs()

const_mod = importlib.import_module("custom_components.greenely_energy.const")
services_mod = importlib.import_module("custom_components.greenely_energy.services")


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
        self.assertEqual(manifest["connectivity"], ["cloud"])
        self.assertRegex(
            manifest["version"], r"^\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$"
        )
        self.assertNotIn("translations", manifest)
        self.assertFalse((comp_dir / "strings.json").exists())
        self.assertTrue((comp_dir / "py.typed").exists())

        hacs = json.loads((REPO_ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], "Greenely Energy")
        self.assertEqual(hacs["country"], ["FI", "SE"])
        self.assertNotIn("render_readme", hacs)
        self.assertEqual(hacs["homeassistant"], "2026.11.0")
        self.assertTrue(hacs["zip_release"])
        self.assertEqual(hacs["filename"], "greenely_energy.zip")

    def test_translations_parity_and_entity_keys(self) -> None:
        trans_dir = REPO_ROOT / "custom_components" / "greenely_energy" / "translations"
        translations = {
            path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(trans_dir.glob("*.json"))
        }
        self.assertEqual(set(translations.keys()), {"en", "fi", "sv"})
        en = translations["en"]

        def key_tree(obj: object) -> object:
            if isinstance(obj, dict):
                return {k: key_tree(v) for k, v in sorted(obj.items())}
            return None

        def assert_non_empty_strings(obj: object, lang: str, path: str = "") -> None:
            if isinstance(obj, dict):
                for key, value in obj.items():
                    next_path = f"{path}.{key}" if path else key
                    assert_non_empty_strings(value, lang, next_path)
            else:
                self.assertIsInstance(obj, str, msg=f"Expected string at {lang}:{path}")
                self.assertTrue(
                    obj.strip(), msg=f"Empty translation string at {lang}:{path}"
                )
                self.assertNotRegex(
                    obj,
                    r"'\{[^}]+\}'",
                    msg=f"Single-quoted placeholder in {lang}:{path}",
                )

        def assert_placeholder_parity(
            ref_obj: object, other_obj: object, lang: str, path: str = ""
        ) -> None:
            if isinstance(ref_obj, dict) and isinstance(other_obj, dict):
                for key in ref_obj:
                    next_path = f"{path}.{key}" if path else key
                    assert_placeholder_parity(ref_obj[key], other_obj[key], lang, next_path)
            elif isinstance(ref_obj, str) and isinstance(other_obj, str):
                self.assertEqual(
                    set(re.findall(r"\{([^}]+)\}", ref_obj)),
                    set(re.findall(r"\{([^}]+)\}", other_obj)),
                    msg=f"Placeholder mismatch in {lang}:{path}",
                )

        for lang, data in translations.items():
            self.assertEqual(
                key_tree(en),
                key_tree(data),
                msg=f"Key mismatch in {lang}.json",
            )
            assert_non_empty_strings(data, lang)
            assert_placeholder_parity(en, data, lang)
            for section, steps in (
                ("config", ("user", "facility", "reauth_confirm", "reconfigure")),
                ("options", ("init",)),
            ):
                for step_id in steps:
                    step = data[section]["step"][step_id]
                    self.assertIn(
                        "description",
                        step,
                        msg=f"Missing description in {lang}.json {section}.step.{step_id}",
                    )
                    self.assertIn(
                        "data_description",
                        step,
                        msg=f"Missing data_description in {lang}.json {section}.step.{step_id}",
                    )
                    self.assertEqual(
                        set(step["data_description"].keys()),
                        set(step["data"].keys()),
                        msg=f"data_description mismatch in {lang}.json {section}.step.{step_id}",
                    )
            self.assertIn(
                "no_features_enabled",
                data["options"]["error"],
                msg=f"Missing options.error.no_features_enabled in {lang}.json",
            )

        self.assertIn("price_level", en["entity"]["sensor"])
        self.assertEqual(
            set(en["entity"]["sensor"]["price_level"]["state"].keys()),
            {"very_cheap", "cheap", "normal", "expensive", "very_expensive"},
        )
        self.assertEqual(
            set(en["entity"]["sensor"]["price_level"]["state_attributes"].keys()),
            {"price_ratio", "reference_average"},
        )
        self.assertIn("prices", en["entity"]["sensor"])
        self.assertEqual(
            set(en["entity"]["sensor"]["prices"]["state_attributes"].keys()),
            {"current_day", "current_month", "next_day", "previous_day"},
        )
        self.assertIn("quarter_hourly_prices", en["entity"]["sensor"])
        self.assertEqual(
            set(
                en["entity"]["sensor"]["quarter_hourly_prices"][
                    "state_attributes"
                ].keys()
            ),
            {"current_day", "current_month", "next_day", "previous_day"},
        )
        self.assertIn("quarter_hourly_price_level", en["entity"]["sensor"])
        self.assertEqual(
            set(en["entity"]["sensor"]["quarter_hourly_price_level"]["state"].keys()),
            {"very_cheap", "cheap", "normal", "expensive", "very_expensive"},
        )
        self.assertEqual(
            set(
                en["entity"]["sensor"]["quarter_hourly_price_level"][
                    "state_attributes"
                ].keys()
            ),
            {"price_ratio", "reference_average"},
        )
        self.assertIn("yesterday_usage", en["entity"]["sensor"])
        self.assertEqual(
            set(en["entity"]["sensor"]["yesterday_usage"]["state_attributes"].keys()),
            {"date"},
        )

        self.assertIn("get_prices", en["services"])
        self.assertEqual(
            set(en["services"]["get_prices"]["fields"].keys()),
            {"config_entry", "resolution", "day"},
        )
        self.assertEqual(
            set(en["selector"]["price_resolution"]["options"].keys()),
            {"hourly", "quarter_hourly"},
        )
        self.assertEqual(
            set(en["selector"]["price_day"]["options"].keys()),
            {"previous_day", "current_day", "next_day", "all"},
        )
        self.assertEqual(
            set(en["exceptions"].keys()),
            {
                "auth_failed",
                "cannot_connect",
                "config_entry_ambiguous",
                "config_entry_not_found",
                "facility_lookup_failed",
                "hourly_data_fetch_failed",
                "invalid_day",
                "invalid_resolution",
                "no_loaded_entries",
                "prices_disabled",
                "prices_unavailable",
                "spot_prices_fetch_failed",
            },
        )

    def test_code_translation_keys_exist_in_all_translations(self) -> None:
        comp_dir = REPO_ROOT / "custom_components" / "greenely_energy"
        trans_dir = comp_dir / "translations"
        translations = {
            path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(trans_dir.glob("*.json"))
        }

        entity_keys: set[str] = set()
        exception_keys: set[str] = set()

        for py_path in sorted(comp_dir.glob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    if (
                        any(
                            isinstance(target, ast.Name)
                            and target.id == "_attr_translation_key"
                            for target in node.targets
                        )
                        and isinstance(node.value, ast.Constant)
                        and isinstance(node.value.value, str)
                    ):
                        entity_keys.add(node.value.value)
                elif isinstance(node, ast.Call):
                    func_name = (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else (
                            node.func.attr
                            if isinstance(node.func, ast.Attribute)
                            else ""
                        )
                    )
                    for kw in node.keywords:
                        if (
                            kw.arg == "translation_key"
                            and isinstance(kw.value, ast.Constant)
                            and isinstance(kw.value.value, str)
                        ):
                            if "EntityDescription" in func_name:
                                entity_keys.add(kw.value.value)
                            else:
                                exception_keys.add(kw.value.value)

        self.assertTrue(entity_keys, "Expected to discover entity translation keys")
        self.assertTrue(
            exception_keys, "Expected to discover exception translation keys"
        )

        for lang, data in translations.items():
            for key in sorted(entity_keys):
                self.assertIn(
                    key,
                    data["entity"]["sensor"],
                    msg=f"Missing entity.sensor.{key} in {lang}.json",
                )
            for key in sorted(exception_keys):
                self.assertIn(
                    key,
                    data["exceptions"],
                    msg=f"Missing exceptions.{key} in {lang}.json",
                )

    def test_icons_json_valid_and_matches_entities_and_services(self) -> None:
        comp_dir = REPO_ROOT / "custom_components" / "greenely_energy"
        icons_path = comp_dir / "icons.json"
        self.assertTrue(icons_path.exists())
        icons = json.loads(icons_path.read_text(encoding="utf-8"))
        en = json.loads(
            (comp_dir / "translations" / "en.json").read_text(encoding="utf-8")
        )

        sensor_icons = icons["entity"]["sensor"]
        self.assertNotIn("yesterday_usage", sensor_icons)
        self.assertEqual(
            set(sensor_icons.keys()),
            {
                "prices",
                "price_level",
                "quarter_hourly_prices",
                "quarter_hourly_price_level",
            },
        )
        self.assertTrue(
            set(sensor_icons.keys()).issubset(set(en["entity"]["sensor"].keys()))
        )
        valid_price_levels = {
            "very_cheap",
            "cheap",
            "normal",
            "expensive",
            "very_expensive",
        }
        for key, spec in sensor_icons.items():
            self.assertTrue(spec["default"].startswith("mdi:"), msg=key)
            for state_key, state_icon in spec.get("state", {}).items():
                self.assertIn(state_key, valid_price_levels, msg=f"{key}.{state_key}")
                self.assertTrue(state_icon.startswith("mdi:"), msg=f"{key}.{state_key}")
                # Hassfest requires state icons to differ from default
                self.assertNotEqual(
                    state_icon, spec["default"], msg=f"{key}.{state_key}"
                )

        self.assertEqual(set(icons["services"].keys()), set(en["services"].keys()))
        self.assertTrue(icons["services"]["get_prices"]["service"].startswith("mdi:"))

    def test_services_yaml_matches_translations(self) -> None:
        comp_dir = REPO_ROOT / "custom_components" / "greenely_energy"
        services_yaml = comp_dir / "services.yaml"
        self.assertTrue(services_yaml.exists())
        parsed = yaml.safe_load(services_yaml.read_text(encoding="utf-8"))
        self.assertIsInstance(parsed, dict)
        self.assertEqual(set(parsed.keys()), {services_mod.SERVICE_GET_PRICES})

        get_prices = parsed[services_mod.SERVICE_GET_PRICES]
        fields = get_prices["fields"]
        self.assertEqual(
            set(fields.keys()),
            {
                services_mod.ATTR_CONFIG_ENTRY,
                services_mod.ATTR_RESOLUTION,
                services_mod.ATTR_DAY,
            },
        )
        self.assertEqual(
            fields["config_entry"]["selector"]["config_entry"]["integration"],
            const_mod.DOMAIN,
        )

        res_field = fields["resolution"]
        self.assertEqual(res_field["default"], services_mod.RESOLUTION_HOURLY)
        res_select = res_field["selector"]["select"]
        self.assertEqual(res_select["options"], list(services_mod.VALID_RESOLUTIONS))
        self.assertEqual(res_select["translation_key"], "price_resolution")

        day_field = fields["day"]
        self.assertEqual(day_field["default"], services_mod.DAY_ALL)
        day_select = day_field["selector"]["select"]
        self.assertEqual(day_select["options"], list(services_mod.VALID_DAYS))
        self.assertEqual(day_select["translation_key"], "price_day")

        for lang_path in sorted((comp_dir / "translations").glob("*.json")):
            data = json.loads(lang_path.read_text(encoding="utf-8"))
            self.assertEqual(
                set(data["services"][services_mod.SERVICE_GET_PRICES]["fields"].keys()),
                set(fields.keys()),
                msg=f"Service fields mismatch in {lang_path.name}",
            )
            self.assertEqual(
                set(data["selector"][res_select["translation_key"]]["options"].keys()),
                set(res_select["options"]),
                msg=f"price_resolution options mismatch in {lang_path.name}",
            )
            self.assertEqual(
                set(data["selector"][day_select["translation_key"]]["options"].keys()),
                set(day_select["options"]),
                msg=f"price_day options mismatch in {lang_path.name}",
            )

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
