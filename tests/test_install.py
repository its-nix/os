from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "install/install.sh"


class InstallTest(unittest.TestCase):
    def test_script_parses(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_every_pin_it_reads_exists(self):
        versions = (ROOT / "install/versions.env").read_text()
        pins = re.findall(r"\$\(pin (\w+)\)", SCRIPT.read_text())
        self.assertTrue(pins)
        for name in pins:
            self.assertRegex(versions, rf"(?m)^{name}=\S+$")
