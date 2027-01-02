#!/usr/bin/env python3
"""Post observed store transitions to the registry PR that introduced each version.

Run without --post for a read-only preview. Only GitHub API calls use the job token.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "appfair/appfair-apps"
WORKFLOW = "store-status.yml"
FEED = "https://status.appfair.cloud/feed.atom"
ATOM = "{http://www.w3.org/2005/Atom}"
AF = "{https://status.appfair.cloud/ns/1}"
BOT = "github-actions[bot]"


def github(path: str, *, body: str | None = None, pages: bool = False):
    args = ["gh", "api", f"repos/{REPO}/{path}"]
    if pages:
        args.extend(["--paginate", "--slurp"])
    if body is not None:
        args.extend(["--method", "POST", "--input", "-"])
    data = None if body is None else json.dumps({"body": body})
    result = json.loads(subprocess.check_output(args, input=data, text=True))
    return [item for page in result for item in page] if pages else result


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)


def instant(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def start_time() -> datetime:
    # Never replay events from before activation. Overlap the last successful
    # poll to allow for feed caching, delayed observations and a pending merge.
    added = git("log", "--first-parent", "-1", "--diff-filter=A", "--format=%ct",
                "--", f".github/workflows/{WORKFLOW}")
    activated = datetime.fromtimestamp(int(added), timezone.utc)
    runs = github(f"actions/workflows/{WORKFLOW}/runs?branch=main&status=success&per_page=1")["workflow_runs"]
    if not runs:
        return activated
    return max(activated, instant(runs[0]["created_at"]) - timedelta(hours=6))


@dataclass(frozen=True)
class Notice:
    event: int
    app: str
    store: str
    version: str
    message: str

    @property
    def marker(self) -> str:
        return f"<!-- appfair-store:{self.event}:{self.store}:{self.app}:v{self.version} -->"


def parse_notice(event: int, element: ET.Element) -> Notice:
    app, store, version = (element.attrib[k] for k in ("app", "store", "version"))
    message = element.text or ""
    # Only the English resource's plain sentence and the one canonical link
    # may reach GitHub. Never forward feed titles, PR content, mentions or HTML.
    if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,38}", app)
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9.-]+)?", version)
            or store not in ("apple", "play") or len(version) > 80
            or not re.fullmatch(r"[A-Z_]{1,64}", element.get("state", ""))):
        raise ValueError("Invalid store transition")
    label = "the Apple App Store" if store == "apple" else "Google Play"
    pattern = (re.escape(f"The {app} v{version} submission for {label} has transitioned to ")
               + r"“[a-zA-Z, ]{1,64}”\. \[View status\]"
               + re.escape(f"(https://status.appfair.cloud/#{app})."))
    if len(element) or not re.fullmatch(pattern, message):
        raise ValueError("Invalid store comment")
    return Notice(event, app, store, version, message)


def read_feed(url: str) -> bytes:
    request = urllib.request.Request(url, headers={
        "Accept-Language": "en", "Accept": "application/atom+xml",
        "User-Agent": f"App-Fair-Store-Status/1.0 (+https://github.com/{REPO})",
    })
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.geturl() != url or response.headers.get_content_type() != "application/atom+xml":
            raise ValueError("Unexpected status feed response")
        content = response.read(2_000_001)
    if len(content) > 2_000_000 or b"<!DOCTYPE" in content:
        raise ValueError("Invalid Atom response")
    return content


def notices(since: datetime) -> list[Notice]:
    result = []
    url = FEED
    previous = None
    while True:
        data = read_feed(url)
        feed = ET.fromstring(data)
        if feed.get(AF + "version") != "1":
            raise ValueError("Store transition feed unavailable")
        if feed.tag != ATOM + "feed" or feed.findtext(ATOM + "id") != FEED:
            raise ValueError("Wrong Atom feed")
        for entry in feed.findall(ATOM + "entry"):
            match = re.fullmatch(re.escape(FEED) + r"#([1-9][0-9]*)", entry.findtext(ATOM + "id", ""))
            if not match or (previous is not None and int(match[1]) >= previous):
                raise ValueError("Unexpected feed order")
            previous = int(match[1])
            if instant(entry.findtext(ATOM + "updated", "")) < since:
                return sorted(result, key=lambda n: n.event)
            result.extend(parse_notice(previous, item) for item in entry.findall(AF + "transition"))
        if feed.find(ATOM + "link[@rel='next']") is None:
            return sorted(result, key=lambda n: n.event)
        if not previous or url == f"{FEED}?before={previous}":
            raise ValueError("Invalid feed pagination")
        url = f"{FEED}?before={previous}"


@cache
def source_pr(app: str, version: str) -> int | None:
    # Follow main, including squash merges. Titles and the latest catalog tag
    # can refer to a different version. Ignore reformatting of an unchanged tag.
    log = git("log", "--first-parent", "--diff-merges=first-parent", "--format=%H",
              "-p", "-U0", "--no-renames", "--", f"apps/{app}.yaml")
    tag = re.compile(r"""^([+-])tag:[ \t]*["']?v""" + re.escape(version) + r"""["']?[ \t]*(?:#.*)?$""", re.M)
    for commit in re.split(r"(?=^[a-f0-9]{40}$)", log, flags=re.M):
        if set(tag.findall(commit)) != {"+"}:
            continue
        sha = commit.splitlines()[0]
        if not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise ValueError("Invalid registry commit")
        pulls = github(f"commits/{sha}/pulls?per_page=100", pages=True)
        matches = [p["number"] for p in pulls if p["merged_at"] and p["merge_commit_sha"] == sha
                   and p["base"]["ref"] == "main" and p["base"]["repo"]["full_name"] == REPO]
        return matches[0] if len(matches) == 1 else None
    return None


def deliver(items: list[Notice], post: bool) -> None:
    existing = {}
    failed = set()
    for item in items:
        submission = (item.app, item.version)
        if submission in failed:
            continue
        try:
            pr = source_pr(*submission)
            if not pr:
                print(f"No verified merged PR for {item.app} v{item.version}, event {item.event}")
                continue
            endpoint = f"issues/{pr}/comments"
            if pr not in existing:
                comments = github(endpoint + "?per_page=100", pages=True)
                existing[pr] = {c["body"].splitlines()[-1] for c in comments
                                if (c.get("user") or {}).get("login") == BOT and c.get("body")}
            if item.marker in existing[pr]:
                continue
            print(f"#{pr} {item.message}")
            if post:
                github(endpoint, body=f"{item.message}\n\n{item.marker}")
            existing[pr].add(item.marker)
        except (subprocess.CalledProcessError, OSError, json.JSONDecodeError):
            # Keep later changes to this submission in order. A failed run does
            # not advance the next poll's cutoff, even if other PRs succeeded.
            print(f"Failed to process {item.app} v{item.version}, event {item.event}")
            failed.add(submission)
    if failed:
        raise RuntimeError(f"Could not process {len(failed)} submission(s)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--post", action="store_true", help="send comments from the main branch workflow")
    parser.add_argument("--since", type=instant, help="UTC preview start time (default: last day)")
    args = parser.parse_args()
    if args.post:
        if (args.since or os.getenv("GITHUB_REPOSITORY") != REPO or os.getenv("GITHUB_REF") != "refs/heads/main"
                or os.getenv("GITHUB_EVENT_NAME") not in ("schedule", "workflow_dispatch") or not os.getenv("GH_TOKEN")):
            parser.error("Posting is restricted to the registry workflow")
        since = start_time()
    else:
        since = args.since or datetime.now(timezone.utc) - timedelta(days=1)
    deliver(notices(since), args.post)


if __name__ == "__main__":
    main()
