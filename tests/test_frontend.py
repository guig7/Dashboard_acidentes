import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
TEST_FILE = Path(__file__).parent / "frontend" / "script.test.js"


@unittest.skipUnless(NODE, "Node.js não está disponível neste ambiente.")
class FrontendScriptTests(unittest.TestCase):
    def test_dashboard_script(self):
        result = subprocess.run(
            [NODE, "--test", str(TEST_FILE)],
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
