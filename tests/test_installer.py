"""Prevent unintended changes to the Windows in-place upgrade identity."""
from pathlib import Path
import unittest


class InstallerTests(unittest.TestCase):
    def test_machine_upgrade_contract(self):
        path = Path(__file__).resolve().parents[1] / "packaging/lan/Remote-Code-Setup.iss"
        text = path.read_text(encoding="utf8")
        setup = text.split("[Setup]", 1)[1].split("[Files]", 1)[0]
        settings = dict(line.split("=", 1) for line in setup.splitlines() if "=" in line)
        for key, expected in {
            "AppId": "BrainLeech198.RemoteCode",
            "AppName": "Remote Code",
            "PrivilegesRequired": "admin",
            "ArchitecturesInstallIn64BitMode": "x64compatible",
            "DefaultDirName": r"{autopf}\Remote Code",
            "UsePreviousAppDir": "yes",
            "DisableDirPage": "auto",
            "AppVersion": "{#RemoteCodeVersion}",
            "OutputBaseFilename": "Remote-Code-Setup-{#RemoteCodeVersion}",
        }.items():
            self.assertEqual(settings.get(key), expected, key)
        self.assertNotIn("PrivilegesRequiredOverridesAllowed", settings)
        cleanup = text.split("[InstallDelete]", 1)[1].split("[Icons]", 1)[0]
        programs = ("RemoteCtl", "RemoteCode-MCP")
        self.assertEqual(cleanup.strip().splitlines(), [
            rf'Type: filesandordirs; Name: "{{app}}\{name}"' for name in programs
        ])
        for name in programs:
            self.assertIn(rf'DestDir: "{{app}}\{name}"', text)

    def test_no_broad_close(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "remotectl/install_update.ps1").read_text(encoding="utf8")
        installer = (root / "packaging/lan/Remote-Code-Setup.iss").read_text(encoding="utf8")
        self.assertIn("/NOCLOSEAPPLICATIONS", script)
        self.assertNotIn("/CLOSEAPPLICATIONS", script)
        self.assertIn("CloseApplications=no", installer)
        self.assertIn("CompareText(Process.ExecutablePath, Target) = 0", installer)
        self.assertIn("RegQueryStringValue(HKLM64", installer)
