"""Pi launcher: one settings file instead of exports in every terminal."""

import tempfile
import unittest
from pathlib import Path

from collector import pi_run


class PiRunTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "pi.env"
        self.env = {
            "CARE_INSPECTOR_ENV_FILE": str(self.file),
            "CARE_INSPECTOR_PRINTER_LOCK": str(Path(self.tmp.name) / "l" / "p.lock"),
        }

    def test_example_file_is_valid_and_safe(self):
        example = Path(pi_run.__file__).parent / "systemd" / "pi-cloud.env.example"
        settings, problems = pi_run.parse_env_file(example.read_text())
        self.assertEqual(problems, [])
        # Printer writes are never enabled by the shipped example.
        self.assertEqual(settings["CARE_INSPECTOR_ENABLE_PHYSICAL_COMMANDS"], "0")
        self.assertEqual(settings["CARE_INSPECTOR_PHYSICAL_COMMISSIONED"], "0")

    def test_parsing_comments_quotes_export_and_typos(self):
        settings, problems = pi_run.parse_env_file(
            "# comment\n\n"
            'CARE_INSPECTOR_BACKEND_URL="https://a.example"\n'
            "export CARE_INSPECTOR_TRANSPORT=sim7028\n"
            "CARE_INSPECTOOR_PHYSICAL_SERIAL=1\n"
            "garbage\n"
        )
        self.assertEqual(settings["CARE_INSPECTOR_BACKEND_URL"], "https://a.example")
        self.assertEqual(settings["CARE_INSPECTOR_TRANSPORT"], "sim7028")
        self.assertEqual(len(problems), 2)
        self.assertIn("CARE_INSPECTOOR_PHYSICAL_SERIAL", problems[0])

    def test_file_overrides_stale_exports_and_runs_service(self):
        self.file.write_text("CARE_INSPECTOR_BACKEND_URL=https://new.example\n")
        self.env["CARE_INSPECTOR_BACKEND_URL"] = "https://old.example"
        calls = []
        result = pi_run.main(
            ["telemetry"], environ=self.env,
            run_module=lambda name, **kw: calls.append(
                (name, self.env["CARE_INSPECTOR_BACKEND_URL"])),
        )
        self.assertEqual(result, 0)
        self.assertEqual(calls, [("collector.pi_telemetry_service",
                                  "https://new.example")])
        self.assertTrue((Path(self.tmp.name) / "l").is_dir())

    def test_every_service_maps_to_a_module(self):
        import importlib.util
        for module in pi_run.SERVICES.values():
            self.assertIsNotNone(importlib.util.find_spec(module), module)

    def test_missing_file_and_bad_usage(self):
        with self.assertRaises(FileNotFoundError):
            pi_run.main(["cloud"], environ=self.env, run_module=self.fail)
        self.assertEqual(pi_run.main(["nope"], environ=self.env), 2)


if __name__ == "__main__":
    unittest.main()
