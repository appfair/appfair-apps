"""Synthetic feed, Git history and API responses. Never posts to GitHub."""

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import patch

import store_status as status


SHA = "a" * 40
NEWER = "b" * 40
DIFF = f"""{NEWER}
-tag: v2.1.4
+tag: v2.1.5
{SHA}
-tag: v2.0.0
+tag: 'v2.1.4' # release
"""
PR = {"merged_at": "2027-01-01", "merge_commit_sha": SHA, "number": 74,
      "base": {"ref": "main", "repo": {"full_name": status.REPO}}}
MESSAGE = ("The Net-Skip v2.1.4 submission for the Apple App Store has transitioned to “In Review”. "
           "[View status](https://status.appfair.cloud/#Net-Skip).")
ITEM = status.Notice(24, "Net-Skip", "apple", "2.1.4", MESSAGE)
SINCE = status.instant("2027-01-01T00:00:00Z")


def feed(ids, more=False):
    entries = "".join(f"""
        <entry><id>{status.FEED}#{i}</id><updated>2027-01-01T{i - 10:02}:00:00Z</updated>
          <title>Untrusted PR title @somebody</title>
          <af:transition app="Net-Skip" store="apple" version="2.1.4" state="IN_REVIEW">{MESSAGE}</af:transition>
        </entry>""" for i in ids)
    link = '<link rel="next" href="https://other.invalid/"/>' if more else ''
    return (f'<feed xmlns="{status.ATOM[1:-1]}" xmlns:af="{status.AF[1:-1]}" af:version="1">'
            f'<id>{status.FEED}</id>{link}{entries}</feed>').encode()


class StoreComments(unittest.TestCase):
    def setUp(self):
        status.source_pr.cache_clear()
        self.addCleanup(status.source_pr.cache_clear)

    def test_reads_only_structured_changes_oldest_first_without_following_external_links(self):
        with patch.object(status, "read_feed", side_effect=[feed([25, 24], True), feed([23, 22])]) as read:
            items = status.notices(status.instant("2027-01-01T13:00:00Z"))
            self.assertEqual([i.event for i in items], [23, 24, 25])
            self.assertEqual(items[1], ITEM)
            self.assertNotEqual(items[0].marker, ITEM.marker)
            self.assertEqual(read.call_args.args[0], status.FEED + "?before=24")

    def test_rejects_malformed_data_mentions_and_unexpected_links(self):
        for raw in (feed([24, 24]), feed([24]).replace(b'af:version="1"', b''),
                    feed([24]).replace(b'app="Net-Skip"', b'app="../trick"'),
                    feed([24]).replace(b"View status", b"@org/team"),
                    feed([24]).replace(b"cloud/#Net-Skip", b"cloud.attacker/#Net-Skip")):
            with self.subTest(raw=raw), patch.object(status, "read_feed", return_value=raw):
                with self.assertRaises(ValueError):
                    status.notices(SINCE)

    def test_match_requires_the_exact_manifest_tag_and_one_verified_merge(self):
        for log, pulls in [(DIFF, [PR]), (DIFF, []), (DIFF, [PR, PR]), (DIFF, [dict(PR, merged_at=None)]),
                           (DIFF, [dict(PR, merge_commit_sha=NEWER)]),
                           (DIFF, [dict(PR, base={"ref":"main", "repo":{"full_name":"fork/apps"}})]),
                           (DIFF.replace("2.1.4", "2.1.40"), [PR]),
                           (DIFF.replace("-tag: v2.0.0", "-tag: v2.1.4"), [PR])]:
            with self.subTest(log=log, pulls=pulls), patch.object(status, "git", return_value=log) as git, \
                    patch.object(status, "github", return_value=pulls) as github:
                status.source_pr.cache_clear()
                result = status.source_pr("Net-Skip", "2.1.4")
                self.assertEqual(result, 74 if log == DIFF and pulls == [PR] else None)
                self.assertEqual(git.call_args.args[-1], "apps/Net-Skip.yaml")
                if github.called:
                    github.assert_called_once_with(f"commits/{SHA}/pulls?per_page=100", pages=True)

    @patch.object(status, "source_pr", return_value=74)
    def test_retries_after_lost_response_and_ignores_copied_markers_by_others(self, _):
        comments = [{"user": {"login": "someone"}, "body": ITEM.marker}]
        def api(path, body=None, pages=False):
            if not body:
                self.assertTrue(pages)
                return comments
            self.assertEqual(path, "issues/74/comments")
            comments.append({"user": {"login": status.BOT}, "body": body})
            raise OSError("connection lost")
        with patch.object(status, "github", side_effect=api):
            status.deliver([ITEM], post=False)
            self.assertEqual(len(comments), 1)
            with self.assertRaises(RuntimeError):
                status.deliver([ITEM], post=True)
            status.deliver([ITEM], post=True)
            self.assertEqual(len(comments), 2)
            self.assertEqual(comments[-1]["body"], MESSAGE + "\n\n" + ITEM.marker)

    def test_failure_preserves_order_without_blocking_other_submissions(self):
        calls = []

        def api(path, body=None, pages=False):
            if not body:
                return []
            calls.append(path)
            if path == "issues/74/comments":
                raise OSError("connection lost")

        other = replace(ITEM, event=26, app="Other-App", message=MESSAGE.replace("Net-Skip", "Other-App"))
        with patch.object(status, "github", side_effect=api), \
                patch.object(status, "source_pr", side_effect=lambda app, version: 74 if app == "Net-Skip" else 75):
            with self.assertRaises(RuntimeError):
                status.deliver([ITEM, replace(ITEM, event=25), other], post=True)
        self.assertEqual(calls, ["issues/74/comments", "issues/75/comments"])

    def test_watermark_is_before_last_success_and_never_before_activation(self):
        with patch.object(status, "git", return_value=str(int(SINCE.timestamp()))), \
                patch.object(status, "github") as github:
            github.return_value = {"workflow_runs": []}
            self.assertEqual(status.start_time(), SINCE)
            github.return_value = {"workflow_runs": [{"created_at": "2027-01-01T01:00:00Z"}]}
            self.assertEqual(status.start_time(), SINCE)
            github.return_value = {"workflow_runs": [{"created_at": "2027-01-02T01:00:00Z"}]}
            self.assertEqual(status.start_time(), datetime(2027, 1, 1, 19, tzinfo=timezone.utc))
            self.assertIn("status=success", github.call_args.args[0])

    def test_cannot_enable_post_locally_or_from_a_fork(self):
        with patch("sys.argv", ["store_status.py", "--post"]), patch.dict("os.environ", {}, clear=True), \
                patch("sys.stderr"), self.assertRaises(SystemExit):
            status.main()
