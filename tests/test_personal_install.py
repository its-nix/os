from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy/personal/install.sh"


class PersonalInstallTest(unittest.TestCase):
    def test_script_parses(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_every_pin_it_reads_is_in_the_dockerfile(self):
        dockerfile = (ROOT / "deploy/t3/Dockerfile").read_text()
        pins = re.findall(r"\$\(pin (\w+)\)", SCRIPT.read_text())
        self.assertTrue(pins)
        for name in pins:
            self.assertRegex(dockerfile, rf"(?m)^ARG {name}=\S+$")

    def test_a_personal_server_never_starts_on_the_company_label(self):
        self.assertIn("Environment=NIX_AGENT_LABEL=agent:$name", SCRIPT.read_text())
        workflow = (ROOT / "deploy/t3/workflows/issue-to-outcome.ts").read_text()
        self.assertIn('env("NIX_AGENT_LABEL", "agent")', workflow)
        self.assertNotIn('=== "agent");', workflow)
