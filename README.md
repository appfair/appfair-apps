# appfair-apps

The App Fair releases apps from this repository, and submits them to the App Store and Google
Play. Each app has a metadata file under `apps/`. A pull request that adds or changes one builds
the app and checks the build; an App Fair maintainer then approves the submission from that pull
request. Approval releases the version: the build is signed with the App Fair's keys, the signed
packages are attached to the app's own release, the pull request merges and the version is
recorded. The [catalog at appfair.net](https://appfair.net) lists it from that record, and the
[F-Droid repository](https://appfair.cloud/fdroid/repo), which is derived from the catalog,
offers its Android package. The same approval submits the build to each store the file names.
No store holds the release back: one that refuses a version, or reviews it for a week, is asked
again on its own. The app's source stays in its own repository.

```yaml
# apps/Faire-Games.yaml
token: Faire-Games
title: Fair Games
tag: v2.0.1
commit: 549bac3f78ce937146b56a7acecc35cb361175e3
distribution:
  ios-uikit:
    - apple-app-store
  android-material:
    - google-play-store
```

An App Fair app lives at `https://github.com/<token>/<token>`, so the token identifies both the
file and the repository. The pipeline checks out the commit, not the tag, so moving a tag after
review has no effect on what is built or published. `scripts/queue.py resolve --token Faire-Games
--tag v2.0.1` prints the `tag` and `commit` lines.

`distribution` lists the targets the app is built for and the stores each build is submitted
to. Every target is released, whatever is listed under it, and a target with an empty list
(`android-material: []`) is released and submitted to no store. `policy.yaml` declares the stores
the queue can submit to today (`apple-app-store`, `google-play-store`) and the ones it will grow
into (`altstore`, `samsung-galaxy-store`). The F-Droid repository is not among them: it offers
every released Android package, so there is nothing to submit to it.

Everything else about the app (its name, icon, version, permissions, store listing and
screenshots) comes from the app's repository at that commit.

## Alternative iOS marketplaces

For a new iOS submission, set the App Store Connect item ID in the pinned Day
manifest (`store.apple-app-id`). Enable App Fair and AltStore PAL with notifications
in App Store Connect. Submit the usual single `apps/<token>.yaml` change. The
registry generates [marketplace.yaml](marketplace.yaml) as part of recording successful
Apple uploads. Leave generated files out of submission PRs.

Both marketplaces default on for verified uploads. To opt out of PAL, include
`marketplace: {altstore: false}` in the submission. To disable both, use
`marketplace: {appfair: false}`. The submission's `distribution` fields still
control which packages are built and submitted to stores. A marketplace setting
alone cannot establish Apple enrollment or publish a package. App Fair's own
website installer has its own fixed identity check in `adp_publish.py` and no
catalog entry.

### Review and publication

1. Validation inspects the proposed IPA and reads the pinned Release signing
   declarations. The review comment reports differences in named capabilities,
   usage descriptions (including translations), embedded apps, extensions, URLs,
   device requirements and privacy manifests. The workflow artifact
   `marketplace-review-<token>/review.json` contains the proposed values.
2. The existing store approval covers this comparison. Before upload the signing
   job verifies the whole signature, team, every embedded executable's entitlement
   values and package metadata against the proposal. App Store Connect must return
   the same Apple ID for the resolved bundle. For an unsigned extension with
   capabilities, supply the matching declaration at
   `platform/ios/<extension>/<extension>.entitlements` in the app's source.
   Pre-signed extensions can supply their declarations through their signatures.
3. The signing job saves a scoped `marketplace-record-<token>` artifact.
   Only a successful Apple job can promote it. On each recording attempt the
   registry reads the current main branch, validates the token, tag and commit,
   and writes `state/marketplace/<token>/<version>-<build>.json` alongside
   `state/published.json` and the generated YAML. Older records remain available
   when a newer app version is still under review. Changes to an existing Apple ID, bundle ID
   or repository require separate
   identity review. A conflicting record for the same version and build is rejected.
4. After Apple notarizes a version, approve the existing `store` deployment in
   [adp.yml](.github/workflows/adp.yml). If its callback races the recording job,
   the publisher checks the registry on main every 30 seconds for up to ten
   minutes. A missing approval stops publication. Once the receipt is present,
   retry ingestion using the Apple package revision ID if necessary.

The publication callback queues one site rebuild for both the App Index and
[AltStore PAL source](https://appfair.net/altstore.json). A missing PAL processing
record (HTTP 404) triggers a [processing request](https://faq.altstore.io/developers/rest-api)
using only the parent ADP ID. An AltStore outage produces a warning and leaves the
App Fair publication intact. For preexisting packages or failed processing, check
the parent ID with AltStore before requesting processing. Manual App Fair ingestion
via `adp.yml` takes the **revision** ID instead.

### Verification and recovery

Run `python3 scripts/marketplace.py generate --check` from the repository root.
This checks reproducibility, collisions, and coverage of recorded Apple versions.
To regenerate after an approved policy or historical record correction, run
`python3 scripts/marketplace.py generate` and review the diff. The generator has
no Git operations. Keep history when removing an app so another submission
cannot take over its identity.

A retry using `ios submit` references the original uploaded build. It requires its
original record and never substitutes a new binary's digest. If Apple accepted
the binary before the job failed, recover the matching signed artifact from that
approved run, verify its commit, version and build in App Store Connect, and
review the record separately before retrying. Never infer permissions from the
latest source or add an empty entry to work around a missing record.

For the initial rollout, update the appfair.net reader first. It accepts both the
previous file and schema 2. The generated file groups permissions by
`version+build`. Details about the first records and the historical Games Fair
package are in [state/marketplace](state/marketplace/README.md).

## The three stages

Building a submitted app runs code its author wrote: `build.rs`, Gradle and Xcode build phases,
and whatever its dependencies do at build time. Checking the result and signing it require none of
that, so the pipeline splits into three stages along that boundary.

| stage | what it does | runs app code | holds secrets |
|---|---|---|---|
| **A, build** | checks the app out at the commit, lints it, packs it **unsigned** for each target | yes | no |
| **B, validate** | reads the packages: inventory and digests, permissions against the manifest, provenance against the commit, comparison against the app's own release, the App Fair module in the app's binaries, virus scan | no | no |
| **C, release** | signs the Android packages with the App Fair's keys, keeps them as a run artifact, and attaches them to the app's own release beside the maintainer's | no | yes |
| **merge** | merges the pull request and records the version, once it is released | no | no |
| **C, submit** | beside the release: signs the package for each store and uploads it there | no | yes |
| **stores** | adds to the record what each store did | no | no |

Stage A hands its packages to stage B, which opens them as archives. Stage C re-signs an archive,
with the key material named on the command line, so the submitted app's manifest cannot
influence which credentials are read. Its two halves wait for the same approval and then run
apart: the release does not ask a store, and the merge does not wait for one.

Stages B and C read the app's manifest, store copy and translations through a sparse checkout.
`policy.yaml` lists those paths. Source, build scripts and project files are left behind.

## What each stage checks

**Stage A** runs `day lint` before packing, so a green submission also means the project is a
well-formed Day project: ids resolve, strings are in the catalogue, and the store listing is
complete.

**Stage B** checks six things about the package:

- **Contents.** Every file, with its size and SHA-256, recorded in the run and kept as a report.
- **Identity.** The bundle id, version and build number from the package's manifest, against the
  app's `Day.toml` and, when it carries one, its App Fair flavor.
- **Permissions.** Every permission in the package, against the app's declared permissions mapped
  through day's catalogue, plus the baseline the framework adds.
- **Comparison with the app's own release.** The catalog's build against the packages the app's
  CI published from the same commit. Identity is normalized on both sides: package id, version
  and build, display name, URL scheme, bundle and executable names, and package-qualified
  authorities and permissions. Launcher icons, signing records and Android debug-symbol sidecars
  are excluded. Resource tables and iOS asset catalogs are decoded, so resources, permissions,
  components and DEX have to match. Where a flavor states another display name, day compiles it
  into the binary, and `policy.yaml: expected-differences` lists the paths that may differ for
  it. Any other difference blocks publication until a maintainer waives it, and the run prints
  both builds' tool versions (day, rustc, Xcode, NDK), each differing path, and for a property
  list the keys that disagree. Both sides build on the runner image `policy.yaml: runners` names,
  since another Xcode produces another `Info.plist`. Missing or ambiguous base assets, unreadable
  metadata and an identity that disagrees with the manifest fail. `compare.json` records every
  normalized, excluded and expected path.
- **The App Fair module.** The `day-piece-appfair` crate leaves the bytes
  `day-piece-appfair/<version>` in the compiled app, with a NUL after the version. The inspection
  reads them out of every `libdayapp.so` of an Android package and out of the main executable of
  an iOS one, and the audit refuses a binary without the marker or with a version below the
  minimum. `APPFAIR_MODULE_MINIMUM` in the lint states that minimum for both checks.
- **Safety.** ClamAV over every file, and the provenance and SBOM beside the package checked
  against the commit the submission pins. A build from a dirty checkout is refused.

**Stage C** signs with `day sign apply`, which re-signs a package without rebuilding it. The
release signs the `.apk` and the `.aab` with the App Fair's Android key and attaches them to the
app's release; an `.apk` that could not be signed fails it, since that is the package the App
Fair's own channels install. Each store's job requests what it needs (for the App Store, the
app's profile from Apple), signs, and uploads through the fastlane lanes `day store stage`
generates from the app's listing. The lanes ask Apple for review and Google for a production
rollout by default; `submit: false` under a channel uploads and stops.

Before signing, each store's job asks its store what it already holds: Play refuses a version code
twice, and the App Store refuses a version whose record carries a language without What's New or
screenshots. Both stop the run there, with the remedy named.

Each channel is then held to its own record. App Store Connect has to show the build uploaded,
attached to the version, and the version waiting for review; Google Play has to show the version
code in the production track as a completed or in-progress release. A lane that finished happily
while the store shows otherwise fails the job.

## What is recorded

A version is out when the App Fair has released it, so that is when the pull request merges and
`state/published.json` records the version. The catalog at appfair.net is built from this file,
and nothing in it waits for a store. The record's `tag` is the released version. `channels` names
the stores that have taken a version of the app and `tags` which version each has:

```json
"Games-Fair": {
  "tag": "v3.0.5",
  "channels": ["apple-app-store", "google-play-store"],
  "tags": { "apple-app-store": "v3.0.4", "google-play-store": "v3.0.5" }
}
```

Here v3.0.5 is released, the catalog lists it and its Android package can be installed, Google
Play has it, and the App Store still has v3.0.4. An app that no store has taken, or that names
no store, is on record with `"channels": []`.

The record also says what the release attached, as the release job noted it once the signed
package was on the app's release (`scripts/queue.py released`): the asset's name, the SHA-256
and size of the file that was signed, and its version code.

```json
"packages": {
  "android-material": {
    "asset": "games-fair-appfair-android-material-unsigned.apk",
    "sha256": "8bc8a2ac3fe65bba12659ea295b79a6468208ed0d0791d645285202570729929",
    "size": 88232541,
    "versionCode": 110
  }
}
```

The catalog reads the asset the record names instead of searching the release for a package it
can trust, and still lists it only when it carries the App Fair's signature. `"packages": {}` is
a version released with nothing attached, which `queue.py pending` lists. A record without
`packages` is one nothing was noted for: every record written before this was, and a release
whose job could not tell what its release carries. There the catalog searches the release, as
it did before.

When the record is on `main`, the same step tells the catalog's service
(`scripts/queue.py announce`, `POST https://api.appfair.cloud/v1/recorded` under the job's GitHub
OIDC token). The Worker queues the rebuild of appfair.net, checks for deployment after
30 minutes, and queues the F-Droid refresh when Pages reports success. An hourly comparison
of the record and deployed catalog catches missed announcements.

The `merge` job runs as soon as the release job has finished, and reads from the run's own jobs
whether the release succeeded (`scripts/queue.py outcome --part release`). The `stores` job runs
when every store has answered and adds what each did. A store that failed keeps the version it
had and is named in a comment on the pull request, with the command that asks it alone. A
release whose `.apk` could not be attached, because the app has not let the App Fair write to
its releases, is named there too: the version is listed without an Android package until it is.
When the release failed and no store took the build, nothing merges and the pull request stays
open with the failures on it.

```sh
python3 scripts/queue.py pending    # every release and store that is behind, and every release with nothing to install
gh workflow run publish.yml -f app=Games-Fair -f channel=apple-app-store   # one store, again
gh workflow run publish.yml -f app=Games-Fair -f stores=false              # the release alone
```

## The reviewer's comment

A submission that updates an app moves two lines: its `tag` and its `commit`. The checks turn that
into the range between the commit already published and the one proposed, and post it on the pull
request:

> ### Fair Games (`Faire-Games`)
>
> `v2.0.0` → `v2.0.1`
>
> - [The source changes between the two commits](#): 4 commit(s), 21 file(s), +62 −78
> - [Release notes for v2.0.1](#)
>
> Build and packaging files in that range:
>
> - `Cargo.toml`
> - `build.rs`
> - `.github/workflows/ci.yml`

`policy.yaml: review.highlight-paths` decides which paths are listed: what runs during a build,
what pulls in a dependency, and what sets the app's identity or permissions. A first submission
gets a link to the source at the commit instead, since there is nothing to compare against. When
the proposed commit is not a continuation of the published one, the comment says so, with how far
the two have diverged.

The comment is rewritten on each push, so the thread holds the current range rather than a
history of every force-push. `scripts/queue.py review --app <token> --offline` prints the same
text locally.

Posting it is a separate workflow (`comment.yml`). A pull request opened from a fork gets a
read-only token, so the run that writes the summary cannot post it; `comment.yml` runs afterwards
from the default branch, downloads the summary and comments. It checks out nothing from the
submission.

## Store status comments

When Apple or Google Play reports a new stage, the `store-status.yml` workflow adds
a comment on the merged submission PR. It runs every 15 minutes and can also be run
manually on `main`. The [status service](https://status.appfair.cloud/) checks the stores
every 15 minutes, so comments may lag by two polling intervals plus any Actions delay.
Only stages observed by the collector can appear.

The workflow reads structured transitions in the [Atom feed](https://status.appfair.cloud/feed.atom).
It finds the commit on the first-parent history of `main` that introduced that exact
tag in `apps/<token>.yaml` and requires a single matching merged PR. It skips ambiguous
matches. A newly added app uses the same workflow with no extra credentials.

The first run starts at the commit that added the workflow to `main`. Each subsequent
run checks back six hours before the last successful run, allowing time for a pending
merge and recovering from outages. A hidden event marker on each `github-actions[bot]`
comment prevents duplicates. A second review of the same version has its own event ID.
The workflow only needs the built-in job token with read access to contents and Actions,
and write access to pull requests. It has no access to the store environment.

For a read-only preview from a full checkout of `main`, run `python3 scripts/store_status.py`
with GitHub CLI authenticated. It previews the past day by default. Use
`--since 2027-01-01T00:00:00Z` to choose an earlier UTC time. A manual run on GitHub
posts pending updates under the same rules as the schedule.

## What each side supplies

**The maintainer** supplies a public Day project with a release tag, the canonical bundle id and a
build number above what the stores already have, a store listing, a release carrying the
walkthrough's `gallery.json` and `screenshots.tar.xz` (the shared workflow attaches both), and an
app that meets the
[inclusion criteria](https://appfair.org/docs/inclusion-criteria/). The base release used for the
comparison comes from the app's own CI, so its existing release workflow is enough and the App
Fair's own packages never have to be published. The maintainer also grants the catalog's account
the App Fair app install on their repository, which is how the signed packages reach that
release, and which is optional: without it they stay a run artifact (CONTRIBUTING.md, "Release
access"). The queue derives the base artifact name from the
unflavored manifest at the pinned commit, including Day's unsigned-IPA suffix. The tag names the
version being published, so `v2.0.2` publishes 2.0.2 on both stores; a flavor that states a
`version` of its own is rejected unless the tag agrees with it.

**The App Fair** supplies the developer accounts, the signing material, the review, and this
repository. Its secrets live in the publish workflow's `store` environment and are reachable only
from the signing job, so a pull request opened from a fork cannot get at them.

### Bundle ids

An app is published under the id its build resolves to. The queue reads that id from the app's
manifest, and from its `Day-appfair.toml` when it carries one; the store is asked about it before
signing, and the upload goes to its record. Every id starts with `org.appfair.app.`
([background](https://appfair.org/docs/building/#bundle-id)) and what follows is the app's own. A
new app conventionally takes `org.appfair.app.<token>`, or the same with hyphens as underscores
on Google Play. An app that arrived with records under another spelling keeps them.

`Day-appfair.toml` is a [Day build flavor](https://daybrite.dev/docs/flavors): it holds the ids
the catalog publishes under, so the maintainer's own builds keep the maintainer's id. The queue
builds, lints, validates and signs through that flavor whenever the file is there. It is named
after this repository, so a fork called `gamesfair-apps` builds each app's `gamesfair` flavor
with no edit.

A submission may pin the records it publishes to with `id:` and `android-id:`. Nothing requires
it; a pin catches an app that changes the id it builds under. Two submissions may not publish
under one id.

## Running the catalog's rules in an app's CI

[`appfair-lint`](.github/actions/appfair-lint) checks the licence texts, the licence notice in
every source file, the flavor manifest, and the App Fair module: its provider in the app's
settings and its crates.io release in the committed `Cargo.lock`. A pull request here runs it
against the submitted commit, and an app runs the same rules on every push:

```yaml
- uses: actions/checkout@v7
- uses: appfair/appfair-apps/.github/actions/appfair-lint@main
```

Each finding names the file, the line, what is wrong and the text that fixes it. The rules and
how to add one are in [the action's README](.github/actions/appfair-lint/README.md).

## Submitting

[CONTRIBUTING.md](CONTRIBUTING.md) documents every key in the file and every rule applied to it.
The short version:

1. If the app is new to the catalog, propose it in a
   [discussion](https://github.com/orgs/appfair/discussions) first.
2. Tag a release of the app. The tag names the version published, and the build number has to
   climb past what the stores already have.
3. Write the metadata file and open a pull request:

   ```sh
   scripts/queue.py add Faire-Games      # new app, from its latest release
   scripts/queue.py update Faire-Games   # existing app, moved to its latest release
   ```

   Each writes `apps/<token>.yaml` and validates it. Read the result before opening the pull
   request: the title comes from the app's store listing, and the store list covers every
   store the catalog submits to. Remove one to stay off it.
4. Watch the checks. When they are green, an App Fair maintainer approves the submission in the
   run itself, and the stages that hold the keys run from your pull request. The pull request
   merges when the version is released, a few minutes after the approval, so an open pull
   request means the version has not gone out yet. The stores answer afterwards, and one that
   refused the build is named in a comment on the pull request.

## Running the checks locally

The checks are in one script and need Python and PyYAML.

```sh
python3 scripts/queue.py validate --all         # every submission against policy.yaml
python3 scripts/queue.py selftest               # the rules against their own cases
python3 -m unittest discover -s scripts -p 'test_*.py'
python3 scripts/queue.py wiring                 # every workflow against the actions it calls
python3 scripts/queue.py plan --app Faire-Games # what the workflows would build
python3 scripts/queue.py review --app Faire-Games --offline   # the reviewer's comment
python3 scripts/queue.py resolve --token Faire-Games --tag v2.0.1
python3 scripts/queue.py pending                # the releases and stores behind their submission
python3 scripts/queue.py add Faire-Games
python3 scripts/queue.py update Faire-Games
```

The validation steps also run against a package you already have:

```sh
python3 scripts/queue.py inspect --package fair-games-android-material.aab \
  --sibling fair-games-android-material.apk --out report.json
python3 scripts/queue.py compare --ours fair-games-android-material.aab \
  --theirs release/day-games-android-material.aab \
  --metadata metadata.json --reference-metadata base-metadata.json --target android-material
python3 scripts/queue.py audit --app Faire-Games --report report.json \
  --metadata metadata.json --target android-material --sidecars . --expect-commit <sha>
```

`metadata.json` is `day --flavor appfair metadata --json` for an app that carries
`Day-appfair.toml` and plain `day metadata --json` for one that does not; `base-metadata.json` is
always the unflavored read. Both come from a checkout of the app's manifest paths.

## Repository secrets

The publish workflow reads these from the `store` environment. A missing secret stops the upload
that needs it, and the run reports which one was missing.

| secret | what it is |
|---|---|
| `DAY_APPLE_CERT_P12`, `DAY_APPLE_CERT_PASSWORD` | the iOS distribution certificate stage C signs with |
| `DAY_APPLE_IDENTITY` | the name on that certificate, such as `iPhone Distribution: The App Fair Project Inc (25KG25YA3R)`. `codesign` matches it as a prefix, and Apple has issued both `iPhone Distribution` and `Apple Distribution` certificates |
| `DAY_APPLE_TEAM` | the Apple Developer team id used for the provisioning profile |
| `DAY_ASC_KEY_ID`, `DAY_ASC_ISSUER`, `DAY_ASC_KEY_B64` | the App Store Connect API key for uploads and listings |
| `DAY_ANDROID_KEYSTORE_B64`, `DAY_ANDROID_KEY_ALIAS`, `DAY_KS_PASS`, `DAY_KEY_PASS` | the Play upload keystore |
| `DAY_PLAY_JSON_KEY` | the Google Play service-account key for `supply` |

Apple issues a provisioning profile per bundle id, and this repository requests one during the
run: `fastlane sigh` asks for a profile for the app being published, against the certificate that
signs it. No profile is stored or renewed here. An app that needs a particular profile names the
secret holding it in its `apple-app-store: profile-secret` setting.

The Play upload key must be the key registered for the existing listing. Play rejects an upload
signed with a different key.

Two older secrets carry several fields at once and the queue accepts them: `KEYSTORE_PROPERTIES`
(base64 Java properties) holds the keystore alias and both passwords, `APPLE_APPSTORE_APIKEY`
(base64 fastlane key file) the App Store Connect id, issuer and key. An explicit `DAY_*` secret
wins over the bundle that duplicates it. Decoding happens only in the signing job, into files
under `RUNNER_TEMP`, and values parsed out of a secret are masked before use.

## Setting the repository up

These settings live in the repository rather than in a file:

- **Actions policy.** The stages call composite actions from `daybrite/actions` for the toolchain
  and the day CLI. Under *Settings → Actions → General*, "Allow actions and reusable workflows"
  must admit `daybrite/*`.
- **The App Fair GitHub App**, owned by this organization, with `Contents: Read and write` and
  no webhook. Its numeric id goes in `policy.yaml` (`release-upload.app-id`) and its private key
  in the `store` environment as `APPFAIR_APP_PRIVATE_KEY`, beside the signing material, since it
  mints write tokens on other people's repositories. Each app's maintainer installs it on their repository, and the
  publishing run mints a one-hour token for that repository alone.
- **A `store` environment with required reviewers.** The release job and the stores' jobs name
  it, which keeps the signing and store secrets off the repository and is where a submission is
  approved: the run waits until one of those reviewers releases it. The jobs wait at once, so
  that is one approval. Leave its deployment branches unrestricted, since the run that waits is
  a pull request's.
- **Branch protection on `main`** is optional here, since merging publishes nothing. When it is
  on, the `merge` and `stores` jobs have to be able to merge and to push
  `state/published.json`, so let the Actions bot bypass the rule or drop the jobs.
- **An `allow-mismatch` label**, named in `policy.yaml`. A maintainer applies it to a pull request
  whose comparison cannot pass for a known reason.
- **Write access for workflows.** Under *Settings → Actions → General*, "Workflow permissions"
  must let the `GITHUB_TOKEN` write, so `comment.yml` can post the summary. A `workflow_run`
  workflow runs from the default branch, so the comment appears once `comment.yml` is on `main`.

`workflow_dispatch` on the publish workflow publishes any app again by token, without a new
commit: to one store alone with its `channel` input, after a store-side failure, or the release
alone with `stores=false`.

## Layout

```text
apps/<token>.yaml                one metadata file per app
policy.yaml                      stores, submission rules, and stage B's settings
schema/app.schema.json           the same shape, for editors
scripts/queue.py                 add, update, validate, plan, review, verify, inspect, compare,
                                 audit, authorize, wiring, outcome, record, attached, pending,
                                 resolve, selftest
scripts/signing_inputs.py        credential normalization for the signing stage
scripts/ios_entitlements.py      iOS entitlement selection and verification before upload
scripts/release_upload.py        the signed packages, attached to the app's own release
scripts/package_compare.py       the package comparison stage B runs
state/published.json             what has been released, the package attached to it and which
                                 stores have it, written by the pull request and publish workflows
.github/actions/build-app        stage A
.github/actions/validate-package stage B
.github/actions/sign-submit      stage C for a store (daybrite/actions' sign-package +
                                 store-upload, wrapped)
.github/actions/record           merges the pull request, writes state/published.json and
                                 tells the catalog
.github/workflows/               checks, pr and publish (A + B + C + the record), release and
                                 submit (stage C's two halves, called by both), comment (the
                                 reviewer's summary), adp (the iOS marketplace's packages)
```

## Release dependency policy

Tagged App Fair releases use external Rust dependencies from crates.io and a checked-in
`Cargo.lock`. First-party crates within this repository remain workspace/path dependencies.
The tag workflow selects `day-deps: release`: it checks the lock with `cargo metadata --locked`,
rejects Git/local source overrides, preserves every resolved version, and installs the published
Day CLI matching the locked framework. It never updates or regenerates a release lock.
Development/main and scheduled compatibility builds may resolve different versions.

Prepare the release lock in a clean checkout without machine-local `.cargo` patches, run the
app's tests against that crates.io graph, and include the validated lock in the release commit
before tagging. Missing published dependencies must be released first; a Git fallback is not
permitted. After local patched development, regenerate/validate the crates.io lock in isolation
so the release does not inherit machine-local sources. App Fair submission rebuilds use the
same pinned lock and CLI. Committing or pushing still requires the maintainer's permission.
