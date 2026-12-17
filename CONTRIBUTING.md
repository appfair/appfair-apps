# Submitting an app

A submission is one file, `apps/<token>.yaml`. Adding it publishes an app; changing its `tag` and
`commit` publishes a new version. This page documents that file and the rules applied to it.

## Before a first submission

Open a [discussion](https://github.com/orgs/appfair/discussions) describing the app, who maintains
it, and how it meets the [inclusion criteria](https://appfair.org/docs/inclusion-criteria/). The
App Fair is the publisher of record for the catalog, so a first submission starts there. Updates
go straight to a pull request.

## What the app needs

An app is published under the id its build resolves to, read from its own manifest and from its
`Day-appfair.toml` when it carries one. Every such id starts with `org.appfair.app.`; what follows
is the app's own business. `org.appfair.app.<token>` is the convention a new app follows, where
the token is the app's GitHub organization and repository name, and an app that arrived with store
records under another spelling keeps them. Two apps may not publish under one id.

The App Fair's identity lives in a [build flavor](https://daybrite.dev/docs/flavors), a
`Day-appfair.toml` beside `Day.toml`, so the maintainer's own builds keep the maintainer's id. An
app that states the App Fair id in `Day.toml` needs no flavor, and the queue builds it as it
stands.

The flavor is named after this repository, so a submission does not choose the name. A fork
called `gamesfair-apps` would build each app's `gamesfair` flavor with no other change.

```toml
# Day-appfair.toml, for an app that keeps its own identity in Day.toml
store = "store-appfair"
resources = "resource-appfair"   # optional: the icon the catalog build ships

[app]
id = "org.appfair.app.Faire-Games"
title = "Fair Games"
build = 36          # the store's build counter, past what the stores already have
artifact = "fair-games"
targets = ["ios-uikit", "android-material"]

[app.android]
id = "org.appfair.app.Faire_Games"   # Java package segments take no hyphen

[signing.ios]
team = "${DAY_APPLE_TEAM}"
key-id = "${DAY_ASC_KEY_ID}"
issuer = "${DAY_ASC_ISSUER}"
key-path = "${DAY_ASC_KEY}"

[signing.android]
keystore = "${DAY_ANDROID_KEYSTORE}"
key-alias = "${DAY_ANDROID_KEY_ALIAS}"
store-pass = "${DAY_KS_PASS}"
key-pass = "${DAY_KEY_PASS}"
```

The signing tables hold environment references, filled on the queue's runners from the App Fair's
secrets, so nothing secret is committed to the app.

The app builds in the App Fair module, the `day-piece-appfair` crate, which adds an App Fair
group to its settings. It takes one dependency in `Cargo.toml` and one call on the `Preferences`
builder where the app declares its settings:

```toml
[dependencies]
day-piece-appfair = "0.*"
```

```rust
Preferences::new()
    .about(about)
    .group(general)
    .provider(&day_piece_appfair::APP_FAIR)
    .install();
```

The lint checks both. It also checks that the committed `Cargo.lock` locks the crate as crates.io
published it, so a lock written against a local checkout fails. The validation stage looks for
the crate's marker in the built package.
[The action's README](.github/actions/appfair-lint/README.md#the-app-fair-module) lists what each
check accepts.

The store listing (name, description, keywords, screenshots, release notes, icon) is the app's
`store-appfair/` directory and its `resource-appfair/` overlay, or plain `store/` and `resource/`
for an app with no flavor. The queue reads them at the submitted commit and modifies nothing.

The tag names the version. `v2.0.2` publishes 2.0.2, so a flavor takes the source version and
states no `version` of its own; a flavor that does is accepted only when the tag agrees with it.

The `build` is the store's counter rather than the source's, because the store counts builds per
app and the App Fair's record has a history the source repository does not. Raise it before
cutting the tag: both stores order releases by the version and the build, and reject anything that
repeats or lowers them.

The tag also needs a release carrying the packages the app's own CI built: an `.aab` for Android,
an `.ipa` for iOS. These are the **base app's** packages, so the app's existing release workflow
is enough and the App Fair's own packages never have to be published. The comparison covers
resources, components and DEX while normalizing identities and launcher icons and allowing the
app's own binary to differ, and the submitted package's id, version, permissions and provenance
are checked against the manifest it was built from.

An app built with the shared Day workflow already publishes the base packages.

## The listing's screenshots

A walkthrough captures far more screens than a store listing shows. Which captures each
listing shows is declared in the app's `store/storefront.toml` (or `storefront.yaml`, the same tree in YAML),
apart from the walkthrough, naming its
`screenshot:` steps per store and device kind (the
[store listings](https://daybrite.dev/docs/store#screenshots) doc has the whole shape):

```toml
[storefront.ios-uikit.apple-app-store.screenshots]
iphone = ["home", "puzzle"]
ipad = ["home", { name = "puzzle", theme = "dark" }]

[storefront.android-material.google-play-store.screenshots]
default = ["home", "puzzle"]            # every device kind: phone and tablet alike
```

Each list applies to every locale the walkthrough captured. The app's CI attaches
the captures to the release as `screenshots.tar.xz`, with their positions in `gallery.json` beside
it. The verify stage fetches both once, holds the marked captures to the stores' rules, cuts
them out of the verified tree (`day screenshot unpack`, then `queue.py listing`) and
keeps them as the run's `listing-<token>` artifact; the review comment shows that set and links
the artifact, and the signing stage places the same files in the fastlane tree for every locale
the store knows, without fetching anything again. Nothing is read from the app's website
except, for the review, published screenshot previews. Website previews
are labeled as potentially different from the submitted files; the listing artifact is authoritative. The catalog takes the light theme
(`policy.yaml`, `screenshots.theme`).

What the checks require, per channel the submission names:

| store | device | what it takes |
|---|---|---|
| App Store | iPhone, iPad | one of Apple's exact sizes per device; the CI profiles `iPhone * Pro Max` and `iPad Pro 13-inch` produce them (1320×2868, 2752×2064) |
| Google Play | phone | 1080 to 7680 px a side, the long side at most 2.3× the short, as Play's API enforces (its help page says 320 px and 2:1); any 1080-wide phone profile clears it |
| Google Play | tablet | the same range; optional. The shared workflow's default `medium_tablet` is captured halved (1280×800) and refused; `Nexus 7 2013` with `density=240` captures 1920×1200 |

Every locale the gallery carries needs at least one screenshot on each required device, or
App Store Connect refuses the version for that language, and no more than the store's ceiling
(10 for Apple, 8 for Google). A failure names the screenshot, its size, and the profile to
capture on.

A submission can leave the stores' screenshots alone: `screenshots: false` in its file skips
the marks check, the review says so instead of showing captures, and the signing stage stages
the listing without them. The `publish` workflow's `screenshots` input does the same for one
manual run.

## Release access

The App Fair attaches the packages it signed to that same release, beside the ones the
maintainer published. They carry the build flavor in their names, so nothing of the app's is
replaced:

```
games-fair-android-material.apk            the maintainer's, unsigned by the App Fair
games-fair-appfair-android-material.apk    the App Fair's, signed with the catalog's key
games-fair-appfair-android-material.aab    the bundle Google Play received
games-fair-appfair-ios-uikit.ipa           the archive App Store Connect received
```

It takes write access to the app's repository, which you grant by installing the **App Fair**
GitHub App on it: <https://github.com/apps/app-fair-publisher> → Install → this repository. It asks for
`Contents: Read and write` and nothing else, it appears in your Settings → GitHub Apps with a
Revoke button, and it is not a collaborator: it cannot open issues, review pull requests or touch
anything but the repository's contents.

Each publishing run signs as the app and asks GitHub for a token limited to your repository
alone, for one hour. Nothing long-lived is held anywhere on your side or ours. Assets it attaches
are uploaded by `app-fair-publisher[bot]`, which is also how the queue recognizes its own: an
asset already on the release from anyone else is left alone and reported, never replaced.

If your `Day-<flavor>.toml` sets `artifact`, give it a name of its own. A flavor that reuses the
app's own artifact name produces packages the release already has, and the queue will refuse
them rather than overwrite yours. Leaving `artifact` unset appends the flavor's name, which
never collides.

Installing it also matters for a staged release: the same access marks your pre-release as the
latest release once the catalog has published it. Without the install, a pre-release stays one
and `releases/latest` keeps answering with the version before it.

Granting it is what puts your app's Android package in the App Fair's own channels. The catalog
at appfair.net offers the signed `.apk` on your release for installation, and the [F-Droid
repository](https://appfair.cloud/fdroid/repo), which is derived from the catalog, serves it.
Without the install the version is still built, signed, released, listed in the catalog and
submitted to the stores, but the catalog has no package to offer and the F-Droid repository
leaves the app out; the pull request says so. The packages are left as the
`release-assets-<token>-<tag>` artifact on the run, to attach by hand. That artifact is written
on every run, whether or not the upload followed.

The upload replaces only assets that account uploaded. An asset published by anyone else keeps
its place, and the run says so and carries on.

### GitHub release timing

Use `release-mode: publish` in the app’s Day workflow to publish as soon as the tag build uploads
its assets. The registry also supports staged pre-releases. Its release job promotes those after
attaching the signed Android packages, or after checking the existing release assets when there
is no Android target. Store uploads and marketplace callbacks never change which release is
latest. Set `promote-prerelease: false` in `policy.yaml` to disable registry promotion.

## The file

```yaml
token: Faire-Games                                 # required
title: Fair Games                                  # required
tag: v2.0.1                                        # required
commit: 549bac3f78ce937146b56a7acecc35cb361175e3   # required
summary: Classic puzzle and arcade games, offline. # optional
id: org.appfair.app.Faire-Games                    # optional, pins the record published to
android-id: org.appfair.app.Faire_Games            # optional, the same pin for Google Play

distribution:                                      # required
  ios-uikit:
    - apple-app-store
  android-material:
    - google-play-store

apple-app-store:                                   # optional, per channel
  profile-secret: IOS_PROFILE_FAIRE_GAMES_B64
  submit: false
```

`scripts/queue.py add <token>` writes this file from the app's latest release, or from its
highest tag when GitHub reports no release. It takes the title from the app's store listing and
lists every store the catalog submits to. `scripts/queue.py update <token>` moves an existing
submission to the latest release, rewriting the `tag` and `commit` lines and leaving the rest of
the file alone. Both take `--tag` for a particular release, and both stop after writing and
validating the file. They read the app's tags over the network and touch nothing else.

Each submission pull request may change only one app's submission file. The first check rejects
PRs that change multiple files under `apps/` and posts a comment listing them, before any app
jobs start. Keep the intended app's changes and restore the other submission files to their
base-branch contents; propose those updates in separate PRs. The check covers the entire PR
diff, including additions and deletions, regardless of the PR title.

To edit the file by hand, `scripts/queue.py resolve --token Faire-Games --tag v2.0.1` prints the
two lines.

| key | what it is |
|---|---|
| `token` | The app's GitHub organization and repository name, the name of this file, and the last segment of its bundle id. The app lives at `https://github.com/<token>/<token>`. It holds for the life of the app. |
| `title` | The name on the home screen and in the store, up to 30 characters. Unique in this catalog, and distinct from well-known apps elsewhere. |
| `tag` | The released tag, `vX.Y.Z`. It names the version published, so the app at that commit has to build `X.Y.Z`. The release assets hang off it. |
| `commit` | What that tag points at, in full and in lower case. Every stage checks this out. |
| `summary` | One line for people reading the catalog. The store listing is the app's own. |
| `id` | Pins the bundle id this app publishes under. Optional: the queue reads the id from the build either way, and any id the stores accept inside `org.appfair.app.` is allowed. Stating it means a build that changes the record it publishes to is caught by the checks. No two apps may publish under one id. |
| `android-id` | The same pin for Google Play, when the package name is not the bundle id with hyphens as underscores. |
| `distribution` | The channels for each target. Each target is built once; each channel under it is a submission. |
| `<channel>` | Settings for one channel, named after it, for a channel this app distributes to. |

The build flavor is set by the catalog and cannot be named in a submission. An app that carries
no `Day-appfair.toml` is built as it stands.

### Why a commit and a tag

Tags can be moved. If a submission were reviewed at one commit and published from another, the
review would count for nothing, so the build, the validation and the signing all check out the
pinned commit.

The tag remains because release assets hang off it and because it names the version. When the tag
no longer points at the pinned commit, the checks report it, and the submission is either updated
or taken up with the maintainer.

### The release, and the stores

Every submission is released, whatever `distribution` lists under its targets. Once a maintainer
approves it, the Android packages are signed and attached to your release, the pull request
merges and the version is recorded. The catalog at appfair.net lists the version from that
record, and the F-Droid repository offers the signed `.apk`. None of this asks a store, and none
of it waits for one.

`distribution` then says which stores each build is also submitted to. `policy.yaml` declares
them. Today:

| channel | target | what it does | settings |
|---|---|---|---|
| `apple-app-store` | `ios-uikit` | submits the build for App Review | `submit`, `profile-secret` |
| `google-play-store` | `android-material` | submits the build to the production track | `submit` |
| `altstore`, `samsung-galaxy-store` | | declared but not yet implemented; a submission naming one is rejected with that message | |

A target can list no store: `android-material: []` is built, released and submitted nowhere. The
F-Droid repository is not in the table because there is nothing to submit to it. It offers every
released Android package.

An approved submission asks Apple to review the build and Google to review and roll it out to
production, with no setting to say so. Releasing on the App Store stays manual, since an approved
version waits for the Release button; Google's rollout starts when review passes.

`submit: false` under a channel uploads and stops: the App Store version sits in Prepare for
Submission with no build attached, and Play holds the bundle in the internal track as a draft.

Before anything is signed, the queue asks each store what it holds and stops when a release
cannot land. A Play version code is used for good, so a repeated `build` is refused before the
upload, and an App Store version is refused while a language on the record lacks its What's New
or its screenshots. Every language the record carries needs both, so either the app's listing
covers them or the record drops them.

After each lane runs, the queue asks the store what happened and fails the job when the answer
disagrees: App Store Connect has to show the build uploaded, attached to the version, and the
version in a reviewing state; Google Play has to show the version code in the production track as
a completed or in-progress release.

`profile-secret` names a repository secret holding an App Store provisioning profile, for an app
that needs a particular one. Otherwise the run requests a profile from Apple for the app it is
publishing, against the certificate that will sign it.

For iOS the queue reads the requested entitlements from the pinned commit. A
`[signing.ios]` `entitlements` path in the selected Day flavor takes precedence over
the base `Day.toml`. Otherwise the queue reads `CODE_SIGN_ENTITLEMENTS` for a Release
device build from `platform/ios/DayApp.xcconfig`. Keep the plist in the repository
as a regular `.entitlements` file or a `.plist` under `platform/ios/`. Use a literal
project-relative path in the manifest for projects with custom Xcode variables.

The queue passes an explicit empty dictionary for apps with no declared capabilities.
Before uploading, it checks the main executable's signature against the requested keys
and values, allowing the identity and distribution fields that Day adds. A missing
capability, an extra one such as Game Center, or a broadened keychain group stops the
submission. Check both the app's declaration and the profile if that happens.

Adding a channel means an entry in `policy.yaml`, a property in `schema/app.schema.json`, and an
arm in `.github/actions/sign-submit` (which signs and uploads through daybrite/actions'
`sign-package` and `store-upload`, the same actions the shared Day workflow releases with). The
selftest checks that the first two agree.

Unknown keys are errors: the file is strict so that a misspelled key cannot silently do nothing.
`policy.yaml` holds the patterns and lists that the checks apply, and editing it changes what the
catalog accepts.

The `# yaml-language-server: $schema=` line at the top of each submission points editors at
`schema/app.schema.json` for completion and validation.

This repository keeps no maintainer list. The checks ask GitHub instead: a pull request from
someone with write access to the app's repository, or a public member of its organization, passes
without comment, and anything else leaves a warning for the reviewer. A list kept here would go
out of date as soon as an app changed hands.

## License and dependency review

For each new app or update, publish the app’s source under **GPL-2.0-or-later**. Include the complete
[GPL version 2 text](.github/actions/appfair-lint/reference/LICENSE.txt) as `LICENSE.txt`.
The app’s license declaration must grant recipients the choice of version 2 or any later version.

Every direct and transitive dependency must have public source under a license that meets the
[Debian Free Software Guidelines (DFSG)](https://www.debian.org/social_contract.html#guidelines)
and permits distribution with the app through the requested channels. Preserve third-party
licenses, exceptions and notices.

For each release, review the full dependency tree, including native libraries, SDKs, plugins and
copied code. Binary dependencies such as Maven JARs are permitted only if their released binaries
can provably be reproduced by building the available source. Supply exact source revisions, build
instructions and environment, and verification evidence for the binaries used. A source archive,
package repository listing or app rebuild using the same prebuilt dependencies is not proof.

Lint checks the app’s license declaration, the license text and source notices.
Reviewers verify the rights granted, dependency coverage, DFSG compliance, license compatibility
and binary reproducibility. See the [inclusion criteria](https://appfair.org/docs/inclusion-criteria/#license-and-dependencies).

## What the checks do

A pull request runs every stage of a submission. The first seven run on every push to it; the
eighth waits for an App Fair maintainer.

1. **The rules against themselves** (`scripts/queue.py selftest`), so a change to the checks is
   checked too.
2. **The file**: the shape above, the tag pattern, the channels and their targets, and the
   uniqueness of the title and of the ids across the catalog.
3. **The app's repository** (`appfair-lint`). The app declares GPL-2.0-or-later and includes
   the GPL version 2 text for its code. All app-owned non-code resources, including translations, data, audio, and artwork use
   [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Put the SPDX notice in source art, generated SVGs and Fluent files. Keep credits beside
   binary assets and formats without comments. Preserve third-party notices.
   Every Rust source names its license, and
   `Day-appfair.toml` carries the identity the catalog publishes. `day-piece-appfair` is a
   crates.io dependency, the committed `Cargo.lock` locks its crates.io release, and the settings
   builder is given its provider. Run it yourself with
   `uses: appfair/appfair-apps/.github/actions/appfair-lint@main`, and nothing here is a surprise.
4. **The app against the file**: the pinned commit's manifest, read through a sparse checkout that
   excludes the source. `day metadata --json` must report the version the tag names and the
   targets the file asks for, the tag must still point at the pinned commit, and the id it builds
   has to match an `id` pin when the file states one. The release the tag names has to carry
   `gallery.json` and `screenshots.tar.xz`, the screenshot index and captures the shared Day
   workflow attaches; the listing's screenshots are checked against each store's sizes (see
   below), unpacked with `day screenshot unpack` (which verifies `SHA256SUMS` and restores
   compact PNGs with an updated index), selected for the listing without further PNG checksum validation, and kept as this run's
   `listing-<token>` artifact for the two stages that follow.
5. **The reviewer's comment**: for an update, the range between the commit already published and
   the one this pull request proposes, with the number of commits and files, the build and
   packaging files inside it, and a link to read it on GitHub. A first submission gets a link to
   the source at its commit. Below that, the listing's screenshots from the `listing-<token>`
   artifact the previous step kept, one folded block per store, device and language, in listing
   order, with a link to that artifact, which holds every file the stores will receive. A
   comment can only show an image by address, so it looks in the app site's release, prerelease
   and development gallery indexes, matching paths across channel prefixes without validating
   PNG checksums. Images are labeled as website previews that may differ from the submitted
   release. A capture absent
   from all published indexes is named instead; the artifact is the authority either way. When the whole set would not fit in
   one comment, other languages keep their block and link to the gallery page instead. The
   comment is posted once every submission is verified, before the approval, and rewritten on
   every push.
6. **The build** (stage A): `day lint`, then `day pack --no-sign` for each target. This is the only
   stage that runs code from the app, and it holds no credentials, so a pull request cannot
   publish anything or reach a key.
7. **The validation** (stage B), on a runner that never saw the app's source:

   | check | what fails it |
   |---|---|
   | inventory | nothing; it records every file with its digest |
   | identity | a bundle id, version or build number that disagrees with the manifest |
   | permissions | a permission the app never declared |
   | comparison | content differing from the app's own release of the same commit, beyond the app's own binary |
   | provenance | a missing SBOM, a commit other than the pinned one, or a build from a dirty checkout |
   | App Fair module | a `libdayapp.so` or an iOS executable without the `day-piece-appfair/<version>` marker, or with a version below the minimum |
   | scan | ClamAV finding something |

8. **The release and the submission** (stage C), behind the `store` environment's reviewers: an
   App Fair maintainer approves both at once in the run, and only then is anything signed with
   the catalog's keys. The release signs the Android packages and attaches them to the app's own
   release. Beside it, each store's job signs its package and uploads it, asking the store what
   it holds before the upload and what happened after it.

When the release is done, the pull request is merged and the version is recorded in
`state/published.json`. That takes a few minutes from the approval and does not wait for a store.
A pull request that is still open is a version that has not gone out. What each store did is
added to the record when it has answered. A store that refused the build is named in a comment
on the pull request and keeps the version it had; a maintainer of this repository asks it again
once the cause is fixed (`scripts/queue.py pending` lists what is behind). The release is not
affected by it.

A red check is a submission that cannot go out; the annotation names the file and line to
change.

### When the comparison differs

The App Fair publishes the build it made, checked against the release the app's CI published from
the same commit. Identity is normalized on both sides. Where a flavor states another display
name, day compiles that name into the binary, so `policy.yaml: expected-differences` lists the
paths that may differ for it and the run reports them as expected.

Any other difference means one of the two builds is not reproducible from that source: a timestamp
baked into an asset, a dependency resolved differently, a different toolchain version. The run's
summary names each differing file, what differs inside it, and how the two builds' tools compare,
so a difference that comes from the toolchain reads as one.

Either fix the cause and tag again, or, once a maintainer of this repository understands and
accepts the difference, apply the `allow-mismatch` label and re-run. The label is recorded in the
run, so a waived comparison stays visible afterwards.

## What approval does

An App Fair maintainer approves the submission in the pull request's own run, which is how the
`store` environment's reviewers work: the run reaches stage C and waits for one of them.

- **Stage C** signs the package stage A built using `day sign apply`, which re-signs the archive
  without rebuilding it, and uploads it through the fastlane lanes `day store stage` generates
  from the app's listing. The key material is named on the command line from this repository's
  secrets, so the app's own `[signing]` tables are not read.
- **The attachment** happens in the same job: the signed packages go on the app's own release
  beside the maintainer's, and a staged pre-release becomes the latest release. One approval
  covers every store the app publishes to.
- **The merge** closes the pull request, and **the record** is written to `state/published.json`:
  what was published, from which tag, with which package, to which channels, by which run.

Nothing publishes on a merge. The pull request is merged because a store took the build, so an
open pull request is a version that has not gone out and a closed one is a version that has, to
the channels its record names.

The stores take it from there: Apple's review, Google's rollout. A rejection goes to the app's
maintainer, who fixes it in their repository, tags again, and opens a new pull request here.

To publish an app again without changing its file, after a store-side failure or a transient
upload error, a maintainer runs the `publish` workflow manually with the app token. That path
runs the same stage C behind the same reviewers.

## Updating an app

Run `scripts/queue.py update <token>`. By hand it is two lines:

```diff
-tag: v1.9.0
-commit: 026ae1d62a8c49b1b0793aed8b5a2a0064ba95b6
+tag: v1.9.1
+commit: 8b03beeedf19b241954b31678ac8e3fbc816dcc7
```

`scripts/queue.py resolve --token <token> --tag <tag>` prints both lines for a particular tag.

Everything else follows from the app's repository at the new commit. An app that changes its title
changes this file too, since the uniqueness rule applies to the displayed title.

The checks comment on the pull request with the range between the two commits, so the reviewer
reads the source changes going into the release. Release notes on the tag are the other half of
that: a release with no notes leaves the reviewer reading commits.

## When something fails

| where | what to do |
|---|---|
| the file's checks | read the annotation, fix the file, push to the same branch |
| the app's checks | the app and the submission disagree, usually about a version that is not the one the tag names, a tag that has moved off the pinned commit, or an `id` pin the build no longer matches. Fix it in the app, tag again, and update `tag` and `commit` here |
| the build | the app does not build at that commit on that target. Fix it in the app's repository |
| identity or permissions | the package and the manifest disagree; both come from the app, so the fix is there |
| the comparison | reproduce the difference, or have a maintainer waive it with the label |
| the App Fair module | the package was built without `day-piece-appfair`, or with a release older than the minimum. Add or update the dependency in the app (the `appfair-module` lint rule names each step), tag again, and update `tag` and `commit` here |
| the scan | a maintainer will contact you; nothing is published after a scan finds something |
| the upload | open a [publication problem](https://github.com/appfair/appfair-apps/issues/new?template=publication-problem.yml) with the run link |
| the store check before signing | the release cannot land as it stands: Play already has this version code (raise `build` in the manifest and tag again), or the App Store record carries a language the listing does not |
| the confirmation | the lane finished but the store does not show the submission. A binary already uploaded cannot be sent again under the same build number, so a maintainer finishes it by running the publish workflow with `channel: apple-app-store` and `lane: ios submit` |

## Running the checks yourself

```sh
python3 scripts/queue.py add Faire-Games          # or `update Faire-Games`
python3 scripts/queue.py validate apps/Faire-Games.yaml
python3 scripts/queue.py review --app Faire-Games --offline
python3 scripts/queue.py selftest
python3 scripts/queue.py wiring
```

These need Python and PyYAML. `inspect`, `compare` and `audit` run against a package you already
have; the README lists those commands, which are the ones the workflows call.
