"""Synthetic signed and unsigned bundles and registry runs. No uploads or release operations."""

import copy
import json
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import yaml

import adp_publish as adp
import marketplace as market
import marketplace_ipa as ipa

TOKEN = "Test-App"
BUNDLE = "org.example.TestApp"
EXT = BUNDLE + ".Widget"
TEAM = "TESTTEAM"
ITEM = "123456"
GROUP = "com.apple.security.application-groups"
COMMIT = "a" * 40


def claims(identifier):
    return {"application-identifier": TEAM + "." + identifier,
            "com.apple.developer.team-identifier": TEAM, "get-task-allow": False,
            **({GROUP: ["group.example"]} if identifier == EXT else {})}


def metadata():
    return {"project": {"id": "unflavored", "version": "1.0.0", "build": 7,
                        "resolved": {"ios-uikit": {"id": BUNDLE}}, "store": {"apple-app-id": ITEM}}}


def package(path):
    base = "Payload/Example.app/"
    with zipfile.ZipFile(path, "w") as archive:
        for root, app, binary in [(base, BUNDLE, "Test"), (base + "PlugIns/Widget.appex/", EXT, "Widget")]:
            info = {"CFBundleIdentifier": app, "CFBundleExecutable": binary,
                    "CFBundleShortVersionString": "1.0.0", "CFBundleVersion": "7",
                    "CFBundleURLTypes": [{"CFBundleURLSchemes": ["example"]}],
                    "NSCameraUsageDescription": binary, "MinimumOSVersion": "16.0"}
            archive.writestr(root + "Info.plist", plistlib.dumps(info))
            archive.writestr(root + binary, app.encode())
            archive.writestr(root + "ignored.xcent", plistlib.dumps({"fake": True}))
        archive.writestr(base + "fr.lproj/InfoPlist.strings",
                         plistlib.dumps({"NSCameraUsageDescription": "Photo"}, fmt=plistlib.FMT_BINARY))
        archive.writestr(base + "PrivacyInfo.xcprivacy", plistlib.dumps({"NSPrivacyTracking": False}))


class Packages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.file = self.dir / "test.ipa"
        package(self.file)
        (self.dir / "Day.toml").write_text("")
        widget = self.dir / "platform/ios/Widget/Widget.entitlements"
        widget.parent.mkdir(parents=True)
        widget.write_bytes(plistlib.dumps({GROUP: ["group.example"]}))
        self.review = ipa.inspect(self.file, metadata(), self.dir, "appfair")

    def signed(self, alter=lambda value: value):
        def signature(path):
            info = claims(path.read_text())
            return alter(info) if path.name == "Widget" else info
        with patch.object(ipa, "executable_entitlements", side_effect=signature), \
                patch.object(ipa.subprocess, "run") as verify:
            actual = ipa.inspect(self.file, metadata(), self.dir, "appfair", review=self.review, team=TEAM)
            self.assertIn("--strict", verify.call_args.args[0])
            self.assertTrue(verify.call_args.kwargs["check"])
            ipa.verify_review(self.review, actual)
            return actual

    def test_extension_permissions_localizations_and_privacy_manifests(self):
        result = self.signed()
        self.assertFalse(result["privacyManifests"]["PrivacyInfo.xcprivacy"]["NSPrivacyTracking"])
        self.assertEqual(result["components"][EXT]["urlSchemes"], ["example"])
        build = market.disclosure(dict(result, sha256="d"*64, commit=COMMIT))
        self.assertEqual(build["entitlements"], [GROUP])
        self.assertEqual(build["privacy"], {"NSCameraUsageDescription": {"en": "Test", "fr": "Photo"}})

    def test_signer_cannot_change_groups_add_capabilities_or_switch_team(self):
        for extra in ({GROUP: ["other"]}, {"unexpected": True}, {"get-task-allow": True},
                      {"com.apple.developer.team-identifier": "OTHER"}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.signed(lambda info: info | extra)

    def test_changed_privacy_or_extension_is_rejected_after_review(self):
        for field in ("privacy", "urlSchemes", "minimumOS"):
            actual = self.signed()
            actual["components"][EXT][field] = None
            with self.assertRaisesRegex(ValueError, "reviewed"):
                ipa.verify_review(self.review, actual)

    def test_ipa_id_must_match_resolved_flavor(self):
        meta = metadata()
        meta["project"]["resolved"]["ios-uikit"]["id"] = "another.id"
        with self.assertRaisesRegex(ValueError, "resolved"):
            ipa.inspect(self.file, meta, self.dir, "appfair")

    def test_no_traversal_or_symlinks(self):
        for name, mode in [("Payload/../../escape", 0o100644), ("Payload/link", 0o120777)]:
            bad = zipfile.ZipInfo(name)
            bad.external_attr = mode << 16
            with zipfile.ZipFile(self.file, "w") as z:
                z.writestr(bad, "something")
            with self.assertRaises(ValueError), tempfile.TemporaryDirectory() as out:
                ipa.unpack(self.file, Path(out))

    def test_review_detects_changed_values_and_added_removed_keys(self):
        previous = self.signed()
        now = copy.deepcopy(self.review)
        now["components"][EXT]["entitlements"][GROUP] = ["new.group"]
        del now["components"][EXT]["privacy"]["NSCameraUsageDescription"]
        now["components"][BUNDLE]["privacy"]["NSPhotoLibraryUsageDescription"] = {"en": "@attack"}
        now["privacyManifests"]["PrivacyInfo.xcprivacy"]["NSPrivacyTracking"] = True
        report = market.review_diff(previous, now)
        self.assertIn("Changed <code>Extension " + EXT + " / entitlements / " + GROUP, report)
        self.assertIn("Added <code>privacy / NSPhotoLibrary", report)
        self.assertIn("Removed <code>Extension", report)
        self.assertIn("Changed <code>Privacy manifest", report)
        self.assertNotIn("@attack", report)


def row(token=TOKEN, item=ITEM, bundle=BUNDLE, build="7"):
    component = {"entitlements": {}, "signedEntitlements": {}, "privacy": {}, "minimumOS": "15.0"}
    return {"token": token, "version": "1.0.0", "build": build, "commit": COMMIT, "appleItemId": item,
            "bundleId": bundle, "sha256": "b"*64, "components": {bundle: component}, "privacyManifests": {}}


class Registry(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "apps").mkdir()
        self.app = {"token": TOKEN, "title": "Example", "tag": "v1.0.0", "commit": COMMIT}
        self.manifest()
        self.receipt = self.root / ("marketplace-record-" + TOKEN) / (TOKEN + ".json")
        self.receipt.parent.mkdir()
        self.receipt.write_text(market.dump(row()))
        self.matrix = {"include": [self.app | {"repo": TOKEN + "/" + TOKEN}]}
        self.generated = self.root / "marketplace.yaml"

    def manifest(self, **settings):
        (self.root / "apps" / (TOKEN + ".yaml")).write_text(yaml.safe_dump(self.app | settings))

    def run_record(self, channels=(market.APPLE,)):
        market.reconcile(self.root, self.matrix, {TOKEN: channels}, self.root)
        return yaml.safe_load(self.generated.read_text())["apps"]

    def test_first_release_retry_updated_build_opt_out_and_reinstatement(self):
        self.assertEqual(self.run_record(["google-play-store"]), {})
        self.assertIn("1.0.0+7", self.run_record()[ITEM]["builds"])
        first = self.generated.read_bytes()
        self.run_record()
        self.assertEqual(first, self.generated.read_bytes())
        self.receipt.write_text(market.dump(row(build="8")))
        self.assertEqual(set(self.run_record()[ITEM]["builds"]), {"1.0.0+7", "1.0.0+8"})
        self.manifest(marketplace={"altstore": False}, title="New name")
        entry = self.run_record([])[ITEM]
        self.assertFalse(entry["altstore"])
        self.assertEqual(entry["title"], "New name")
        self.manifest(marketplace={"appfair": False})
        self.assertEqual(self.run_record([]), {})
        self.manifest()
        self.assertIn(ITEM, self.run_record([]))

    def test_missing_or_stale_artifact_preserves_last_good_record(self):
        self.run_record()
        before = self.generated.read_bytes()
        for r in (row() | {"sha256": "c"*64}, row() | {"commit":"e"*40},
                  row(item="77", build="8"), row(bundle="other.id", build="9"), row(build="../../x")):
            self.receipt.write_text(market.dump(r))
            with self.assertRaises(ValueError):
                self.run_record()
            self.assertEqual(self.generated.read_bytes(), before)
        self.receipt.unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            self.run_record()
        self.assertEqual(len(market.records(self.root)), 1)

    def test_stale_workflow_does_not_revive_an_old_submission(self):
        self.run_record()
        self.manifest(commit="f"*40)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.run_record()

    def test_conflicting_owners_and_impostor_client(self):
        for other in (row("Other-App", ITEM, "other.app"), row("Other-App", "42", BUNDLE),
                      row("Other-App", "6480579814", "other.app")):
            with self.assertRaises(ValueError):
                market.generate(self.root, {"a": row(), "b": other})

    def test_policy_and_drift(self):
        for invalid in ({"other": True}, {"altstore": "false"}, {"appfair": False, "altstore": True}):
            with self.assertRaises(ValueError):
                market.policy({"marketplace": invalid})
        self.run_record()
        self.generated.write_text("stale")
        with self.assertRaisesRegex(ValueError, "stale"):
            market.reconcile(self.root, self.matrix, {}, self.root, check=True)

    def test_reproducible_repository_and_legacy_pin(self):
        market.reconcile(market.ROOT, {"include":[]}, {}, None, check=True)
        self.assertNotIn("6480579814", yaml.safe_load((market.ROOT/"marketplace.yaml").read_text())["apps"])
        with self.assertRaisesRegex(ValueError, "legacy"):
            market.disclosure(row() | {"legacy":"42"})

    def test_callback_waits_for_exact_build_and_rejects_old_adp(self):
        self.run_record()
        payload = {"appleItemId": ITEM, "bundleId": BUNDLE, "shortVersion":"1.0.0","bundleVersion":"7"}
        answers = iter([(200, b"schema: 2\napps: {}"), (200, self.generated.read_bytes())])
        with patch.object(adp, "ROOT", self.root):
            fresh = adp.await_record(payload, 2, get=lambda *a, **k: next(answers), sleep=lambda _: None)
            self.assertEqual(fresh, self.generated.read_bytes())
            self.assertTrue(adp.approved_build(payload, adp.listed(ITEM)))
            self.assertFalse(adp.approved_build(payload | {"bundleVersion":"6"}, adp.listed(ITEM)))
            with self.assertRaises(SystemExit):
                adp.await_record(payload, 1, get=lambda *a, **k: (503, b""))

    def test_missing_apple_receipt_is_detected_even_when_yaml_was_regenerated(self):
        self.run_record([])
        (self.root / "state").mkdir(exist_ok=True)
        ledger = {"apps": {TOKEN: {"tags": {market.APPLE: "v1.0.0"}}}}
        (self.root / "state/published.json").write_text(json.dumps(ledger))
        with self.assertRaisesRegex(ValueError, "missing Apple publication"):
            market.reconcile(self.root, self.matrix, {}, self.root, check=True)
        self.run_record()
        market.reconcile(self.root, self.matrix, {}, self.root, check=True)

    def test_record_after_an_independent_release_does_not_drop_new_apps(self):
        self.run_record()
        second = row("Another-App", "45678", "org.example.Another")
        entry = self.app | {"token": "Another-App", "repo": "Another-App/Another-App"}
        (self.root / "apps/Another-App.yaml").write_text(yaml.safe_dump(entry))
        folder = self.root / "marketplace-record-Another-App"
        folder.mkdir()
        (folder / "Another-App.json").write_text(market.dump(second))
        market.reconcile(self.root, {"include":[entry]}, {"Another-App":[market.APPLE]}, self.root)
        self.assertEqual(set(self.run_record()), {ITEM, "45678"})


class SubmissionWorkflow(unittest.TestCase):
    def test_review_and_record_are_in_both_release_paths(self):
        def steps(name):
            return yaml.safe_load((market.ROOT / ".github/actions" / name / "action.yml").read_text())["runs"]["steps"]
        validate = steps("validate-package")
        self.assertTrue(any("marketplace.py review" in s.get("run", "") for s in validate))
        sign = steps("sign-submit")
        capture = next(i for i,s in enumerate(sign) if "marketplace.py signed" in s.get("run", ""))
        self.assertLess(next(i for i,s in enumerate(sign) if s.get("id") == "sign"), capture)
        self.assertLess(capture, next(i for i,s in enumerate(sign) if "store-upload" in s.get("uses", "")))
        for workflow in ("pr", "publish"):
            jobs = yaml.safe_load((market.ROOT / ".github/workflows" / f"{workflow}.yml").read_text())["jobs"]
            self.assertIn("validate", jobs["submit"]["needs"])
            self.assertTrue(any(s.get("uses") == "./.github/actions/record" for s in jobs["stores"]["steps"]))
            if workflow == "pr":
                self.assertIn("review", jobs["submit"]["needs"])
                self.assertIn("review", jobs["release"]["needs"])
        record = next(s["run"] for s in steps("record") if s.get("id") == "record")
        self.assertLess(record.index("git fetch"), record.index("marketplace.py generate"))
        self.assertLess(record.index("marketplace.py generate"), record.index("git add"))
        self.assertIn("state/marketplace marketplace.yaml", record)

    def test_preflight_apple_id_must_match_the_review_and_retries_reuse_the_record(self):
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "apps").mkdir()
            app = {"token": TOKEN, "tag":"v1.0.0", "commit":COMMIT, "title":"Example",
                   "distribution":{"ios-uikit":[market.APPLE]}}
            (root / f"apps/{TOKEN}.yaml").write_text(yaml.safe_dump(app))
            args = Namespace(command="signed", token=TOKEN, ipa=root/"input", project=root, flavor="appfair",
                             metadata=root/"metadata", review=root/"review", apple_id=root/"item",
                             output=root/"out", team=TEAM, lane="ios release", locale="en")
            args.metadata.write_text("{}")
            args.ipa.write_bytes(b"synthetic")
            args.apple_id.write_text("999")
            signed = row()
            for key in ("token","sha256","commit"):
                del signed[key]
            review = copy.deepcopy(signed)
            del review["components"][BUNDLE]["signedEntitlements"]
            args.review.write_text(market.dump(review))
            with patch.object(market, "ROOT", root), patch.object(market, "inspect", return_value=signed):
                with self.assertRaisesRegex(ValueError, "Apple ID"):
                    market.capture(args)
                args.apple_id.write_text(ITEM)
                args.lane = "ios submit"
                with self.assertRaisesRegex(ValueError, "original marketplace record"):
                    market.capture(args)
                dest = root / "state/marketplace" / market.filename(row())
                dest.parent.mkdir(parents=True)
                dest.write_text(market.dump(row()))
                # A rebuilt binary has a different digest. Preserve Apple's original build.
                market.capture(args)
                self.assertEqual((args.output/f"{TOKEN}.json").read_text(), dest.read_text())
