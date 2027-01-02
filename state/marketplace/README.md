# Marketplace package records

These JSON files are the inputs to `scripts/marketplace.py generate`.
Each signed record identifies the pinned app commit, App Store Connect item,
bundle, version, build and SHA-256 of the submitted IPA. Each component keeps
the declared entitlements and the verified non-automatic signature values,
usage descriptions by language, URL schemes and platform requirements. The
privacy manifests are recorded for review. Signing keys, provisioning profiles
and credentials do not belong here.

The initial migration used seven `*-appfair-ios-uikit.ipa` assets from the
corresponding app releases, uploaded by `app-fair-publisher[bot]`. Their GitHub
asset digests, macOS code signatures, signing team and resolved Day metadata at
the reviewed commits were checked locally. This included the five current
registry releases plus Fleet Reader 0.4.2 (22) and Stanza Redux 2.2.16 (51).

Games Fair 3.0.5 (111) predates the standalone Publisher IPA archive. Its
historical record preserves the existing empty permission lists from the
deployed PAL source for Apple package 896414119 only. Its encrypted variant
was not inspected. This entry cannot be used for a different build or package.
Future builds require the signed inspection like any other app.

SPDX-FileCopyrightText: 2027 The App Fair Project and contributing app authors
SPDX-License-Identifier: CC-BY-SA-4.0

Original App Fair metadata and translations use CC-BY-SA-4.0. App-supplied
descriptions, translations and other publisher data retain their original
licenses and attribution in the corresponding app repository at the recorded
commit. The repository for each token is listed in the generated registry.
