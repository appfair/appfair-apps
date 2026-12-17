"""Synthetic app declarations and signed capabilities for the store job."""
import plistlib
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from ios_entitlements import requested_entitlements, signed_entitlements, verify

APP = "org.example.browser"
GAME = "com.apple.developer.game-center"
BROWSER = "com.apple.developer.web-browser"
GROUPS = "keychain-access-groups"
BASE = {
    "application-identifier": "PREFIX." + APP,
    "com.apple.developer.team-identifier": "TEAM",
    "get-task-allow": False,
    "beta-reports-active": True,
}
REQUESTED = {
    BROWSER: True,
    GROUPS: ["$(AppIdentifierPrefix)org.example"],
    "aps-environment": "$(DAY_APNS_ENVIRONMENT)",
}
SIGNED = {**BASE, BROWSER: True, GROUPS: ["PREFIX.org.example"], "aps-environment": "production"}


class SigningDeclarations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.ios = self.root / "platform/ios"
        (self.ios / "Runner").mkdir(parents=True)
        self.config = self.ios / "DayApp.xcconfig"
        (self.root / "Day.toml").write_text('[app]\ntitle = "Browser"\n')
        (self.ios / "Runner/Browser.entitlements").write_bytes(plistlib.dumps(REQUESTED))

    def test_day_project_root_from_xcconfig(self):
        self.config.write_text(
            'CODE_SIGN_ENTITLEMENTS = $(DAY_PROJECT_ROOT)/platform/ios/Runner/Browser.entitlements\n'
            '#include? "../../build/day/xcconfig/ios.xcconfig"\n'
            '#include? "DayApp.local.xcconfig"\n'
        )
        self.assertEqual(requested_entitlements(self.root, "appfair"), REQUESTED)

    def test_device_release_setting_and_includes(self):
        self.config.write_text('#include "$(SRCROOT)/Signing.xcconfig"\n')
        (self.ios / "Signing.xcconfig").write_text(
            'CODE_SIGN_ENTITLEMENTS[config=Release][sdk=iphoneos*] = "Runner/Browser.entitlements"\n'
            'CODE_SIGN_ENTITLEMENTS[config=Debug] = Debug.entitlements\n'
            'CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*] = Simulator.entitlements\n'
        )
        self.assertEqual(requested_entitlements(self.root, ""), REQUESTED)

    def test_flavor_then_manifest_then_xcconfig(self):
        self.config.write_text('CODE_SIGN_ENTITLEMENTS = Missing.entitlements')
        (self.root / "Day.toml").write_text(
            '[signing.ios]\nentitlements = "platform/ios/Runner/Browser.entitlements"\n')
        (self.root / "Day-appfair.toml").write_text('[signing.ios]\nentitlements = "Game.entitlements"\n')
        (self.root / "Game.entitlements").write_bytes(plistlib.dumps({GAME: True}))
        self.assertEqual(requested_entitlements(self.root, ""), REQUESTED)
        self.assertEqual(requested_entitlements(self.root, "appfair"), {GAME: True})

    def test_no_declaration_requests_nothing_even_with_an_unrelated_plist(self):
        self.assertEqual(requested_entitlements(self.root, ""), {})

    def test_missing_malformed_and_external_declarations_stop_signing(self):
        self.config.write_text("CODE_SIGN_ENTITLEMENTS = Missing.entitlements\n")
        with self.assertRaises(FileNotFoundError):
            requested_entitlements(self.root, "")
        (self.ios / "Missing.entitlements").write_bytes(plistlib.dumps(["invalid"]))
        with self.assertRaisesRegex(ValueError, "dictionary"):
            requested_entitlements(self.root, "")
        (self.ios / "Link.entitlements").symlink_to(self.ios / "Runner/Browser.entitlements")
        for name in ("Link.entitlements", "../../../outside.entitlements", "$(SECRET)"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.config.write_text(f"CODE_SIGN_ENTITLEMENTS = {name}\n")
                requested_entitlements(self.root, "")


class EntitlementChecks(unittest.TestCase):
    def test_preserves_declared_capabilities_and_signing_fields(self):
        verify({}, BASE, APP)
        verify(REQUESTED, SIGNED, APP)
        verify({GAME: True}, {**BASE, GAME: True}, APP)

    def test_rejects_extra_game_center_and_wildcard_keychain(self):
        with self.assertRaisesRegex(ValueError, "unexpected: .*game-center.*changed: keychain-access-groups"):
            verify(REQUESTED, {**SIGNED, GAME: True, GROUPS: ["PREFIX.*", "com.apple.token"]}, APP)

    def test_missing_or_changed_entitlements_block_submission(self):
        for signed in (BASE, {**SIGNED, BROWSER: False}, {**SIGNED, BROWSER: 1},
                       {**SIGNED, "get-task-allow": True}, {**SIGNED, "aps-environment": "development"},
                       {**SIGNED, "application-identifier": "TEAM.other"}):
            with self.subTest(signed=signed), self.assertRaises(ValueError):
                verify(REQUESTED, signed, APP)

    def test_reads_the_main_executable_and_ignores_packaged_plists(self):
        def command(args, **kwargs):
            if args[0] == "/usr/bin/codesign":
                self.assertEqual(args[-1].read_bytes(), b"signed executable")
                self.assertIn("--der", args)
                return b"synthetic DER"
            self.assertEqual(args, ["/usr/bin/derq", "query", "-x"])
            self.assertEqual(kwargs["input"], b"synthetic DER")
            return plistlib.dumps(SIGNED)

        with tempfile.TemporaryDirectory() as folder, patch.object(subprocess, "check_output", command):
            ipa = Path(folder) / "browser.ipa"
            with zipfile.ZipFile(ipa, "w") as z:
                z.writestr("Payload/Browser.app/Info.plist", plistlib.dumps(
                    {"CFBundleIdentifier": APP, "CFBundleExecutable": "Browser"}))
                z.writestr("Payload/Browser.app/Browser", b"signed executable")
                z.writestr("Payload/Browser.app/archived-expanded-entitlements.xcent", plistlib.dumps(BASE))
            self.assertEqual(signed_entitlements(ipa, APP), SIGNED)
            with self.assertRaisesRegex(ValueError, "identifier"):
                signed_entitlements(ipa, "org.example.other")
