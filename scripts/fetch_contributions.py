#!/usr/bin/env python3
"""
Refresh data/contributions.json and data/repos.json from the GitHub GraphQL API.

    GH_TOKEN=$(gh auth token) python scripts/fetch_contributions.py     # locally
    (the scheduled Action passes GITHUB_TOKEN as GH_TOKEN)

The window runs from the first day of the month 11 months ago to today, so the
monthly chart always has twelve months (the oldest one complete) and the
heatmap and the chart agree. The GraphQL limit for one request is one year.

Private contributions are only counted if the token is a personal access token
of the profile owner with `read:user`; the default Action token sees public
activity only.
"""
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

LOGIN = os.environ.get("PROFILE_LOGIN", "Mohamedazizblaidi")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
DATA = Path(__file__).resolve().parent.parent / "data"

QUERY = """
query($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
    pinnedItems(first: 6, types: REPOSITORY) {
      nodes { ... on Repository { ...R } }
    }
    repositories(first: 6, privacy: PUBLIC, isFork: false, ownerAffiliations: OWNER,
                 orderBy: {field: STARGAZERS, direction: DESC}) {
      nodes { ...R }
    }
  }
}
fragment R on Repository {
  name description url stargazerCount forkCount
  primaryLanguage { name color }
}
"""


def gql(variables: dict) -> dict:
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": QUERY, "variables": variables}).encode(),
        headers={"Authorization": f"bearer {TOKEN}", "Content-Type": "application/json",
                 "User-Agent": "profile-cards"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if out.get("errors"):
        sys.exit(f"GraphQL error: {out['errors']}")
    return out["data"]["user"]


def repo_row(n: dict) -> dict:
    lang = n.get("primaryLanguage") or {}
    return {"name": n["name"], "description": n.get("description") or "",
            "url": n["url"], "stars": n["stargazerCount"], "forks": n["forkCount"],
            "language": lang.get("name"), "color": lang.get("color")}


def main():
    if not TOKEN:
        sys.exit("Set GH_TOKEN (locally: GH_TOKEN=$(gh auth token) python scripts/fetch_contributions.py)")
    today = dt.datetime.now(dt.timezone.utc).date()
    y, m = today.year, today.month - 11
    if m <= 0:
        m, y = m + 12, y - 1
    start = dt.date(y, m, 1)

    user = gql({"login": LOGIN, "from": f"{start}T00:00:00Z", "to": f"{today}T23:59:59Z"})
    cal = user["contributionsCollection"]["contributionCalendar"]
    days = [{"date": d["date"], "count": d["contributionCount"]}
            for w in cal["weeks"] for d in w["contributionDays"]
            if start.isoformat() <= d["date"] <= today.isoformat()]

    nodes = [n for n in user["pinnedItems"]["nodes"] if n] or user["repositories"]["nodes"]
    repos = [repo_row(n) for n in nodes if n["name"].lower() != LOGIN.lower()]  # not the profile repo

    DATA.mkdir(exist_ok=True)
    (DATA / "contributions.json").write_text(json.dumps(
        {"login": LOGIN, "from": start.isoformat(), "to": today.isoformat(),
         "total": sum(d["count"] for d in days), "days": days}, indent=1))
    (DATA / "repos.json").write_text(json.dumps(repos, indent=1))
    print(f"{len(days)} days, {sum(d['count'] for d in days)} contributions, {len(repos)} repos")


if __name__ == "__main__":
    main()
