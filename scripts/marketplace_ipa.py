"""Inspect the reviewed iOS package and the detached signer's output. Never run app code."""

import hashlib
import json
import plistlib
import re
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from ios_entitlements import AUTOMATIC, checked_file, executable_entitlements, requested_entitlements, verify


def unpack(ipa, directory):
    """Only regular files in the payload. Never follow archive links or overwrite a file."""
    with zipfile.ZipFile(ipa) as archive:
        total = 0
        seen = set()
        for entry in archive.infolist():
            if not entry.filename.startswith("Payload/"):
                continue
            path = PurePosixPath(entry.filename)
            total += entry.file_size
            if (total > 4_000_000_000 or ".." in path.parts or path in seen
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("invalid or oversized IPA payload")
            seen.add(path)
            dest = directory / path
            if entry.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, dest.open("xb") as out:
                while chunk := source.read(1024 * 1024):
                    out.write(chunk)
            if entry.external_attr >> 16 & 0o111:
                dest.chmod(0o700)
    apps = list((directory / "Payload").glob("*.app"))
    if len(apps) != 1:
        raise ValueError("expected one top-level app")
    return apps[0]


def read_plist(path):
    if path.stat().st_size > 4_000_000:
        raise ValueError("oversized app metadata")
    try:
        value = plistlib.loads(path.read_bytes())
    except plistlib.InvalidFileException:
        if path.suffix != ".strings":
            raise
        # Localized strings can also use the older text plist format.
        value = plistlib.loads(subprocess.check_output(["/usr/bin/plutil", "-convert", "xml1", "-o", "-", path]))
    if not isinstance(value, dict):
        raise ValueError("expected a property list dictionary")
    return value


def permissions(bundle, info):
    privacy = {}
    base = info.get("CFBundleDevelopmentRegion", "en")
    def collect(data, language):
        for key, value in data.items():
            if key.endswith("UsageDescription"):
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("missing privacy usage description")
                privacy.setdefault(key, {})[language] = value
    collect(info, base)
    for path in sorted(bundle.glob("*.lproj/InfoPlist.strings")):
        collect(read_plist(path), path.parent.stem)
    return privacy


def inspect(ipa, metadata, project, flavor, *, review=None, team=None):
    """Capture the same reviewable fields before and after signing."""
    project_data = metadata["project"]
    target = project_data["resolved"]["ios-uikit"]
    item = str(project_data.get("store", {}).get("apple-app-id", ""))
    requested = requested_entitlements(project, flavor)
    with tempfile.TemporaryDirectory() as directory:
        app = unpack(ipa, Path(directory))
        if review is not None:
            subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
        info = read_plist(app / "Info.plist")
        bundle_id = info["CFBundleIdentifier"]
        version = str(info["CFBundleShortVersionString"])
        build = str(info["CFBundleVersion"])
        for field, expected in (("id", bundle_id), ("version", version), ("build", build)):
            if str(target.get(field, project_data.get(field))) != expected:
                raise ValueError(f"IPA {field} differs from resolved iOS metadata")
        components = {}
        bundles = [app] + sorted(p for p in app.rglob("*") if p.suffix in (".appex", ".app") and p.is_dir())
        for bundle in bundles:
            data = read_plist(bundle / "Info.plist")
            identifier = data["CFBundleIdentifier"]
            if identifier in components or (bundle != app and not identifier.startswith(bundle_id + ".")):
                raise ValueError("invalid embedded bundle identity")
            name = data["CFBundleExecutable"]
            if not name or Path(name).name != name or not (bundle / name).is_file():
                raise ValueError("invalid executable path")
            if review is not None:
                claims = executable_entitlements(bundle / name)
                signer = claims.get("com.apple.developer.team-identifier")
                if not team or signer != team:
                    raise ValueError("unexpected distribution team")
                declared = review["components"][identifier]["entitlements"]
                if bundle == app and plistlib.dumps(requested) != plistlib.dumps(declared):
                    raise ValueError("entitlement declarations changed after review")
                verify(declared, claims, identifier)
                # Store only verified, non-automatic values. Declarations with
                # build variables stay alongside them for future comparisons.
                entitlements = declared
                actual = {k: v for k, v in claims.items() if k not in AUTOMATIC}
            elif bundle == app:
                entitlements = requested
            else:
                # Extensions can already be signed. For an unsigned extension require
                # the signing job to add no unreviewed capabilities.
                declaration = Path(project).resolve() / "platform/ios" / bundle.stem / (bundle.stem + ".entitlements")
                declaration = checked_file(Path(project).resolve(), declaration)
                if declaration.exists():
                    entitlements = read_plist(declaration)
                elif (bundle / "_CodeSignature").is_dir():
                    entitlements = {k: v for k, v in executable_entitlements(bundle / name).items() if k not in AUTOMATIC}
                else:
                    entitlements = {}
            components[identifier] = {
                "entitlements": entitlements,
                "privacy": permissions(bundle, data),
                "urlSchemes": sorted({s for row in data.get("CFBundleURLTypes", []) for s in row.get("CFBundleURLSchemes", [])}),
                "capabilities": data.get("UIRequiredDeviceCapabilities", []),
                "minimumOS": data.get("MinimumOSVersion", ""),
                "displayName": data.get("CFBundleDisplayName", data.get("CFBundleName", "")),
            }
            if review is not None:
                components[identifier]["signedEntitlements"] = actual
        manifests = {p.relative_to(app).as_posix(): read_plist(p) for p in sorted(app.rglob("*.xcprivacy"))}
        return {"appleItemId": item, "bundleId": bundle_id, "version": version, "build": build,
                "components": components, "privacyManifests": manifests}


def verify_review(review, signed):
    """Compare typed values including arrays, entitlement groups and localized text."""
    expected = json.loads(json.dumps(signed))
    for component in expected["components"].values():
        del component["signedEntitlements"]
    if json.dumps(expected, sort_keys=True) != json.dumps(review, sort_keys=True):
        raise ValueError("signed package differs from the reviewed metadata")


def digest(ipa):
    with ipa.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
