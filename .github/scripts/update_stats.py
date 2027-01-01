#!/usr/bin/env python3
"""Refresh live GitHub stats and heatmap inside k9ddo profile SVGs."""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import sys
import urllib.request

USERNAME = os.environ.get("GITHUB_USERNAME", "k9ddo")
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
ROOT = pathlib.Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"

PALETTES = {
    "contributions.svg": ("#1D1D1B", "#233633", "#2F5951", "#488C7F", "#6FC2B2"),
    "contributions-light.svg": ("#E7E3DA", "#C7E4DD", "#92C7BC", "#529D8E", "#2E7D6F"),
}

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}


def graphql(query: str, variables: dict | None = None) -> dict:
    if not TOKEN:
        raise RuntimeError("GITHUB_TOKEN or GH_TOKEN is required")
    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"bearer {TOKEN}",
            "Content-Type": "application/json",
            "User-Agent": f"{USERNAME}-readme-updater",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("errors"):
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return data["data"]


def fetch_calendar(username: str) -> tuple[int, list[dict]]:
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                contributionLevel
                date
              }
            }
          }
        }
      }
    }
    """
    cal = graphql(query, {"login": username})["user"]["contributionsCollection"]["contributionCalendar"]
    return int(cal["totalContributions"]), cal["weeks"]


def fetch_external_merged_prs(username: str, since_date: str) -> int:
    search_query = f"author:{username} is:pr is:merged merged:>={since_date}"
    query = """
    query($q: String!, $cursor: String) {
      search(query: $q, type: ISSUE, first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          ... on PullRequest {
            repository { nameWithOwner }
          }
        }
      }
    }
    """
    prefix = f"{username.lower()}/"
    cursor = None
    external = 0
    while True:
        res = graphql(query, {"q": search_query, "cursor": cursor})["search"]
        for node in res["nodes"]:
            repo = (node.get("repository") or {}).get("nameWithOwner", "")
            if repo and not repo.lower().startswith(prefix):
                external += 1
        if not res["pageInfo"]["hasNextPage"]:
            break
        cursor = res["pageInfo"]["endCursor"]
    return external


def render_heatmap(weeks: list[dict], palette: tuple[str, ...]) -> str:
    cols = weeks[-40:]
    lines: list[str] = []
    for wi, week in enumerate(cols):
        x = 48.0 + wi * 13.7
        for di, day in enumerate(week["contributionDays"]):
            y = 86.0 + di * 13.7
            lvl = LEVEL_MAP.get(day.get("contributionLevel", "NONE"), 0)
            color = palette[lvl]
            if lvl >= 3:
                dur = 3.8 + ((wi + di) % 4) * 0.55
                begin = ((wi * 3 + di * 7) % 20) * 0.11
                lines.append(
                    f'    <rect x="{x:.1f}" y="{y:.1f}" width="10.5" height="10.5" rx="2.6" fill="{color}">'
                    f'<animate attributeName="opacity" values="0.72;1;0.72" dur="{dur:.2f}s" begin="{begin:.2f}s" repeatCount="indefinite"/></rect>'
                )
            else:
                lines.append(f'    <rect x="{x:.1f}" y="{y:.1f}" width="10.5" height="10.5" rx="2.6" fill="{color}"/>')
    return "\n".join(lines)


def replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    new_text, count = re.subn(pattern, replacement, text, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for {label}, got {count}")
    return new_text


def update_hero(filename: str, total: int, ext_prs: int) -> bool:
    path = ASSETS / filename
    orig = path.read_text(encoding="utf-8")
    updated = replace_once(
        orig,
        r'(<text class="meta r4" x="866" y="312" text-anchor="end">)[^<]*(</text>)',
        rf"\g<1>{total:,} contributions · {ext_prs:,} merged PRs\g<2>",
        f"{filename} hero caption",
    )
    if updated != orig:
        path.write_text(updated, encoding="utf-8")
        return True
    return False


def update_contributions(filename: str, total: int, ext_prs: int, weeks: list[dict], snapshot: str) -> bool:
    path = ASSETS / filename
    orig = path.read_text(encoding="utf-8")
    updated = replace_once(
        orig,
        r'(<text class="stat" x="48" y="71">)[^<]*(</text>)',
        rf"\g<1>{total:,}\g<2>",
        f"{filename} total contributions",
    )
    updated = replace_once(
        updated,
        r'(<text class="eyebrow" x="648" y="42">)[^<]*(</text>)',
        rf"\g<1>{ext_prs:,} MERGED EXTERNAL PRs\g<2>",
        f"{filename} merged external PRs",
    )
    updated = replace_once(
        updated,
        r'(<text class="legend" x="546" y="9" text-anchor="end">)[^<]*(</text>)',
        rf"\g<1>Snapshot · {snapshot}\g<2>",
        f"{filename} snapshot date",
    )
    heatmap = render_heatmap(weeks, PALETTES[filename])
    updated = replace_once(
        updated,
        r"(<!-- Real GitHub contribution heatmap -->\r?\n).*?(\r?\n\s*<!-- Subtle legend -->)",
        rf"\g<1>{heatmap}\g<2>",
        f"{filename} heatmap grid",
    )
    if updated != orig:
        path.write_text(updated, encoding="utf-8")
        return True
    return False


def main() -> int:
    today = dt.datetime.now(dt.timezone.utc).date()
    since = (today - dt.timedelta(days=365)).isoformat()
    snapshot = today.strftime("%b %Y")

    total, weeks = fetch_calendar(USERNAME)
    ext_prs = fetch_external_merged_prs(USERNAME, since)

    changed = []
    for hero in ("hero.svg", "hero-light.svg"):
        if update_hero(hero, total, ext_prs):
            changed.append(hero)
    for contrib in ("contributions.svg", "contributions-light.svg"):
        if update_contributions(contrib, total, ext_prs, weeks, snapshot):
            changed.append(contrib)

    print(f"Stats: {total:,} contributions | {ext_prs:,} external merged PRs (since {since}) | snapshot={snapshot}")
    print(f"Updated: {', '.join(changed) if changed else 'none (already up to date)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
