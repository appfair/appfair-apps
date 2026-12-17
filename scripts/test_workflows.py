"""The shape of the publishing flow: what each workflow may do, and when.

A submission goes out from its own pull request, behind the `store` environment's reviewers. The
release is the publication: the pull request merges and the version is recorded when the signed
packages are on the app's release, and no store has a say in that. The stores are asked beside
it, and what each did is added to the record. These are the properties that flow rests on, read
from the workflows themselves.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import queue as catalog  # noqa: E402

WORKFLOWS = {
    path.stem: yaml.safe_load(path.read_text())
    for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
}


ACTIONS = {
    path.parent.name: yaml.safe_load(path.read_text())
    for path in sorted((ROOT / ".github/actions").glob("*/action.yml"))
}


def day_commands() -> list[tuple[str, str]]:
    """Every `"$DAY_BIN" …` command the workflows and the actions run, with where it is, each
    joined across its line continuations."""
    scripts = []
    for name, workflow in WORKFLOWS.items():
        for job, body in (workflow.get("jobs") or {}).items():
            for step in body.get("steps") or []:
                scripts.append((f"{name}.yml {job}", step.get("run") or ""))
    for name, action in ACTIONS.items():
        for step in (action.get("runs") or {}).get("steps") or []:
            scripts.append((f"{name}/action.yml", step.get("run") or ""))
    commands = []
    for where, script in scripts:
        for line in script.replace("\\\n", " ").splitlines():
            if '"$DAY_BIN"' in line and not line.lstrip().startswith("#"):
                commands.append((where, " ".join(line.split())))
    return commands


def triggers(workflow: dict) -> dict:
    """`on:` parses as the boolean True, which is YAML 1.1 for the bare word "on"."""
    return workflow.get("on", workflow.get(True)) or {}


class FlowTests(unittest.TestCase):
    def test_submission_scope_fails_before_planning_and_posts_the_error(self):
        plan = WORKFLOWS["pr"]["jobs"]["plan"]
        steps = plan["steps"]
        names = [step.get("name") for step in steps]
        scope = next(step for step in steps if step.get("id") == "scope")
        self.assertNotIn("continue-on-error", scope)
        self.assertIn("check_pr_scope.py", scope["run"])
        self.assertEqual(scope["env"]["BASE_SHA"], "${{ github.event.pull_request.base.sha }}")
        self.assertLess(names.index(scope["name"]), names.index("Run the catalog's selftest"))
        self.assertLess(names.index(scope["name"]), names.index("Plan the changed submissions"))
        self.assertEqual(plan["permissions"]["pull-requests"], "write")
        post = steps[names.index("Post the submission scope error")]
        self.assertIn("failure()", post["if"])
        self.assertIn("steps.scope.outputs.blocked == 'true'", post["if"])
        self.assertIn("head.repo.full_name == github.repository", post["if"])
        self.assertEqual(post["uses"], "./.github/actions/post-review")
        self.assertEqual(post["with"]["summary"], "review/review.md")
        upload = steps[names.index("Keep the submission scope error for fork comments")]
        self.assertIn("failure()", upload["if"])
        self.assertIn("steps.scope.outputs.blocked == 'true'", upload["if"])
        self.assertEqual(upload["with"]["name"], "review-comment")
        self.assertEqual(upload["with"]["path"].split(), ["review/review.md", "review/review-pr.txt"])
        self.assertEqual(WORKFLOWS["comment"]["permissions"]["actions"], "read")
        # An empty count after the guard fails must not run review or overwrite its comment.
        review = WORKFLOWS["pr"]["jobs"]["review"]
        self.assertIn("needs.plan.result == 'success'", review["if"])
        for job, step_name in ((plan, "Plan the changed submissions"),
                               (review, "Summarize the source changes")):
            run = next(s["run"] for s in job["steps"] if s.get("name") == step_name)
            self.assertIn('--changed-from "${{ github.event.pull_request.base.sha }}"', run)

    def test_a_merge_publishes_nothing(self):
        """The whole point: publishing is not a side effect of merging."""
        self.assertEqual(sorted(triggers(WORKFLOWS["publish"])), ["workflow_dispatch"])

    def test_the_pull_request_carries_the_release_and_the_submission(self):
        jobs = WORKFLOWS["pr"]["jobs"]
        for job, workflow in (("release", "release.yml"), ("submit", "submit.yml")):
            self.assertEqual(jobs[job]["uses"], f"./.github/workflows/{workflow}", job)
            self.assertEqual(jobs[job]["secrets"], "inherit", job)
            self.assertIn("validate", jobs[job]["needs"], job)

    def test_the_release_and_the_submission_wait_for_a_reviewer(self):
        """The `store` environment is where a maintainer approves; without its protection rules
        the run would go straight through."""
        self.assertEqual(WORKFLOWS["release"]["jobs"]["release"]["environment"], "store")
        self.assertEqual(WORKFLOWS["submit"]["jobs"]["publish"]["environment"], "store")

    def test_both_callers_run_the_same_stages(self):
        for name in ("pr", "publish"):
            jobs = WORKFLOWS[name]["jobs"]
            self.assertEqual(jobs["release"]["uses"], "./.github/workflows/release.yml", name)
            self.assertEqual(jobs["submit"]["uses"], "./.github/workflows/submit.yml", name)

    def test_one_approval_covers_the_release_and_every_store(self):
        """A reviewer releases the jobs that are waiting when they answer, and a job that starts
        waiting later asks again. So the release and the stores wait on the same jobs and not on
        each other, and no store's leg is held behind another (`max-parallel: 1` used to cause
        one prompt per store)."""
        self.assertNotIn("max-parallel", WORKFLOWS["submit"]["jobs"]["publish"]["strategy"])
        for name in ("pr", "publish"):
            jobs = WORKFLOWS[name]["jobs"]
            self.assertEqual(sorted(jobs["release"]["needs"]), sorted(jobs["submit"]["needs"]), name)
            self.assertNotIn("release", jobs["submit"]["needs"], name)
            self.assertNotIn("submit", jobs["release"]["needs"], name)

    def test_the_release_asks_no_store(self):
        """What the App Fair publishes itself needs no store's agreement, so the release job
        holds the Android key and the app's key and nothing a store would be reached with."""
        text = yaml.safe_dump(WORKFLOWS["release"])
        for store in ("sign-submit", "store-upload", "PLAY", "ASC", "APPLE", "fastlane"):
            self.assertNotIn(store, text, store)
        steps = WORKFLOWS["release"]["jobs"]["release"]["steps"]
        sign = next(s for s in steps if "sign-package" in str(s.get("uses", "")))
        self.assertEqual(sign["with"]["target"], "android-material")
        self.assertEqual(sign["with"]["also-sign"], "${{ steps.pick.outputs.also }}")
        # The shared action drops an .apk it could not sign; here that is a failure.
        names = [step.get("name") for step in steps]
        self.assertLess(names.index("Sign the packages"), names.index("Check the .apk was signed"))
        attach = steps[names.index("Attach them to ${{ matrix.tag }}")]
        self.assertIn("release_upload.py upload", attach["run"])
        self.assertNotIn("--no-promote", attach["run"])
        self.assertIn("release_upload.py publish", steps[names.index("Publish the existing release assets")]["run"])
        self.assertIn("APPFAIR_APP_PRIVATE_KEY", attach["env"])

    def test_the_signed_packages_are_kept_before_they_are_attached(self):
        """An app that has not let the App Fair write to its releases still has its packages in
        the run, whatever comes of the attaching."""
        steps = WORKFLOWS["release"]["jobs"]["release"]["steps"]
        names = [step.get("name") for step in steps]
        keep = steps[names.index("Keep them as an artifact")]
        self.assertEqual(keep["with"]["name"], "release-assets-${{ matrix.token }}-${{ matrix.tag }}")
        self.assertLess(names.index("Keep them as an artifact"), names.index("Attach them to ${{ matrix.tag }}"))

    def test_a_store_job_does_not_replace_the_released_packages(self):
        """The App Index points at the .apk the release attached, with its digest. A store's job
        that attached its own copy afterwards would swap the file under that digest."""
        steps = WORKFLOWS["submit"]["jobs"]["publish"]["steps"]
        attach = next(s for s in steps if "release_upload.py upload" in s.get("run", ""))
        self.assertEqual(attach["if"], "${{ matrix.target != 'android-material' }}")
        self.assertIn("--no-promote", attach["run"])
        self.assertEqual(list(WORKFLOWS["submit"]["jobs"]), ["publish"])

    def test_the_merge_follows_the_release_and_not_the_stores(self):
        """A released version is out, so the pull request merges and the version is recorded
        without waiting for a store. What the run did is read from its own jobs."""
        merge = WORKFLOWS["pr"]["jobs"]["merge"]
        self.assertEqual(sorted(merge["needs"]), ["plan", "release"])
        self.assertIn("needs.release.result == 'success' || needs.release.result == 'failure'", merge["if"])
        self.assertIn("!cancelled()", merge["if"])
        self.assertEqual(merge["permissions"], {
            "contents": "write", "pull-requests": "write", "actions": "read", "id-token": "write"})
        record = next(s for s in merge["steps"] if s.get("uses") == "./.github/actions/record")
        self.assertEqual(record["with"]["part"], "release")
        self.assertEqual(record["with"]["pr"], "${{ github.event.pull_request.number }}")
        self.assertNotIn("publish-matrix", record["with"])
        # Merging must not cancel the stores' jobs, which are still running.
        self.assertNotIn("closed", str(triggers(WORKFLOWS["pr"])["pull_request"].get("types", "")))

    def test_what_the_stores_did_is_added_afterwards(self):
        """After the merge, so the two do not write the record at once, and whether or not a
        store failed. A submission that names no store has no such job to run."""
        jobs = WORKFLOWS["pr"]["jobs"]
        stores = jobs["stores"]
        self.assertEqual(sorted(stores["needs"]), ["merge", "plan", "submit"])
        self.assertIn("needs.submit.result == 'success' || needs.submit.result == 'failure'", stores["if"])
        self.assertIn("needs.plan.outputs.publishes != '0'", stores["if"])
        self.assertIn("needs.plan.outputs.publishes != '0'", jobs["submit"]["if"])
        self.assertEqual(jobs["plan"]["outputs"]["publishes"], "${{ steps.plan.outputs.publishes }}")
        record = next(s for s in stores["steps"] if s.get("uses") == "./.github/actions/record")
        self.assertEqual(record["with"]["part"], "all")
        self.assertEqual(record["with"]["publish-matrix"], "${{ needs.plan.outputs.publish-matrix }}")

    def test_the_record_action_merges_then_records_on_main(self):
        """The merge lands the submission; the record is a commit on top of it, on `main` as it
        is at that moment, tried again when another run's record got there first."""
        steps = ACTIONS["record"]["runs"]["steps"]
        by_name = {step.get("name"): step for step in steps}
        names = list(by_name)
        outcome = by_name["Read what the run did"]
        self.assertEqual(outcome["id"], "outcome")
        self.assertIn("actions/runs/$GITHUB_RUN_ID/jobs", outcome["run"])
        self.assertIn('queue.py outcome --jobs "$RUNNER_TEMP/jobs.ndjson" --part "$PART"', outcome["run"])
        self.assertLess(names.index("Read what the run did"), names.index("Merge the pull request"))
        self.assertLess(names.index("Merge the pull request"), names.index("Record it on main"))
        merge = by_name["Merge the pull request"]
        self.assertEqual(merge["if"], "inputs.pr != '' && steps.outcome.outputs.count != '0'")
        self.assertIn("gh pr merge", merge["run"])
        # A title is the author's text, so it reaches the shell as a variable and not as script.
        self.assertNotIn("${{", merge["run"])
        self.assertEqual(merge["env"]["PR_TITLE"], "${{ inputs.pr-title }}")
        record = by_name["Record it on main"]
        self.assertEqual(record["if"], "steps.outcome.outputs.count != '0'")
        self.assertIn("git checkout --force -B main origin/main", record["run"])
        self.assertIn('--released "$RELEASED" --published "$PUBLISHED"', record["run"])
        self.assertEqual(record["env"]["RELEASED"], "${{ steps.outcome.outputs.released }}")
        self.assertEqual(record["env"]["PUBLISHED"], "${{ steps.outcome.outputs.published }}")
        self.assertIn("for attempt in", record["run"])
        # What is left is said where the submission was reviewed.
        left = by_name["Say what is left"]
        self.assertIn("steps.outcome.outputs.complete != 'true'", left["if"])
        self.assertIn("inputs.part == 'all'", left["if"])
        self.assertIn("gh pr comment", left["run"])
        missing = by_name["Say what the release is missing"]
        self.assertIn("steps.attached.outputs.missing == 'true'", missing["if"])

    def test_what_was_attached_is_noted_and_reaches_the_record(self):
        """The release job notes the package it attached, once it has attached it, and the
        record step collects every job's note before it writes."""
        steps = WORKFLOWS["release"]["jobs"]["release"]["steps"]
        names = [step.get("name") for step in steps]
        attach = next(i for i, name in enumerate(names) if str(name).startswith("Attach them"))
        note, keep = names.index("Note what was attached"), names.index("Keep the note for the record")
        self.assertLess(attach, note)
        self.assertLess(note, keep)
        self.assertIn('queue.py released --app "${{ matrix.token }}"', steps[note]["run"])
        self.assertIn('--dir release-assets', steps[note]["run"])
        self.assertIn('--out "release-record/${{ matrix.token }}.json"', steps[note]["run"])
        # The note needs no key: it reads a public release.
        self.assertEqual(list(steps[note]["env"]), ["GH_TOKEN"])
        self.assertEqual(steps[keep]["with"]["name"], "release-record-${{ matrix.token }}")
        self.assertEqual(steps[keep]["with"]["path"], "release-record")
        record = ACTIONS["record"]["runs"]["steps"]
        by_name = {step.get("name"): step for step in record}
        collect = by_name["Collect what the release jobs noted"]
        self.assertEqual(collect["with"]["pattern"], "release-record-*")
        self.assertIs(collect["with"]["merge-multiple"], True)
        self.assertEqual(collect["with"]["path"], "${{ runner.temp }}/release-records")
        # A run that released nothing has no note to collect, and still records.
        self.assertIs(collect["continue-on-error"], True)
        self.assertLess(list(by_name).index("Collect what the release jobs noted"), list(by_name).index("Record it on main"))
        self.assertIn('--packages "$RUNNER_TEMP/release-records"', by_name["Record it on main"]["run"])

    def test_the_catalog_is_told_once_the_record_is_on_main(self):
        """The catalog is rebuilt from the record, so it is told when a record was pushed and
        not otherwise. Each job that records can say who it is."""
        steps = ACTIONS["record"]["runs"]["steps"]
        by_name = {step.get("name"): step for step in steps}
        names = list(by_name)
        record, tell = by_name["Record it on main"], by_name["Tell the catalog"]
        self.assertEqual(record["id"], "record")
        self.assertEqual(names.index("Tell the catalog"), names.index("Record it on main") + 1)
        self.assertEqual(tell["if"], "steps.record.outputs.pushed == 'true'")
        self.assertIn("queue.py announce", tell["run"])
        # Said only after a push that succeeded: nothing else in the step writes it.
        lines = [line.strip() for line in record["run"].splitlines()]
        said = lines.index('echo "pushed=true" >> "$GITHUB_OUTPUT"')
        self.assertEqual(lines[said - 1], "if git push origin HEAD:main; then")
        self.assertEqual(record["run"].count("pushed=true"), 1)
        callers = [
            (name, job, body)
            for name, workflow in WORKFLOWS.items()
            for job, body in (workflow.get("jobs") or {}).items()
            if any(step.get("uses") == "./.github/actions/record" for step in body.get("steps") or [])
        ]
        self.assertEqual(sorted((name, job) for name, job, _ in callers),
                         [("pr", "merge"), ("pr", "stores"), ("publish", "record"), ("publish", "stores")])
        for name, job, body in callers:
            self.assertEqual(body["permissions"].get("id-token"), "write", f"{name}.yml {job}")
            # The key that signs and attaches stays where it was: these jobs hold no secret.
            self.assertNotIn("environment", body, f"{name}.yml {job}")

    def test_publishing_again_releases_unless_one_store_was_asked_for(self):
        jobs = WORKFLOWS["publish"]["jobs"]
        self.assertIn("needs.plan.outputs.releases != '0'", jobs["release"]["if"])
        self.assertIn("needs.plan.outputs.publishes != '0'", jobs["submit"]["if"])
        record, stores = jobs["record"], jobs["stores"]
        self.assertEqual(sorted(record["needs"]), ["plan", "release"])
        self.assertIn("needs.plan.outputs.releases != '0'", record["if"])
        self.assertEqual(sorted(stores["needs"]), ["plan", "record", "submit"])
        self.assertIn("needs.submit.result == 'success' || needs.submit.result == 'failure'", stores["if"])
        for job, part in ((record, "release"), (stores, "all")):
            self.assertEqual(job["permissions"], {"contents": "write", "actions": "read", "id-token": "write"})
            step = next(s for s in job["steps"] if s.get("uses") == "./.github/actions/record")
            self.assertEqual(step["with"]["part"], part)
            # The submission is on `main` already, so there is no pull request to merge.
            self.assertNotIn("pr", step["with"])
        plan = " ".join(s.get("run", "") for s in jobs["plan"]["steps"])
        self.assertIn("--no-stores", plan)
        inputs = triggers(WORKFLOWS["publish"])["workflow_dispatch"]["inputs"]
        self.assertIs(inputs["stores"]["default"], True)

    def test_the_review_comment_is_posted_before_the_run_waits_for_approval(self):
        """The run pauses at the submission stage for a reviewer, and a comment posted only when
        the run completes would arrive after the approval it exists to inform. It waits for
        verify alone, which is what cuts the listing it shows out of the release."""
        review = WORKFLOWS["pr"]["jobs"]["review"]
        self.assertEqual(sorted(review["needs"]), ["plan", "verify"])
        self.assertNotIn("submit", review["needs"])
        self.assertNotIn("environment", review)
        self.assertEqual(review["permissions"]["pull-requests"], "write")
        names = [step.get("name") for step in review["steps"]]
        self.assertIn("Post the summary", names)
        post = review["steps"][names.index("Post the summary")]
        self.assertEqual(post["uses"], "./.github/actions/post-review")
        self.assertIn("head.repo.full_name == github.repository", " ".join(post["if"].split()))
        summarize = review["steps"][names.index("Summarize the source changes")]
        self.assertIn("--listing listing", summarize["run"])
        # A fork's pull request still gets its comment after the run, from the base branch.
        fork = WORKFLOWS["comment"]["jobs"]["comment"]
        self.assertIn("head_repository.full_name != github.repository", " ".join(fork["if"].split()))

    def test_sparse_checkout_matches_only_root_store_directories(self):
        patterns = yaml.safe_load((ROOT / "policy.yaml").read_text())["app-data-paths"]
        # Synthetic paths include a capture script with the same prefix as a flavored listing.
        listings = ["store/storefront.yaml", "store-appfair/en/description.txt"]
        other_paths = ["dayscript/store-home.yaml", "dayscript/store/home.yaml", "store-notes.md"]
        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["git", "init", "-q"], cwd=directory, check=True)
            rules = Path(directory) / "rules"
            rules.write_text("\n".join(patterns) + "\n")
            matched = subprocess.run(
                ["git", "sparse-checkout", "check-rules", "--no-cone", "--rules-file", str(rules)],
                cwd=directory, input="\n".join(listings + other_paths) + "\n",
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(matched.stdout.splitlines(), listings)

    def test_ios_signing_uses_the_pinned_declarations_and_checks_before_upload(self):
        steps = ACTIONS["sign-submit"]["runs"]["steps"]
        paths = next(s for s in steps if s.get("id") == "paths")
        checkout = next(s["with"] for s in steps if "actions/checkout@" in s.get("uses", ""))
        self.assertEqual(checkout["ref"], "${{ inputs.ref }}")
        self.assertEqual(checkout["sparse-checkout"], "${{ steps.paths.outputs.sparse }}")
        prepare = next(s for s in steps if s.get("id") == "entitlements")
        sign = next(s for s in steps if s.get("id") == "sign")
        check = next(s for s in steps if "ios_entitlements.py verify" in s.get("run", ""))
        upload = next(s for s in steps if "actions/store-upload@" in s.get("uses", ""))
        self.assertEqual(prepare["if"], "inputs.target == 'ios-uikit'")
        self.assertEqual(check["if"], prepare["if"])
        self.assertEqual(sign["with"]["ios-entitlements"], "${{ steps.entitlements.outputs.path }}")
        self.assertEqual(check["env"]["REQUESTED"], sign["with"]["ios-entitlements"])
        self.assertEqual(check["env"]["IPA"], upload["with"]["package"])
        indices = [steps.index(s) for s in (prepare, sign, check, upload)]
        self.assertEqual(indices, sorted(indices))

        with tempfile.TemporaryDirectory() as directory:
            subprocess.run(["git", "init", "-q"], cwd=directory, check=True)
            file = Path(directory) / "paths"
            for target in ("ios-uikit", "android-material"):
                file.write_text("")
                subprocess.run(["bash", "-c", paths["run"]], cwd=ROOT, check=True,
                               env={**os.environ, "TARGET": target, "GITHUB_OUTPUT": str(file)})
                file.write_text("\n".join(file.read_text().splitlines()[1:-1]) + "\n")
                signing = ["platform/ios/DayApp.xcconfig", "platform/ios/Runner/Browser.entitlements"]
                other = ["platform/ios/Runner/main.swift", "build.rs", "src/main.rs"]
                matched = subprocess.run(
                    ["git", "sparse-checkout", "check-rules", "--no-cone", "--rules-file", str(file)],
                    cwd=directory, input="\n".join(signing + other) + "\n",
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(matched.stdout.splitlines(), signing if target == "ios-uikit" else [])

    def test_the_listing_is_cut_out_once_and_reused(self):
        """Verify fetches the release's screenshots.tar.xz and keeps the listing as an artifact;
        the review shows it and the submission stages from it, so nothing is fetched twice and
        the store receives the files the reviewer saw."""
        for name in ("pr", "publish"):
            verify = WORKFLOWS[name]["jobs"]["verify"]
            names = [step.get("name") for step in verify["steps"]]
            fetch = verify["steps"][names.index("Fetch the release's screenshots")]
            self.assertIn("screenshots.tar.xz", fetch["run"])
            self.assertIn("--gallery release-shots/gallery.json",
                          verify["steps"][names.index("Verify the submission")]["run"])
            cut = verify["steps"][names.index("Cut the listing out of the release")]
            self.assertIn('"$DAY_BIN" screenshot unpack release-shots/screenshots.tar.xz --out release-shots/unpacked', cut["run"])
            self.assertIn("--gallery release-shots/unpacked/gallery.json", cut["run"])
            self.assertIn("--captures release-shots/unpacked --out listing", cut["run"])
            self.assertLess(cut["run"].index("screenshot unpack"), cut["run"].index("queue.py listing"))
            targets = ("matrix.targets" if name == "pr" else
                       "join(fromJSON(needs.plan.outputs.build-matrix).include.*.target, ',')")
            self.assertEqual(cut["env"]["SUBMISSION_TARGETS"], "${{ " + targets + " }}")
            self.assertIn('for target in "${targets[@]}"', cut["run"])
            self.assertIn('store screenshots "$PWD/listing/gallery.json" --target "$target"', cut["run"])
            keep = verify["steps"][names.index("Keep the listing for the review and the submission")]
            self.assertEqual(keep["with"]["name"], "listing-${{ matrix.token }}")
        publish = WORKFLOWS["submit"]["jobs"]["publish"]
        downloads = [s for s in publish["steps"] if s.get("uses", "").startswith("actions/download-artifact")]
        listing = next(s for s in downloads if s["with"]["name"] == "listing-${{ matrix.token }}")
        self.assertIn("matrix.screenshots", str(listing["if"]))
        sign = next(s for s in publish["steps"] if s.get("uses") == "./.github/actions/sign-submit")
        self.assertIn("matrix.screenshots && 'listing' || ''", sign["with"]["screenshots"])

    def test_screenshots_can_be_left_alone(self):
        """`screenshots: false` in the submission, or the publish workflow's input, keeps every
        screenshot step out of the run and stages the listing without them."""
        for name in ("pr", "publish"):
            verify = WORKFLOWS[name]["jobs"]["verify"]
            by_name = {s.get("name"): s for s in verify["steps"]}
            for step in ("Fetch the release's screenshots", "Cut the listing out of the release",
                         "Keep the listing for the review and the submission"):
                self.assertEqual(" ".join(str(by_name[step]["if"]).split()), "${{ matrix.screenshots }}", (name, step))
            self.assertIn('if [ "${{ matrix.screenshots }}" = true ]', by_name["Verify the submission"]["run"])
        inputs = WORKFLOWS["publish"]["on"]["workflow_dispatch"]["inputs"] if "on" in WORKFLOWS["publish"] else WORKFLOWS["publish"][True]["workflow_dispatch"]["inputs"]
        self.assertIs(inputs["screenshots"]["default"], True)
        plan = WORKFLOWS["publish"]["jobs"]["plan"]
        self.assertIn("--no-screenshots", " ".join(s.get("run", "") for s in plan["steps"]))

    def test_only_the_job_that_needs_keys_is_in_the_environment(self):
        """Stage A runs the app's code, so the environment must not reach it. Two jobs hold keys
        for a submission, and they wait at once, so the reviewer is asked one time: the release,
        with the Android key and the app's private key, and the stores' job. A job in the same
        environment that started after them would ask the reviewer to approve again, for work
        they already released. The iOS marketplace's lane (adp.yml) is the other: a separate
        event, when Apple notarizes a version, whose job attaches Apple's packages with the app's
        private key and runs no app code."""
        gated = {(name, job) for name, workflow in WORKFLOWS.items()
                 for job, spec in workflow["jobs"].items() if "environment" in spec}
        self.assertEqual(gated, {("release", "release"), ("submit", "publish"), ("adp", "publish")})

    def test_the_marketplace_lane_runs_no_app_code(self):
        """adp.yml holds the app's private key, so it checks out this repository alone and runs
        only this repository's scripts."""
        steps = WORKFLOWS["adp"]["jobs"]["publish"]["steps"]
        for step in steps:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                self.assertNotIn("repository", step.get("with") or {}, step)
            run = step.get("run", "")
            if run:
                self.assertTrue(run.lstrip().startswith("python3 scripts/"), run)

    def test_the_app_key_is_read_only_inside_the_environment(self):
        """A repository secret is readable by any workflow here, including one on a branch."""
        for name, workflow in WORKFLOWS.items():
            for job, spec in workflow["jobs"].items():
                uses_key = "APPFAIR_APP_PRIVATE_KEY" in yaml.safe_dump(spec)
                if uses_key:
                    self.assertEqual(spec.get("environment"), "store", f"{name}:{job}")


class DayCliTests(unittest.TestCase):
    """The catalog builds with the tip of Day's CLI, so a flag Day removes breaks every
    submission at once. These pin the spellings the CLI takes now."""

    def test_the_build_names_its_target_with_the_flag_day_takes(self):
        packs = [(where, cmd) for where, cmd in day_commands() if " pack " in cmd]
        self.assertTrue(packs, "no `day pack` command found: has the build moved?")
        for where, cmd in packs:
            self.assertIn('--target "${{ inputs.target }}"', cmd, where)

    def test_no_command_passes_day_a_flag_it_removed(self):
        # `-p` and `--platform` were aliases of `--target` until Day dropped them (2026-10-12);
        # a command that still passes one stops with "unexpected argument" before it does anything.
        for where, cmd in day_commands():
            words = cmd.split()
            for removed in ("-p", "--platform"):
                self.assertFalse(
                    any(w == removed or w.startswith(removed + "=") for w in words),
                    f"{where}: `{removed}` in: {cmd}",
                )


class RecordTests(unittest.TestCase):
    """`record --matrix` writes one entry per app the plan named."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # A case that exercises a failure path prints the annotation that failure would print,
        # and a test run inside Actions would hang it on the job as a real error.
        was = os.environ.pop("GITHUB_ACTIONS", None)
        if was is not None:
            self.addCleanup(lambda: os.environ.__setitem__("GITHUB_ACTIONS", was))
        state = Path(self.temp.name) / "published.json"
        original = catalog.STATE
        catalog.STATE = state
        self.addCleanup(lambda: setattr(catalog, "STATE", original))
        self.state = state

    def record(self, **kwargs):
        """The command's exit code; what it prints belongs to the command, not to this log."""
        fields = {"app": "", "matrix": "", "tag": "", "channels": "", "published": "",
                  "released": "", "packages": "", "run_url": "https://example/run"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return catalog.cmd_record(catalog.argparse.Namespace(**{**fields, **kwargs}))

    def test_every_row_of_the_matrix_is_recorded(self):
        token = next(app.token for app in catalog.catalog())
        matrix = json.dumps(
            {"include": [{"token": token, "tag": "v9.9.9", "channels": "apple-app-store"}]}
        )
        self.assertEqual(self.record(matrix=matrix), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual(written["tag"], "v9.9.9")
        self.assertEqual(written["channels"], ["apple-app-store"])
        self.assertEqual(written["run"], "https://example/run")

    def test_an_empty_matrix_is_a_failure(self):
        self.assertEqual(self.record(matrix=json.dumps({"include": []})), 1)

    def test_one_app_still_records_on_its_own(self):
        token = next(app.token for app in catalog.catalog())
        self.assertEqual(self.record(app=token, tag="v1.0.0", channels="google-play-store"), 0)
        self.assertEqual(json.loads(self.state.read_text())["apps"][token]["tag"], "v1.0.0")

    def both_stores(self):
        """An app whose submission names both stores, which is every app in the catalog today."""
        policy = catalog.Policy.load()
        for app in catalog.catalog():
            if {c.name for _, c in catalog.app_channels(app, policy)} >= {"apple-app-store", "google-play-store"}:
                return app.token
        self.skipTest("no submission names both stores")

    def test_a_channel_that_refused_a_version_keeps_the_one_it_had(self):
        """Google Play took v2 and the App Store did not: the app is recorded at v2, still on
        both channels, with the App Store a version behind. Publishing to it alone catches up."""
        token = self.both_stores()
        row = {"token": token, "channels": "apple-app-store,google-play-store"}
        self.assertEqual(self.record(matrix=json.dumps({"include": [dict(row, tag="v1.0.0")]})), 0)
        took = json.dumps({token: ["google-play-store"]})
        self.assertEqual(self.record(matrix=json.dumps({"include": [dict(row, tag="v2.0.0")]}), published=took), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual(written["tag"], "v2.0.0")
        self.assertEqual(written["channels"], ["apple-app-store", "google-play-store"])
        self.assertEqual(written["tags"], {"apple-app-store": "v1.0.0", "google-play-store": "v2.0.0"})
        behind = catalog.pending_channels(
            [app for app in catalog.catalog() if app.token == token], {"apps": {token: written}}, catalog.Policy.load()
        )
        self.assertEqual([(channel, has) for _, channel, has, _ in behind if has == "v1.0.0"], [("apple-app-store", "v1.0.0")])

        took = json.dumps({token: ["apple-app-store"]})
        self.assertEqual(self.record(matrix=json.dumps({"include": [dict(row, tag="v2.0.0")]}), published=took), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual(written["tags"], {"apple-app-store": "v2.0.0", "google-play-store": "v2.0.0"})

    def test_a_new_app_is_recorded_for_the_one_channel_that_took_it(self):
        token = self.both_stores()
        matrix = json.dumps({"include": [{"token": token, "tag": "v1.0.0", "channels": "apple-app-store,google-play-store"}]})
        self.assertEqual(self.record(matrix=matrix, published=json.dumps({token: ["google-play-store"]})), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual(written["channels"], ["google-play-store"])
        self.assertEqual(written["tags"], {"google-play-store": "v1.0.0"})

    def test_nothing_is_recorded_when_the_version_is_out_nowhere(self):
        token = self.both_stores()
        matrix = json.dumps({"include": [{"token": token, "tag": "v1.0.0", "channels": "apple-app-store"}]})
        self.assertEqual(self.record(matrix=matrix, published="{}"), 1)
        self.assertEqual(self.record(matrix=matrix, released="[]", published="{}"), 1)
        self.assertFalse(self.state.exists())

    def test_a_release_is_recorded_before_any_store_has_answered(self):
        """The release is the publication: the version is on record with no store against it,
        and each store's answer is added when it comes, without moving the time of the release."""
        token = self.both_stores()
        matrix = json.dumps({"include": [{"token": token, "tag": "v2.0.0", "channels": "apple-app-store,google-play-store"}]})
        self.assertEqual(self.record(matrix=matrix, released=json.dumps([token])), 0)
        written = json.loads(self.state.read_text())
        first = written["apps"][token]
        self.assertEqual((first["tag"], first["channels"], first["tags"]), ("v2.0.0", [], {}))
        self.assertEqual(written["updated"], first["published"])
        # Behind on both stores, and not behind on the release.
        apps = [app for app in catalog.catalog() if app.token == token]
        self.assertEqual(catalog.pending_releases(apps, written), [(token, "v2.0.0", apps[0].data["tag"])]
                         if apps[0].data["tag"] != "v2.0.0" else [])
        self.assertEqual(sorted(channel for _, channel, _, _ in catalog.pending_channels(apps, written, catalog.Policy.load())),
                         ["apple-app-store", "google-play-store"])

        first["published"] = "2026-01-01T00:00:00Z"
        self.state.write_text(json.dumps(written))
        took = json.dumps({token: ["google-play-store"]})
        self.assertEqual(self.record(matrix=matrix, released=json.dumps([token]), published=took), 0)
        second = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual(second["tags"], {"google-play-store": "v2.0.0"})
        self.assertEqual(second["published"], "2026-01-01T00:00:00Z")

    def test_a_store_alone_puts_the_version_on_record(self):
        """The release failed and a store took the build: the version is out, so the record
        carries it, for that store."""
        token = self.both_stores()
        matrix = json.dumps({"include": [{"token": token, "tag": "v2.0.0", "channels": "apple-app-store,google-play-store"}]})
        self.assertEqual(self.record(matrix=matrix, released="[]", published=json.dumps({token: ["apple-app-store"]})), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual((written["tag"], written["channels"]), ("v2.0.0", ["apple-app-store"]))

    def test_recording_the_same_thing_twice_changes_nothing(self):
        """The stores' job records after the release's has. When no store took anything there
        is nothing new, so the file is left alone and the catalog is not rebuilt for it."""
        token = self.both_stores()
        matrix = json.dumps({"include": [{"token": token, "tag": "v2.0.0", "channels": "apple-app-store"}]})
        self.assertEqual(self.record(matrix=matrix, released=json.dumps([token])), 0)
        before = self.state.read_text()
        stamp = json.loads(before)
        stamp["updated"] = "2026-01-01T00:00:00Z"
        self.state.write_text(json.dumps(stamp))
        self.assertEqual(self.record(matrix=matrix, released=json.dumps([token]), published="{}",
                                     run_url="https://example/another-run"), 0)
        self.assertEqual(json.loads(self.state.read_text()), stamp)

    def test_one_app_is_recorded_as_released_with_no_store_named(self):
        token = next(app.token for app in catalog.catalog())
        self.assertEqual(self.record(app=token, tag="v3.0.0"), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        self.assertEqual((written["tag"], written["channels"], written["tags"]), ("v3.0.0", [], {}))

    def test_a_record_from_before_channels_were_told_apart_is_read_as_one_tag(self):
        token = self.both_stores()
        self.state.write_text(json.dumps({"apps": {token: {
            "tag": "v1.0.0", "channels": ["apple-app-store", "google-play-store", "a-channel-since-dropped"]}}}))
        self.assertEqual(self.record(app=token, tag="v1.1.0", channels="google-play-store"), 0)
        written = json.loads(self.state.read_text())["apps"][token]
        # A channel the submission no longer names leaves the record.
        self.assertEqual(written["tags"], {"apple-app-store": "v1.0.0", "google-play-store": "v1.1.0"})


class RecordedPackageTests(unittest.TestCase):
    """What the release job attached goes on record with the version, and stays with it."""

    # The same temporary record as RecordTests, without running its cases a second time.
    setUp, record, both_stores = RecordTests.setUp, RecordTests.record, RecordTests.both_stores

    PACKAGE = {"asset": "an-app-appfair-android-material-unsigned.apk", "sha256": "ab" * 32,
               "size": 1234, "versionCode": 7}

    def notes(self, *notes):
        directory = Path(self.temp.name) / "release-records"
        directory.mkdir(exist_ok=True)
        for path in directory.iterdir():
            path.unlink()
        for index, note in enumerate(notes):
            (directory / f"{index}.json").write_text(note if isinstance(note, str) else json.dumps(note))
        return str(directory)

    def run_once(self, token, tag, packages, released=True, channels=None):
        matrix = json.dumps({"include": [{"token": token, "tag": tag, "channels": "apple-app-store,google-play-store"}]})
        code = self.record(matrix=matrix, packages=packages,
                           released=json.dumps([token] if released else []),
                           published=json.dumps({token: channels or []}))
        self.assertEqual(code, 0)
        return json.loads(self.state.read_text())["apps"][token]

    def test_the_note_of_the_release_job_is_recorded(self):
        token = self.both_stores()
        noted = self.notes({"token": token, "tag": "v9.9.9", "packages": {"android-material": self.PACKAGE}},
                           {"token": "Another-App", "tag": "v9.9.9", "packages": {}})
        self.assertEqual(self.run_once(token, "v9.9.9", noted)["packages"], {"android-material": self.PACKAGE})

    def test_a_release_with_nothing_attached_is_recorded_as_that(self):
        token = self.both_stores()
        noted = self.notes({"token": token, "tag": "v9.9.9", "packages": {}})
        self.assertEqual(self.run_once(token, "v9.9.9", noted)["packages"], {})

    def test_a_run_that_released_nothing_keeps_what_is_on_record(self):
        """A store asked again, and the stores' answers after the release, come with no note
        or with the same one."""
        token = self.both_stores()
        noted = self.notes({"token": token, "tag": "v9.9.9", "packages": {"android-material": self.PACKAGE}})
        first = self.run_once(token, "v9.9.9", noted)
        for packages in ("", self.notes(), str(Path(self.temp.name) / "absent"), noted):
            again = self.run_once(token, "v9.9.9", packages, released=False, channels=["google-play-store"])
            self.assertEqual(again["packages"], {"android-material": self.PACKAGE})
            self.assertEqual(again["published"], first["published"])
        self.assertEqual(again["channels"], ["google-play-store"])

    def test_a_note_for_another_version_or_one_that_says_nothing_is_not_recorded(self):
        token = self.both_stores()
        noted = self.notes({"token": token, "tag": "v9.9.9", "packages": {"android-material": self.PACKAGE}})
        self.run_once(token, "v9.9.9", noted)
        # The next version's release job could not read the release, so it noted nothing: what
        # was attached to the version before says nothing about this one.
        unknown = self.notes({"token": token, "tag": "v10.0.0", "packages": None}, "not json",
                             {"token": token, "tag": "v9.9.9", "packages": {"android-material": self.PACKAGE}})
        self.assertNotIn("packages", self.run_once(token, "v10.0.0", unknown))

    def test_a_package_attached_again_changes_the_record_and_not_its_date(self):
        token = self.both_stores()
        first = self.run_once(token, "v9.9.9", self.notes(
            {"token": token, "tag": "v9.9.9", "packages": {"android-material": self.PACKAGE}}))
        signed_again = {**self.PACKAGE, "sha256": "cd" * 32, "size": 1240}
        second = self.run_once(token, "v9.9.9", self.notes(
            {"token": token, "tag": "v9.9.9", "packages": {"android-material": signed_again}}))
        self.assertEqual(second["packages"], {"android-material": signed_again})
        self.assertEqual(second["published"], first["published"])

    def test_a_version_released_with_nothing_to_install_is_pending(self):
        policy = catalog.Policy.load()
        apps = [app for app in catalog.catalog() if "android-material" in catalog.app_targets(app, policy)]
        if not apps:
            self.skipTest("no submission is built for Android")
        token = apps[0].token
        state = {"apps": {token: {"tag": "v9.9.9"}}}
        self.assertEqual(catalog.pending_packages(apps, state, policy), [])
        state["apps"][token]["packages"] = {"android-material": self.PACKAGE}
        self.assertEqual(catalog.pending_packages(apps, state, policy), [])
        state["apps"][token]["packages"] = {}
        self.assertEqual(catalog.pending_packages(apps, state, policy), [(token, "v9.9.9")])


class ReleasedTests(unittest.TestCase):
    """`released` notes the package a release job attached, from the file it signed."""

    NAME = "an-app-appfair-android-material-unsigned.apk"
    BYTES = b"a signed package"

    def released(self, assets, files=None, facts=None):
        import hashlib
        from unittest.mock import patch
        self.sha256 = hashlib.sha256(self.BYTES).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            staged = Path(temp) / "release-assets"
            staged.mkdir()
            for name, data in (files if files is not None else {self.NAME: self.BYTES, "an-app.aab": b"a bundle"}).items():
                (staged / name).write_bytes(data)
            out = Path(temp) / "release-record" / "An-App.json"
            was = os.environ.pop("GITHUB_ACTIONS", None)
            printed = io.StringIO()
            try:
                with patch.object(catalog, "publisher_assets", side_effect=assets) as asked, \
                        patch.object(catalog, "android_facts", return_value=facts if facts is not None else {"build": "7"}), \
                        contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
                    code = catalog.cmd_released(catalog.argparse.Namespace(
                        app="An-App", repo="An-App/An-App", tag="v1.2.3", dir=str(staged), out=str(out), no_wait=True))
            finally:
                if was is not None:
                    os.environ["GITHUB_ACTIONS"] = was
            self.assertEqual(code, 0)
            note = json.loads(out.read_text())
            self.assertEqual((note["token"], note["tag"]), ("An-App", "v1.2.3"))
            return note["packages"], printed.getvalue(), asked

    def asset(self, **over):
        import hashlib
        return {"name": self.NAME, "size": len(self.BYTES),
                "digest": "sha256:" + hashlib.sha256(self.BYTES).hexdigest(), **over}

    def test_the_package_on_the_release_is_noted_from_the_file_that_was_signed(self):
        packages, said, asked = self.released([[self.asset()]])
        self.assertEqual(packages, {"android-material": {
            "asset": self.NAME, "sha256": self.sha256, "size": len(self.BYTES), "versionCode": 7}})
        asked.assert_called_once_with("An-App/An-App", "v1.2.3", "app-fair-publisher[bot]")
        self.assertNotIn("::warning::", said)

    def test_a_package_whose_manifest_cannot_be_read_is_noted_without_its_version_code(self):
        packages, _, _ = self.released([[self.asset()]], facts={"source": None, "note": "aapt2 was unavailable"})
        self.assertEqual(packages, {"android-material": {"asset": self.NAME, "sha256": self.sha256, "size": len(self.BYTES)}})
        # GitHub states no digest for some assets, and the size still has to agree.
        self.assertIn("android-material", self.released([[self.asset(digest=None)]])[0])

    def test_a_release_the_app_fair_attached_nothing_to_is_noted_as_that(self):
        packages, said, _ = self.released([[]])
        self.assertEqual(packages, {})
        self.assertIn("released with nothing to install", said)
        self.assertNotIn("::warning::", said)

    def test_where_it_cannot_tell_it_notes_nothing(self):
        cases = [
            ([None, None, None], None),                                   # the release cannot be read
            ([[self.asset(size=99)]], None),                              # another file under the name
            ([[self.asset(digest="sha256:" + "0" * 64)]], None),
            ([[self.asset(name="renamed-android-material.apk")]], None),  # the App Fair's, under another name
            ([[self.asset()]], {"one.apk": b"1", "two.apk": b"2"}),       # more than one package was signed
            ([[self.asset()]], {"an-app.aab": b"a bundle"}),
        ]
        for assets, files in cases:
            packages, said, _ = self.released(assets, files=files)
            self.assertIsNone(packages)
            self.assertIn("::warning::", said)
            self.assertIn("the catalog will search the release", said)

    def test_a_release_that_can_be_read_on_a_later_try_is_noted(self):
        packages, _, asked = self.released([None, [self.asset()]])
        self.assertIn("android-material", packages)
        self.assertEqual(asked.call_count, 2)


class OutcomeTests(unittest.TestCase):
    """`outcome` reads what a run released and which stores took its builds from the run's jobs,
    as the API lists them."""

    APPS = [{"token": "Day-Plan", "tag": "v1.0.2"}]
    ROWS = [
        {"token": "Day-Plan", "tag": "v1.0.2", "channel": "apple-app-store"},
        {"token": "Day-Plan", "tag": "v1.0.2", "channel": "google-play-store"},
    ]
    # The jobs of a run whose App Store submission was refused after the release was attached
    # and Google Play took the build.
    JOBS = [
        {"name": "plan", "conclusion": "success"},
        {"name": "validate Day-Plan android-material", "conclusion": "success"},
        {"name": "release / release Day-Plan", "conclusion": "success"},
        {"name": "submit / publish Day-Plan → apple-app-store", "conclusion": "failure"},
        {"name": "submit / publish Day-Plan → google-play-store", "conclusion": "success"},
        {"name": "merge", "conclusion": "success"},
        {"name": "stores", "conclusion": None},
    ]

    def outcome(self, jobs, rows=None, text=None, apps=None, part="all"):
        with tempfile.TemporaryDirectory() as temp:
            listing, outputs, summary = (Path(temp) / name for name in ("jobs", "outputs", "summary.md"))
            listing.write_text(text if text is not None else json.dumps({"jobs": jobs}))
            was = {key: os.environ.pop(key, None) for key in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS")}
            os.environ["GITHUB_OUTPUT"] = str(outputs)
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = catalog.cmd_outcome(catalog.argparse.Namespace(
                        jobs=str(listing), summary=str(summary), part=part,
                        matrix=json.dumps({"include": apps if apps is not None else self.APPS}),
                        publish_matrix=json.dumps({"include": rows if rows is not None else self.ROWS})))
            finally:
                del os.environ["GITHUB_OUTPUT"]
                os.environ.update({key: value for key, value in was.items() if value is not None})
            written = dict(line.split("=", 1) for line in outputs.read_text().splitlines()) if outputs.exists() else {}
            return code, written, summary.read_text() if summary.exists() else ""

    def jobs(self, **conclusions):
        """JOBS with the jobs whose names contain a key given that conclusion."""
        return [dict(job, conclusion=next((c for key, c in conclusions.items() if key in job["name"]), job["conclusion"]))
                for job in self.JOBS]

    def test_the_release_is_read_on_its_own_while_the_stores_are_being_asked(self):
        """The job that merges runs when the release is done. The stores' jobs are still going,
        and they are neither waited for nor reported as having failed."""
        jobs = self.jobs(publish=None)
        code, written, summary = self.outcome(jobs, part="release")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(written["released"]), ["Day-Plan"])
        self.assertEqual((written["count"], written["complete"], written["published"], written["failed"]),
                         ("1", "true", "{}", "{}"))
        self.assertEqual(summary, "`Day-Plan` v1.0.2 is released.\n")

    def test_a_release_that_failed_merges_nothing(self):
        code, written, summary = self.outcome(self.jobs(release="failure"), part="release")
        self.assertEqual(code, 0)
        self.assertEqual((written["count"], written["complete"], written["released"]), ("0", "false", "[]"))
        self.assertEqual(json.loads(written["unreleased"]), ["Day-Plan"])
        self.assertIn("was not released", summary)

    def test_a_store_that_refused_changes_nothing_about_the_release(self):
        code, written, summary = self.outcome(self.JOBS)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(written["released"]), ["Day-Plan"])
        self.assertEqual(json.loads(written["published"]), {"Day-Plan": ["google-play-store"]})
        self.assertEqual(json.loads(written["failed"]), {"Day-Plan": ["apple-app-store"]})
        self.assertEqual((written["count"], written["complete"]), ("1", "false"))
        self.assertIn("It is released", summary)
        self.assertIn("gh workflow run publish.yml -f app=Day-Plan -f channel=apple-app-store", summary)
        self.assertNotIn("channel=google-play-store", summary)
        self.assertNotIn("stores=false", summary)

    def test_every_store(self):
        _, written, summary = self.outcome(self.jobs(publish="success"))
        self.assertEqual((written["count"], written["complete"]), ("1", "true"))
        self.assertEqual(json.loads(written["failed"]), {})
        self.assertIn("is released, and on every store it names", summary)

    def test_no_store_and_still_released(self):
        """Both stores refused. The version is out all the same, and each store is owed it."""
        _, written, summary = self.outcome(self.jobs(publish="failure"))
        self.assertEqual((written["count"], written["complete"], written["published"]), ("1", "false", "{}"))
        self.assertEqual(json.loads(written["released"]), ["Day-Plan"])
        self.assertIn("It is released", summary)
        self.assertIn("channel=apple-app-store", summary)
        self.assertIn("channel=google-play-store", summary)

    def test_a_store_took_the_build_and_the_release_failed(self):
        _, written, summary = self.outcome(self.jobs(release="failure"))
        self.assertEqual((written["count"], written["complete"], written["released"]), ("1", "false", "[]"))
        self.assertEqual(json.loads(written["published"]), {"Day-Plan": ["google-play-store"]})
        self.assertIn("gh workflow run publish.yml -f app=Day-Plan -f stores=false", summary)

    def test_nothing_is_out(self):
        _, written, summary = self.outcome(self.jobs(release="failure", publish="failure"))
        self.assertEqual((written["count"], written["complete"]), ("0", "false"))
        self.assertIn("so nothing is recorded", summary)

    def test_one_store_asked_again_leaves_the_release_alone(self):
        """The publish workflow with `channel`: the run has no release job, so the app is neither
        released again nor reported as unreleased."""
        jobs = [job for job in self.jobs(publish="success") if "release" not in job["name"]]
        rows = [self.ROWS[0]]
        _, written, summary = self.outcome(jobs, rows)
        self.assertEqual((written["released"], written["unreleased"], written["count"], written["complete"]),
                         ("[]", "[]", "1", "true"))
        self.assertEqual(json.loads(written["published"]), {"Day-Plan": ["apple-app-store"]})
        self.assertEqual(summary, "`Day-Plan` v1.0.2 is on apple-app-store.\n")

    def test_a_job_that_did_not_run_took_nothing(self):
        """Cancelled, skipped, still running or missing from the listing: none of them is a store
        holding the build, and none of them is a release."""
        for conclusion in ("cancelled", "skipped", None):
            jobs = self.jobs(google=conclusion, release=conclusion)
            self.assertEqual(self.outcome(jobs)[1]["count"], "0", conclusion)
        self.assertEqual(self.outcome([])[1]["count"], "0")

    def test_the_listing_is_read_a_job_to_a_line_and_names_are_matched_whole(self):
        lines = "\n".join(json.dumps(job) for job in self.JOBS) + "\n"
        self.assertEqual(json.loads(self.outcome(None, text=lines)[1]["published"]), {"Day-Plan": ["google-play-store"]})
        # Publishing again, where no calling job's name comes first. Another app whose token ends
        # the same way is not this one.
        jobs = [{"name": "publish Plan → google-play-store", "conclusion": "failure"},
                {"name": "submit / publish Day-Plan → google-play-store", "conclusion": "success"},
                {"name": "release / release Day-Plan", "conclusion": "success"}]
        apps = [{"token": "Plan", "tag": "v1.0.0"}]
        rows = [{"token": "Plan", "tag": "v1.0.0", "channel": "google-play-store"}]
        self.assertEqual(self.outcome(jobs, rows, apps=apps)[1]["count"], "0")
        jobs[0]["conclusion"] = "success"
        written = self.outcome(jobs, rows, apps=apps)[1]
        self.assertEqual(json.loads(written["published"]), {"Plan": ["google-play-store"]})
        self.assertEqual(written["released"], "[]")

    def test_what_cannot_be_read_is_an_error(self):
        self.assertEqual(self.outcome(self.JOBS, rows=[], apps=[])[0], 1)
        self.assertEqual(self.outcome(None, text="not json")[0], 1)


class StorelessTests(unittest.TestCase):
    """A target can name no store. It is built, validated and released all the same."""

    TEXT = """
token: Faire-Games
title: Fair Games
tag: v1.9.0
commit: 026ae1d62a8c49b1b0793aed8b5a2a0064ba95b6
distribution:
  android-material: []
  ios-uikit:
    - apple-app-store
"""

    def app(self, text=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "Faire-Games.yaml"
        path.write_text(text or self.TEXT)
        return catalog.load_app(path)

    def test_it_is_built_and_released_and_submitted_only_where_it_says(self):
        policy = catalog.Policy.load()
        app = self.app()
        self.assertEqual(catalog.validate_app(app, policy), [])
        entry = catalog.matrix_entry(app, policy)
        self.assertEqual(entry["targets"], "android-material,ios-uikit")
        self.assertEqual(entry["channels"], "apple-app-store")
        self.assertEqual([row["target"] for row in catalog.build_rows(entry, policy)], ["android-material", "ios-uikit"])
        self.assertEqual([row["channel"] for row in catalog.publish_rows(app, entry, policy)], ["apple-app-store"])

    def test_an_app_can_go_to_no_store_at_all(self):
        policy = catalog.Policy.load()
        app = self.app(self.TEXT.replace("  ios-uikit:\n    - apple-app-store\n", ""))
        self.assertEqual(catalog.validate_app(app, policy), [])
        entry = catalog.matrix_entry(app, policy)
        self.assertEqual((entry["targets"], entry["channels"]), ("android-material", ""))
        self.assertEqual(catalog.publish_rows(app, entry, policy), [])

    def test_the_f_droid_repository_is_not_something_to_submit_to(self):
        """It is derived from the catalog and offers every released Android package."""
        policy = catalog.Policy.load()
        self.assertNotIn("f-droid", policy.channels)
        app = self.app(self.TEXT.replace("android-material: []", "android-material:\n    - f-droid"))
        self.assertIn("not a channel this catalog knows", " ".join(p.message for p in catalog.validate_app(app, policy)))


class PlanTests(unittest.TestCase):
    """`plan` says what a run releases and which stores it asks."""

    def plan(self, *args):
        from unittest.mock import patch
        token = next(app.token for app in catalog.catalog())
        with tempfile.TemporaryDirectory() as temp:
            outputs = Path(temp) / "outputs"
            was = {key: os.environ.pop(key, None) for key in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS")}
            os.environ["GITHUB_OUTPUT"] = str(outputs)
            try:
                out = io.StringIO()
                # The CLI's version is read from the app's Cargo.lock, over the network.
                with patch.object(catalog, "submission_day_version", return_value="1.0.0"), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = catalog.main(["plan", "--app", token, *args])
            finally:
                del os.environ["GITHUB_OUTPUT"]
                os.environ.update({key: value for key, value in was.items() if value is not None})
                catalog.NO_SCREENSHOTS["set"] = False
            written = dict(line.split("=", 1) for line in outputs.read_text().splitlines()) if outputs.exists() else {}
            return code, written

    def test_a_run_releases_and_asks_every_store(self):
        code, written = self.plan()
        self.assertEqual(code, 0)
        self.assertEqual(written["releases"], "1")
        self.assertEqual(int(written["publishes"]), len(json.loads(written["publish-matrix"])["include"]))
        self.assertGreater(int(written["publishes"]), 0)

    def test_the_release_alone(self):
        code, written = self.plan("--no-stores")
        self.assertEqual(code, 0)
        self.assertEqual((written["releases"], written["publishes"]), ("1", "0"))
        self.assertGreater(int(written["builds"]), 0)

    def test_one_store_alone_leaves_the_release_as_it_stands(self):
        code, written = self.plan("--channel", "google-play-store")
        self.assertEqual(code, 0)
        self.assertEqual((written["releases"], written["publishes"]), ("0", "1"))
        self.assertEqual([row["target"] for row in json.loads(written["build-matrix"])["include"]], ["android-material"])

    def test_no_stores_and_one_store_cannot_both_be_asked_for(self):
        self.assertEqual(self.plan("--no-stores", "--channel", "google-play-store")[0], 1)


class AttachedTests(unittest.TestCase):
    """`attached` puts on the pull request what the run's log holds as a warning: a release
    whose .apk never reached the app's release."""

    MATRIX = json.dumps({"include": [
        {"token": "Day-Plan", "repo": "Day-Plan/Day-Plan", "tag": "v1.0.2", "targets": "android-material,ios-uikit"},
        {"token": "Sea-Chart", "repo": "Sea-Chart/Sea-Chart", "tag": "v2.0.0", "targets": "ios-uikit"},
    ]})

    def attached(self, found, released="", record=None):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            outputs, summary = Path(temp) / "outputs", Path(temp) / "attached.md"
            state = Path(temp) / "published.json"
            state.write_text(json.dumps({"apps": {"Day-Plan": record} if record else {}}))
            was = {key: os.environ.pop(key, None) for key in ("GITHUB_OUTPUT", "GITHUB_STEP_SUMMARY", "GITHUB_ACTIONS")}
            os.environ["GITHUB_OUTPUT"] = str(outputs)
            try:
                out = io.StringIO()
                with patch.object(catalog, "publisher_packages", side_effect=found) as asked, \
                        patch.object(catalog, "STATE", state), \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = catalog.cmd_attached(catalog.argparse.Namespace(
                        matrix=self.MATRIX, released=released, summary=str(summary)))
            finally:
                del os.environ["GITHUB_OUTPUT"]
                os.environ.update({key: value for key, value in was.items() if value is not None})
            return code, outputs.read_text(), summary.read_text() if summary.exists() else "", asked

    def test_a_release_with_its_package_says_nothing(self):
        code, outputs, summary, asked = self.attached([["day-plan-appfair-android-material-unsigned.apk"]])
        self.assertEqual((code, outputs, summary), (0, "missing=false\n", ""))
        # An app with no Android build has no package to look for.
        asked.assert_called_once_with("Day-Plan/Day-Plan", "v1.0.2", "app-fair-publisher[bot]")

    def test_a_release_without_it_says_what_to_do(self):
        code, outputs, summary, _ = self.attached([[]])
        self.assertEqual((code, outputs), (0, "missing=true\n"))
        self.assertIn("`Day-Plan` v1.0.2 has no installable Android package", summary)
        self.assertIn("https://github.com/apps/app-fair-publisher", summary)
        self.assertIn("release-assets-Day-Plan-v1.0.2", summary)
        self.assertIn("gh workflow run publish.yml -f app=Day-Plan -f stores=false", summary)

    def test_a_release_that_cannot_be_read_is_not_called_missing(self):
        self.assertEqual(self.attached([None])[1], "missing=false\n")

    def test_an_app_the_run_did_not_release_is_not_looked_at(self):
        _, outputs, _, asked = self.attached([], released="[]")
        self.assertEqual(outputs, "missing=false\n")
        asked.assert_not_called()

    def test_the_record_answers_when_it_notes_the_packages_of_this_version(self):
        package = {"asset": "day-plan-appfair-android-material-unsigned.apk", "sha256": "ab" * 32, "size": 1}
        _, outputs, _, asked = self.attached([], record={"tag": "v1.0.2", "packages": {"android-material": package}})
        self.assertEqual(outputs, "missing=false\n")
        asked.assert_not_called()
        _, outputs, summary, asked = self.attached([], record={"tag": "v1.0.2", "packages": {}})
        self.assertEqual(outputs, "missing=true\n")
        self.assertIn("`Day-Plan` v1.0.2 has no installable Android package", summary)
        asked.assert_not_called()
        # A record for the version before, or one that notes nothing, leaves the release to be asked.
        for record in ({"tag": "v1.0.1", "packages": {}}, {"tag": "v1.0.2"}):
            _, outputs, _, asked = self.attached([["day-plan-appfair-android-material-unsigned.apk"]], record=record)
            self.assertEqual(outputs, "missing=false\n")
            asked.assert_called_once()


class AnnounceTests(unittest.TestCase):
    """`announce` tells the catalog's service that the record changed, and never fails."""

    def announce(self, token="job-token", answer=(202, '{"asked":"appfair/appfair.net"}'), state='{"updated": "2026-12-09T18:01:10Z", "apps": {}}'):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "published.json"
            if state is not None:
                file.write_text(state)
            was = {key: os.environ.pop(key, None) for key in ("GITHUB_ACTIONS", "CATALOG_SERVICE")}
            try:
                out = io.StringIO()
                with patch.object(catalog, "STATE", file), \
                        patch.object(catalog, "job_token", return_value=token) as asked, \
                        patch.object(catalog, "post_json", return_value=answer) as sent, \
                        contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = catalog.cmd_announce(catalog.argparse.Namespace())
            finally:
                os.environ.update({key: value for key, value in was.items() if value is not None})
            return code, out.getvalue(), asked, sent

    def test_it_sends_the_time_of_the_record_under_the_jobs_own_token(self):
        code, said, asked, sent = self.announce()
        self.assertEqual(code, 0)
        asked.assert_called_once_with("https://api.appfair.cloud")
        sent.assert_called_once_with(
            "https://api.appfair.cloud/v1/recorded", {"updated": "2026-12-09T18:01:10Z"}, "job-token")
        self.assertIn("the catalog is being rebuilt", said)
        self.assertNotIn("::warning::", said)

    def test_a_job_without_a_token_warns_and_sends_nothing(self):
        code, said, _, sent = self.announce(token=None)
        self.assertEqual(code, 0)
        sent.assert_not_called()
        self.assertIn("::warning::", said)
        self.assertIn("id-token: write", said)

    def test_a_service_that_refuses_or_cannot_be_reached_is_a_warning(self):
        for answer in ((400, '{"error":"token is from someone/else"}'), (0, "timed out"), (200, "{}")):
            code, said, _, _ = self.announce(answer=answer)
            self.assertEqual(code, 0)
            self.assertIn("::warning::", said)
            self.assertIn("within about a quarter of an hour", said)
        self.assertIn("token is from someone/else", self.announce(answer=(400, '{"error":"token is from someone/else"}'))[1])

    def test_a_record_that_cannot_be_read_is_a_warning(self):
        for state in (None, "not json", '{"apps": {}}'):
            code, said, asked, sent = self.announce(state=state)
            self.assertEqual(code, 0)
            self.assertIn("::warning::", said)
            asked.assert_not_called()
            sent.assert_not_called()

    def test_the_token_is_asked_for_as_the_runner_offers_it(self):
        from unittest.mock import patch
        was = {key: os.environ.pop(key, None) for key in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN")}
        try:
            self.assertIsNone(catalog.job_token("https://api.appfair.cloud"))
            os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] = "https://runner.example/token?api-version=2"
            os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"] = "runner-secret"
            answer = io.BytesIO(b'{"value": "signed.oidc.token"}')
            answer.__enter__ = lambda *_: answer
            answer.__exit__ = lambda *_: False
            with patch("urllib.request.urlopen", return_value=answer) as opened:
                self.assertEqual(catalog.job_token("https://api.appfair.cloud"), "signed.oidc.token")
            request = opened.call_args.args[0]
            self.assertEqual(request.full_url, "https://runner.example/token?api-version=2&audience=https://api.appfair.cloud")
            self.assertEqual(request.get_header("Authorization"), "Bearer runner-secret")
            with patch("urllib.request.urlopen", side_effect=OSError("no route")):
                self.assertIsNone(catalog.job_token("https://api.appfair.cloud"))
        finally:
            for key in ("ACTIONS_ID_TOKEN_REQUEST_URL", "ACTIONS_ID_TOKEN_REQUEST_TOKEN"):
                os.environ.pop(key, None)
            os.environ.update({key: value for key, value in was.items() if value is not None})


class ScreenshotPreviewTests(unittest.TestCase):
    def shot(self, prefix="", digest="release", **extra):
        # Synthetic index entries, not bundled app resources.
        path = prefix + "gallery/ios-uikit/iphone/light/home.png"
        return {"path": path, "sha256": digest, "url": "https://example.test/" + path,
                "platform": "ios-uikit", "device": "iphone", "locale": "en", "theme": "light",
                "shot": "home", "title": 'Home " & <play>', **extra}

    def index(self, shots):
        return {"screenshots": shots, "listings": {"ios-uikit": {"stores": {
            "apple-app-store": {"iphone": {"en": [{"shot": "home", "theme": "light"}]}}
        }}}}

    def test_channel_paths_prefer_the_release_channel_without_checking_hashes(self):
        release = self.index([self.shot()])
        site = self.index([self.shot(digest="new-build"), self.shot("main/")])
        shown = catalog.viewable(release, site)["screenshots"][0]
        self.assertEqual(shown["url"], "https://example.test/gallery/ios-uikit/iphone/light/home.png")
        self.assertTrue(shown["website_preview"])
        self.assertNotIn("website_preview", release["screenshots"][0])

    def test_changed_bytes_render_a_labeled_linked_preview(self):
        shown = catalog.viewable(self.index([self.shot()]), self.index([self.shot("main/", "optimized")]))
        section = catalog.screenshot_section(shown, "https://example.test/gallery.json",
                                            artifact=("listing-App", "https://example.test/artifact"))
        self.assertIn('<a href="https://example.test/main/gallery/', section)
        self.assertIn('<img src="https://example.test/main/gallery/', section)
        self.assertIn('title="Website preview; may differ from the submitted release"', section)
        self.assertIn("1 image(s) are website previews", section)
        self.assertIn("Review the listing artifact below", section)
        self.assertIn("Home &quot; &amp; &lt;play&gt;", section)

    def test_missing_and_other_device_captures_are_not_substituted(self):
        other = self.shot("main/")
        other["path"] = other["path"].replace("iphone", "ipad")
        for site in (None, self.index([other])):
            shown = catalog.viewable(self.index([self.shot()]), site)
            self.assertNotIn("url", shown["screenshots"][0])
            self.assertIn("<code>Home &quot; &amp; &lt;play&gt;</code>",
                          catalog.screenshot_section(shown, "https://example.test/gallery.json"))

    def test_no_checksums_cannot_claim_an_exact_capture(self):
        shown = catalog.viewable(self.index([self.shot(digest=None)]),
                                 self.index([self.shot("prerelease/", None)]))
        self.assertTrue(shown["screenshots"][0]["website_preview"])

    def test_site_gallery_reads_all_channels_even_when_release_is_missing(self):
        from unittest.mock import patch
        app = catalog.catalog()[0]
        with patch.object(catalog, "site_host", return_value="https://example.test"), \
                patch.object(catalog, "fetch_json", side_effect=[(404, None), (200, self.index([self.shot("prerelease/")])),
                                                               (200, self.index([self.shot("main/")]))]) as fetch:
            site = catalog.site_gallery(app, "fixture-commit")
        self.assertEqual(len(site["screenshots"]), 2)
        self.assertEqual([c.args[0] for c in fetch.call_args_list],
                         ["https://example.test/" + p for p in catalog.GALLERY_PATHS])

    def test_folded_links_follow_the_published_gallery_channel(self):
        for channel in ("", "main/", "prerelease/"):
            with self.subTest(channel=channel):
                index = self.index([self.shot(channel)])
                index["site"] = "https://example.test"
                section = catalog.screenshot_section(index, "https://example.test/gallery.json", budget=1)
                self.assertIn(f"[open the gallery](https://example.test/en/{channel}gallery/)", section)
                self.assertIn("App Store listing (iPhone, English)", section)
                self.assertNotIn("<img ", section)

    def test_invalid_image_urls_are_not_embedded(self):
        for url in ('javascript:alert(1)', 'https://[invalid'):
            site = self.index([self.shot(url=url)])
            self.assertNotIn("url", catalog.viewable(self.index([self.shot()]), site)["screenshots"][0])


if __name__ == "__main__":
    unittest.main()
