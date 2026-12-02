import contextlib
import io
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import watch
from recovery import Diagnosis


class WatchTests(unittest.TestCase):
    def test_refuses_short_interval(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                watch.main(["missing.json", "--interval", "5"])
        self.assertEqual(caught.exception.code, 2)

    def test_emits_single_read_only_health_line_before_interrupt(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "config.json"
            path.write_text(json.dumps({"host": "android.example.test", "services": {"demo": "http://android.example.test/health"}}))
            with patch("watch.diagnose", return_value=Diagnosis("service", "review", ("demo",))) as diagnose, patch(
                "watch.time.sleep", side_effect=KeyboardInterrupt
            ), contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(watch.main([str(path), "--interval", "60"]), 0)
            line = json.loads(output.getvalue())
            self.assertEqual(line["layer"], "service")
            self.assertEqual(line["affected"], ["demo"])
            self.assertIn("timestamp", line)
            self.assertEqual(diagnose.call_count, 1)


if __name__ == "__main__":
    unittest.main()
