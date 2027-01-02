"""Carry the pinned app's requested capabilities through detached iOS signing."""
import argparse
import fnmatch
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path


def checked_file(root, path):
    """Only read regular files in the sparse checkout, never a link to the runner."""
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root) or path.resolve() != path:
        raise ValueError("signing declarations must be regular files inside the checkout")
    if path.exists() and not path.is_file():
        raise ValueError("expected a regular file for an iOS signing declaration")
    return path


def release_entitlements(root):
    """Read CODE_SIGN_ENTITLEMENTS without running xcodebuild or expanding runner variables."""
    ios = root / "platform/ios"
    build = {"config": "Release", "sdk": "iphoneos", "arch": "arm64"}
    setting = None

    def resolve(base, value):
        for name, directory in {"DAY_PROJECT_ROOT": root, "SRCROOT": ios, "PROJECT_DIR": ios,
                                "SOURCE_ROOT": ios, "CONFIGURATION": "Release"}.items():
            value = value.replace("$(" + name + ")", str(directory))
            value = value.replace("${" + name + "}", str(directory))
        if "$" in value:
            raise ValueError("unresolved iOS signing path, set signing.ios.entitlements")
        return checked_file(root, base / value)

    def read(path, parents):
        nonlocal setting
        if path in parents:
            raise ValueError("recursive iOS xcconfig include")
        for line in path.read_text().splitlines():
            line = line.split("//", 1)[0].strip()
            include = re.fullmatch(r'#include(\??)\s*"([^"]+)"', line)
            if include:
                child = resolve(path.parent, include[2])
                if not include[1] or child.exists():
                    read(child, parents | {path})
            elif line.startswith("#include"):
                raise ValueError("unsupported xcconfig include, set signing.ios.entitlements")
            elif line.startswith("CODE_SIGN_ENTITLEMENTS"):
                match = re.fullmatch(r"CODE_SIGN_ENTITLEMENTS((?:\[[^]]+\])*)\s*=\s*(.*)", line)
                if not match:
                    raise ValueError("unsupported CODE_SIGN_ENTITLEMENTS, set signing.ios.entitlements")
                conditions = re.findall(r"\[([^]]+)\]", match[1])
                selectors = [c.split("=", 1) for c in conditions]
                if any(len(c) != 2 or c[0] not in build for c in selectors):
                    raise ValueError("unsupported CODE_SIGN_ENTITLEMENTS selector")
                if all(fnmatch.fnmatchcase(build[key], pattern) for key, pattern in selectors):
                    setting = match[2].strip().strip('"')

    config = checked_file(root, ios / "DayApp.xcconfig")
    if config.exists():
        read(config, set())
    return resolve(ios, setting) if setting else None


def requested_entitlements(project, flavor):
    root = Path(project).resolve(strict=True)
    manifests = [root / "Day.toml"]
    if flavor:
        overlay = checked_file(root, root / f"Day-{flavor}.toml")
        if overlay.exists():
            manifests.append(overlay)
    path = None
    for manifest in reversed(manifests):
        data = tomllib.loads(checked_file(root, manifest).read_text())
        ios = data.get("signing", {}).get("ios", {})
        if "entitlements" in ios:
            path = root / ios["entitlements"]
            break
    if path is None:
        path = release_entitlements(root)
    if path is None:
        return {}
    value = plistlib.loads(checked_file(root, path).read_bytes())
    if not isinstance(value, dict):
        raise ValueError("iOS entitlements must be a plist dictionary")
    return value


def signed_entitlements(ipa, app_id):
    """Read the main executable's signature, never an .xcent file supplied by the app."""
    with zipfile.ZipFile(ipa) as archive, tempfile.TemporaryDirectory() as tmp:
        infos = [name for name in archive.namelist()
                 if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)]
        if len(infos) != 1:
            raise ValueError("expected a single top-level app in the signed IPA")
        info_path = infos[0]
        info = plistlib.loads(archive.read(info_path))
        if info["CFBundleIdentifier"] != app_id:
            raise ValueError("signed IPA bundle identifier differs from the submission")
        binary = Path(tmp) / "executable"
        executable = info["CFBundleExecutable"]
        name = info_path.removesuffix("Info.plist") + executable
        if "/" in executable or archive.namelist().count(name) != 1:
            raise ValueError("expected a single main executable in the signed IPA")
        with archive.open(name) as source, binary.open("wb") as dest:
            shutil.copyfileobj(source, dest)
        return executable_entitlements(binary)


def executable_entitlements(binary):
    # Device signatures can contain only DER. Asking codesign for XML in that
    # case gives an empty string even when the app claims capabilities.
    der = subprocess.check_output(["/usr/bin/codesign", "-d", "--entitlements", "-", "--der", binary])
    xml = subprocess.check_output(["/usr/bin/derq", "query", "-x"], input=der)
    return plistlib.loads(xml)


AUTOMATIC = {"application-identifier", "com.apple.developer.team-identifier",
             "beta-reports-active", "get-task-allow"}


def verify(requested, signed, app_id):
    """Day adds identity and distribution fields. All other values belong to the app."""
    prefix, _, bundle = signed.get("application-identifier", "").partition(".")
    team = signed.get("com.apple.developer.team-identifier")
    if not prefix or bundle != app_id or not team or signed.get("get-task-allow", False) is not False:
        raise ValueError("invalid iOS distribution identity or debugging enabled")
    variables = {
        "AppIdentifierPrefix": prefix + ".", "TeamIdentifierPrefix": team + ".",
        "DEVELOPMENT_TEAM": team, "PRODUCT_BUNDLE_IDENTIFIER": app_id,
        "CFBundleIdentifier": app_id,
    }

    def expand(value):
        if isinstance(value, str):
            return re.sub(r"\$\((\w+)\)|\$\{(\w+)\}",
                          lambda m: variables[m[1] or m[2]], value)
        if isinstance(value, list):
            return [expand(v) for v in value]
        if isinstance(value, dict):
            return {k: expand(v) for k, v in value.items()}
        return value

    # Day takes the push environment from the profile when this value uses a build
    # setting. An App Store upload always needs the production environment.
    aps = requested.get("aps-environment")
    if isinstance(aps, str) and ("$(" in aps or "${" in aps):
        requested = {**requested, "aps-environment": "production"}

    extra = signed.keys() - requested.keys() - AUTOMATIC
    missing = requested.keys() - signed.keys()
    # Compare plist types too. Python would otherwise accept the integer 1 for true.
    changed = {k for k in requested.keys() & signed.keys()
               if plistlib.dumps(expand(requested[k])) != plistlib.dumps(signed[k])}
    problems = [f"{label}: {', '.join(sorted(keys))}" for label, keys in
                [("unexpected", extra), ("missing", missing), ("changed", changed)] if keys]
    if problems:
        raise ValueError("signed iOS entitlements differ from the app's declarations: " + "; ".join(problems))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    prepare = commands.add_parser("prepare")
    prepare.add_argument("project", type=Path)
    prepare.add_argument("plist", type=Path)
    prepare.add_argument("--flavor", default="")
    check = commands.add_parser("verify")
    check.add_argument("ipa", type=Path)
    check.add_argument("plist", type=Path)
    check.add_argument("--app-id", required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        requested = requested_entitlements(args.project, args.flavor)
        args.plist.write_bytes(plistlib.dumps(requested))
        print(f"Prepared {len(requested)} requested iOS entitlements")
    else:
        verify(plistlib.loads(args.plist.read_bytes()), signed_entitlements(args.ipa, args.app_id), args.app_id)
        print("Verified the signed iOS entitlements against the pinned app")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, zipfile.BadZipFile, plistlib.InvalidFileException) as error:
        raise SystemExit(f"iOS signing check failed: {error}") from error
