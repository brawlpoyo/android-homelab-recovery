"""Clean-checkout onboarding tests; no remote machine is contacted."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import setup
from recovery import Diagnosis


class SetupTests(unittest.TestCase):
    def test_interactive_setup_writes_private_config_and_diagnoses(self):
        answers = iter(["android.example.test", "8022", "termux", "", "demo", "http://android.example.test:8080/health"])
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "config.json"
            with patch("builtins.input", side_effect=lambda _: next(answers)), patch(
                "setup.diagnose", return_value=Diagnosis("healthy", "none", ())
            ) as diagnose:
                with contextlib.redirect_stdout(io.StringIO()) as printed:
                    result = setup.main(["--output", str(output)])
            self.assertEqual(result, 0)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(output.read_text())["services"], {"demo": "http://android.example.test:8080/health"})
            self.assertEqual(diagnose.call_count, 1)
            self.assertIn("healthy", printed.getvalue())

    def test_invalid_url_does_not_create_config(self):
        answers = iter(["android.example.test", "8022", "termux", "", "demo", "http://other.example.test/health"])
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "config.json"
            with patch("builtins.input", side_effect=lambda _: next(answers)):
                with contextlib.redirect_stderr(io.StringIO()):
                    result = setup.main(["--output", str(output)])
            self.assertEqual(result, 2)
            self.assertFalse(output.exists())

    def test_existing_config_is_never_overwritten_or_truncated(self):
        answers = iter(["android.example.test", "8022", "termux", "", "demo", "http://android.example.test/health"])
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "config.json"
            output.write_text("precious")
            with patch("builtins.input", side_effect=lambda _: next(answers)):
                with contextlib.redirect_stderr(io.StringIO()):
                    result = setup.main(["--output", str(output)])
            self.assertEqual(result, 2)
            self.assertEqual(output.read_text(), "precious")

    def test_racing_creation_does_not_replace_another_file(self):
        answers = iter(["android.example.test", "8022", "termux", "", "demo", "http://android.example.test/health"])
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "config.json"
            def race(source, destination, **kwargs):
                output.write_text("precious")
                return real_link(source, destination, **kwargs)
            real_link = setup.os.link
            with patch("builtins.input", side_effect=lambda _: next(answers)), patch("setup.os.link", side_effect=race):
                with contextlib.redirect_stderr(io.StringIO()):
                    result = setup.main(["--output", str(output)])
            self.assertEqual(result, 2)
            self.assertEqual(output.read_text(), "precious")
            self.assertEqual(list(Path(root).glob(".config-*")), [])

    def test_symlink_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "target"
            target.write_text("precious")
            output = Path(root) / "config.json"
            output.symlink_to(target)
            with contextlib.redirect_stderr(io.StringIO()):
                result = setup.main(["--output", str(output)])
            self.assertEqual(result, 2)
            self.assertEqual(target.read_text(), "precious")


if __name__ == "__main__":
    unittest.main()
