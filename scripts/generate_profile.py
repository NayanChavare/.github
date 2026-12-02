#!/usr/bin/env python3
"""
Generate animated profile SVGs and an organization commit ledger for NayanChavare/.github.

Uses GitHub GraphQL exclusively (fast, batched, minimal rate-limit impact):
  1. contributionsCollection across all contribution years (default-branch commits,
     restricted/private counts, PRs, issues, and daily contribution calendar).
  2. Batched repository refs/heads history(author: {id}) across all contributed and
     organization repositories so commits on non-default branches (16-qpr2, 17, calcite, etc.)
     are accurately captured and deduplicated by commit OID.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "NayanChavare")
ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "profile" / "assets"
README_PATH = ROOT / "profile" / "README.md"

ORG_META = {
    "TheCloverProject-Asteroids": {
        "role": "Official Maintainer (Nothing Phone 3a/3a Pro)",
        "color": "#ff2a4d",
    },
    "Asteroids-AOSPA": {
        "role": "Paranoid Android (AOSPA) Bringup",
        "color": "#38bdf8",
    },
    "fruity-aospa": {
        "role": "Shared HAL & Device Engineering",
        "color": "#34d399",
    },
    "TheCloverProject-Devices": {
        "role": "Official Clover Device Trees",
        "color": "#a78bfa",
    },
    "The-Clover-Project": {
        "role": "ROM Core & Official Updates",
        "color": "#f59e0b",
    },
    "Zenith-KRMU": {
        "role": "University Team Projects",
        "color": "#ec4899",
    },
}
DEFAULT_COLORS = ["#38bdf8", "#34d399", "#a78bfa", "#f59e0b", "#ec4899", "#22d3ee"]


def get_token() -> str:
    tok = os.environ.get("GH_PROFILE_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if tok:
        return tok.strip()
    return subprocess.check_output(["gh", "auth", "token"], text=True).strip()


class GitHubClient:
    def __init__(self, token: str) -> None:
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "NayanChavare-Profile-Generator",
        }

    def graphql(self, query: str) -> dict:
        req = urllib.request.Request(
            "https://api.github.com/graphql",
            data=json.dumps({"query": query}).encode("utf-8"),
            headers=self.headers,
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if "errors" in payload and not payload.get("data"):
            raise RuntimeError(f"GraphQL error: {payload['errors']}")
        return payload["data"]


def fetch_org_repo_list(client: GitHubClient, org: str) -> list[dict]:
    repos: list[dict] = []
    cursor = None
    while True:
        after = f', after: "{cursor}"' if cursor else ""
        q = f"""
        query {{
          organization(login: "{org}") {{
            repositories(first: 100{after}, orderBy: {{field: PUSHED_AT, direction: DESC}}) {{
              pageInfo {{ hasNextPage endCursor }}
              nodes {{
                nameWithOwner
                name
                url
                isPrivate
                description
                pushedAt
                primaryLanguage {{ name }}
                owner {{ login }}
              }}
            }}
          }}
        }}
        """
        try:
            data = client.graphql(q).get("organization")
        except Exception:
            break
        if not data:
            break
        conn = data["repositories"]
        repos.extend(conn["nodes"])
        if not conn["pageInfo"]["hasNextPage"]:
            break
        cursor = conn["pageInfo"]["endCursor"]
    return repos


def fetch_branch_commits_batch(
    client: GitHubClient, repo_names: list[str], user_id: str, since_iso: str
) -> dict[str, tuple[int, dict[str, int]]]:
    """Batch GraphQL query for branch commit counts & OIDs across repos."""
    results: dict[str, tuple[int, dict[str, int]]] = {}
    batch_size = 10

    def run_chunk(chunk: list[str]) -> dict | None:
        aliases = []
        for idx, nwo in enumerate(chunk):
            owner, name = nwo.split("/", 1)
            aliases.append(
                f"""
                r{idx}: repository(owner: "{owner}", name: "{name}") {{
                  nameWithOwner
                  refs(refPrefix: "refs/heads/", first: 40) {{
                    nodes {{
                      name
                      target {{
                        ... on Commit {{
                          history(first: 100, since: "{since_iso}", author: {{ id: "{user_id}" }}) {{
                            totalCount
                            pageInfo {{ hasNextPage endCursor }}
                            nodes {{ oid }}
                          }}
                        }}
                      }}
                    }}
                  }}
                }}
                """
            )
        q = "query {\n" + "\n".join(aliases) + "\n}"
        try:
            return client.graphql(q)
        except Exception:
            return None

    for i in range(0, len(repo_names), batch_size):
        chunk = repo_names[i : i + batch_size]
        data = run_chunk(chunk)
        if data is None and len(chunk) > 1:
            # Fallback to single-repo queries if a batch fails
            for single in chunk:
                sdata = run_chunk([single])
                if sdata and sdata.get("r0"):
                    _collect_repo_refs(client, single, sdata["r0"], user_id, since_iso, results)
            continue
        if not data:
            continue

        for idx, nwo in enumerate(chunk):
            repo_data = data.get(f"r{idx}")
            if repo_data:
                _collect_repo_refs(client, nwo, repo_data, user_id, since_iso, results)

    return results


def _collect_repo_refs(
    client: GitHubClient,
    nwo: str,
    repo_data: dict,
    user_id: str,
    since_iso: str,
    results: dict[str, tuple[int, dict[str, int]]],
) -> None:
    if not repo_data.get("refs"):
        return
    seen_oids: set[str] = set()
    by_branch: dict[str, int] = {}
    max_single_branch = 0

    for ref in repo_data["refs"]["nodes"]:
        hist = (ref.get("target") or {}).get("history")
        if not hist:
            continue
        cnt = hist["totalCount"]
        if cnt == 0:
            continue
        bname = ref["name"]
        by_branch[bname] = cnt
        max_single_branch = max(max_single_branch, cnt)
        for node in hist["nodes"]:
            seen_oids.add(node["oid"])

        page_info = hist["pageInfo"]
        while page_info["hasNextPage"]:
            owner, name = nwo.split("/", 1)
            pq = f"""
            query {{
              repository(owner: "{owner}", name: "{name}") {{
                ref(qualifiedName: "refs/heads/{bname}") {{
                  target {{
                    ... on Commit {{
                      history(first: 100, after: "{page_info['endCursor']}", since: "{since_iso}", author: {{ id: "{user_id}" }}) {{
                        pageInfo {{ hasNextPage endCursor }}
                        nodes {{ oid }}
                      }}
                    }}
                  }}
                }}
              }}
            }}
            """
            pdata = client.graphql(pq)["repository"]["ref"]["target"]["history"]
            for node in pdata["nodes"]:
                seen_oids.add(node["oid"])
            page_info = pdata["pageInfo"]

    results[nwo] = (max(len(seen_oids), max_single_branch), by_branch)


def collect_data(client: GitHubClient) -> dict:
    user_info = client.graphql(
        f"""
        query {{
          user(login: "{USERNAME}") {{
            id
            name
            login
            bio
            createdAt
            followers {{ totalCount }}
            following {{ totalCount }}
            contributionsCollection {{
              contributionYears
            }}
          }}
        }}
        """
    )["user"]

    user_id = user_info["id"]
    years = sorted(user_info["contributionsCollection"]["contributionYears"])

    yearly_blocks = "\n".join(
        f"""
        y{yr}: contributionsCollection(from: "{yr}-01-01T00:00:00Z", to: "{yr}-12-31T23:59:59Z") {{
          totalCommitContributions
          restrictedContributionsCount
          totalPullRequestContributions
          totalIssueContributions
          totalRepositoryContributions
          commitContributionsByRepository(maxRepositories: 100) {{
            repository {{
              nameWithOwner
              name
              isPrivate
              url
              description
              primaryLanguage {{ name }}
              owner {{ login }}
            }}
            contributions {{ totalCount }}
          }}
          contributionCalendar {{
            totalContributions
            weeks {{
              contributionDays {{
                date
                contributionCount
              }}
            }}
          }}
        }}
        """
        for yr in years
    )

    full = client.graphql(f'query {{ user(login: "{USERNAME}") {{ {yearly_blocks} }} }}')["user"]

    total_public_commits = 0
    total_restricted = 0
    total_prs = 0
    total_issues = 0
    total_cal_contribs = 0
    calendar_days: dict[str, int] = {}
    repos_map: dict[str, dict] = {}

    for yr in years:
        block = full[f"y{yr}"]
        total_public_commits += block["totalCommitContributions"]
        total_restricted += block["restrictedContributionsCount"]
        total_prs += block["totalPullRequestContributions"]
        total_issues += block["totalIssueContributions"]
        total_cal_contribs += block["contributionCalendar"]["totalContributions"]

        for week in block["contributionCalendar"]["weeks"]:
            for day in week["contributionDays"]:
                dt = day["date"]
                calendar_days[dt] = max(calendar_days.get(dt, 0), day["contributionCount"])

        for item in block["commitContributionsByRepository"]:
            repo = item["repository"]
            nwo = repo["nameWithOwner"]
            cnt = item["contributions"]["totalCount"]
            if nwo not in repos_map:
                repos_map[nwo] = {
                    "nwo": nwo,
                    "owner": repo["owner"]["login"],
                    "name": repo["name"],
                    "url": repo["url"],
                    "is_private": repo["isPrivate"],
                    "description": repo.get("description") or "",
                    "lang": (repo.get("primaryLanguage") or {}).get("name") or "",
                    "gql_commits": 0,
                    "live_commits": 0,
                    "branches": {},
                }
            repos_map[nwo]["gql_commits"] += cnt

    # Discover additional org repos (to catch commits exclusively on non-default branches)
    discovered_meta: dict[str, dict] = {}
    for org in ORG_META:
        for r in fetch_org_repo_list(client, org):
            nwo = r["nameWithOwner"]
            if org in ("TheCloverProject-Asteroids", "Asteroids-AOSPA", "Zenith-KRMU") or (
                (r.get("pushedAt") or "") >= "2025-01-01"
            ):
                discovered_meta[nwo] = r

    candidate_names = sorted(set(repos_map.keys()) | set(discovered_meta.keys()))
    since_iso = f"{years[0]}-01-01T00:00:00Z" if years else "2024-01-01T00:00:00Z"
    branch_stats = fetch_branch_commits_batch(client, candidate_names, user_id, since_iso)

    for nwo, (uniq_cnt, by_br) in branch_stats.items():
        if nwo not in repos_map:
            if uniq_cnt == 0:
                continue
            meta = discovered_meta[nwo]
            repos_map[nwo] = {
                "nwo": nwo,
                "owner": meta["owner"]["login"],
                "name": meta["name"],
                "url": meta["url"],
                "is_private": meta["isPrivate"],
                "description": meta.get("description") or "",
                "lang": (meta.get("primaryLanguage") or {}).get("name") or "",
                "gql_commits": 0,
                "live_commits": uniq_cnt,
                "branches": by_br,
            }
        else:
            repos_map[nwo]["live_commits"] = uniq_cnt
            repos_map[nwo]["branches"] = by_br

    orgs: dict[str, dict] = {}
    personal_gql = 0
    personal_live = 0
    personal_repos = []

    for r in repos_map.values():
        r["effective_commits"] = max(r["gql_commits"], r["live_commits"])
        if r["owner"] == USERNAME:
            personal_gql += r["gql_commits"]
            personal_live += r["live_commits"]
            personal_repos.append(r)
        else:
            o = orgs.setdefault(
                r["owner"],
                {
                    "login": r["owner"],
                    "gql_commits": 0,
                    "live_commits": 0,
                    "effective_commits": 0,
                    "repos": [],
                },
            )
            o["gql_commits"] += r["gql_commits"]
            o["live_commits"] += r["live_commits"]
            o["effective_commits"] += r["effective_commits"]
            o["repos"].append(r)

    for o in orgs.values():
        o["repos"].sort(key=lambda x: (-x["effective_commits"], -x["gql_commits"], x["name"]))

    sorted_orgs = sorted(
        orgs.values(),
        key=lambda o: (-max(o["gql_commits"], o["live_commits"]), -o["gql_commits"], o["login"]),
    )

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sorted_days = sorted((dt, cnt) for dt, cnt in calendar_days.items() if dt <= today_str)
    longest_streak = 0
    run = 0
    for _, cnt in sorted_days:
        if cnt > 0:
            run += 1
            longest_streak = max(longest_streak, run)
        else:
            run = 0

    current_streak = 0
    for dt, cnt in reversed(sorted_days):
        if cnt > 0:
            current_streak += 1
        elif dt == today_str:
            continue
        else:
            break

    active_days = sum(1 for _, cnt in sorted_days if cnt > 0)

    monthly: dict[str, int] = {}
    for dt, cnt in sorted_days:
        ym = dt[:7]
        monthly[ym] = monthly.get(ym, 0) + cnt
    last_12_months = sorted(monthly.items())[-12:]

    org_gql_total = sum(o["gql_commits"] for o in sorted_orgs)
    org_live_total = sum(o["live_commits"] for o in sorted_orgs)
    org_repo_count = sum(len(o["repos"]) for o in sorted_orgs)
    total_commits = total_public_commits + total_restricted

    return {
        "user": user_info,
        "years": years,
        "total_commits": total_commits,
        "total_public_commits": total_public_commits,
        "total_restricted": total_restricted,
        "total_prs": total_prs,
        "total_issues": total_issues,
        "total_cal_contribs": total_cal_contribs,
        "personal_gql": personal_gql,
        "personal_live": personal_live,
        "personal_repos": personal_repos,
        "org_gql_total": org_gql_total,
        "org_live_total": org_live_total,
        "org_repo_count": org_repo_count,
        "orgs": sorted_orgs,
        "all_org_repos": sorted(
            [r for o in sorted_orgs for r in o["repos"]],
            key=lambda x: (-x["effective_commits"], -x["gql_commits"], x["nwo"]),
        ),
        "longest_streak": longest_streak,
        "current_streak": current_streak,
        "active_days": active_days,
        "calendar_days": sorted_days,
        "last_12_months": last_12_months,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    }


def esc(val: str) -> str:
    return html.escape(val, quote=True)


def trunc(text: str, max_len: int) -> str:
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def render_hero_svg(stats: dict) -> str:
    total_commits = stats["total_commits"]
    org_commits = stats["org_gql_total"]
    org_count = len(stats["orgs"])
    total_repos = stats["org_repo_count"] + len(stats["personal_repos"])

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="250" viewBox="0 0 900 250" fill="none">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="900" y2="250" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#090c12"/>
      <stop offset="55%" stop-color="#0e131d"/>
      <stop offset="100%" stop-color="#12101a"/>
    </linearGradient>
    <linearGradient id="nameGrad" x1="0" y1="0" x2="420" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="60%" stop-color="#e2e8f0"/>
      <stop offset="100%" stop-color="#38bdf8"/>
    </linearGradient>
    <linearGradient id="accentSweep" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ff2a4d" stop-opacity="0"/>
      <stop offset="50%" stop-color="#ff2a4d" stop-opacity="0.9"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0"/>
    </linearGradient>
    <radialGradient id="redGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#ff2a4d" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#ff2a4d" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="cyanGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.18"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0"/>
    </radialGradient>
    <pattern id="dotGrid" width="18" height="18" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1" fill="#1e293b" opacity="0.65"/>
    </pattern>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
      @keyframes blink {{ 0%, 49% {{ opacity: 1; }} 50%, 100% {{ opacity: 0; }} }}
      @keyframes pulseDot {{ 0%, 100% {{ opacity: 1; transform: scale(1); }} 50% {{ opacity: 0.4; transform: scale(0.85); }} }}
      @keyframes glyph1 {{ 0%, 100% {{ opacity: 0.25; }} 25% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
      @keyframes glyph2 {{ 0%, 100% {{ opacity: 0.35; }} 50% {{ opacity: 1; }} 75% {{ opacity: 0.25; }} }}
      @keyframes glyph3 {{ 0%, 100% {{ opacity: 1; }} 45% {{ opacity: 0.25; }} 80% {{ opacity: 0.9; }} }}
      @keyframes floatRing {{ 0%, 100% {{ stroke-dashoffset: 0; }} 50% {{ stroke-dashoffset: 48; }} }}
      @keyframes slideIn {{ from {{ opacity: 0; transform: translateY(8px); }} to {{ opacity: 1; transform: translateY(0); }} }}
      .cursor {{ animation: blink 1.05s infinite; }}
      .live-dot {{ transform-origin: 48px 42px; animation: pulseDot 2s ease-in-out infinite; }}
      .g1 {{ animation: glyph1 2.8s ease-in-out infinite; }}
      .g2 {{ animation: glyph2 2.8s ease-in-out infinite 0.4s; }}
      .g3 {{ animation: glyph3 2.8s ease-in-out infinite 0.8s; }}
      .ring-dash {{ animation: floatRing 6s linear infinite; }}
      .hero-content {{ animation: slideIn 0.7s ease-out both; }}
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="248" rx="16" fill="url(#bgGrad)" stroke="#1f2937" stroke-width="1.5"/>
  <rect x="1" y="1" width="898" height="248" rx="16" fill="url(#dotGrid)"/>

  <circle cx="775" cy="115" r="130" fill="url(#redGlow)">
    <animate attributeName="r" values="120;145;120" dur="5s" repeatCount="indefinite"/>
  </circle>
  <circle cx="170" cy="60" r="110" fill="url(#cyanGlow)">
    <animate attributeName="r" values="100;125;100" dur="6s" repeatCount="indefinite"/>
  </circle>

  <rect x="-200" y="1" width="240" height="2.2" rx="1" fill="url(#accentSweep)">
    <animate attributeName="x" values="-240;900" dur="4.2s" repeatCount="indefinite"/>
  </rect>

  <g class="hero-content">
    <rect x="34" y="28" width="420" height="28" rx="14" fill="#131924" stroke="#263142" stroke-width="1"/>
    <circle cx="48" cy="42" r="4.5" fill="#ff2a4d" class="live-dot"/>
    <text x="61" y="46" class="mono" font-size="11" fill="#e2e8f0" letter-spacing="0.8">OFFICIAL MAINTAINER • @THE-CLOVER-PROJECT • ASTEROIDS</text>

    <text x="34" y="100" class="sans" font-size="35" font-weight="800" fill="url(#nameGrad)" letter-spacing="-0.5">Nayan Yogesh Chavare</text>

    <rect x="34" y="116" width="535" height="32" rx="8" fill="#0c111a" stroke="#1e293b"/>
    <text x="48" y="136" class="mono" font-size="12.5" fill="#34d399">$</text>
    <text x="62" y="136" class="mono" font-size="12.5" fill="#94a3b8">lunch clover_asteroids-userdebug &amp;&amp; mka bacon</text>
    <rect x="388" y="125" width="7.5" height="14" rx="1" fill="#38bdf8" class="cursor"/>

    <text x="34" y="172" class="sans" font-size="13.5" fill="#94a3b8">AOSP ROM &amp; Device Tree Maintainer • Linux Kernel (SM7635) • Kotlin &amp; Systems Dev</text>

    <g transform="translate(34, 192)">
      <rect x="0" y="0" width="136" height="30" rx="8" fill="#141923" stroke="#ff2a4d" stroke-opacity="0.45"/>
      <text x="12" y="19" class="mono" font-size="11.5" font-weight="700" fill="#ff6b81">{total_commits:,}</text>
      <text x="58" y="19" class="sans" font-size="11" fill="#cbd5e1">Commits</text>

      <rect x="146" y="0" width="152" height="30" rx="8" fill="#141923" stroke="#38bdf8" stroke-opacity="0.45"/>
      <text x="158" y="19" class="mono" font-size="11.5" font-weight="700" fill="#38bdf8">{org_commits:,}</text>
      <text x="196" y="19" class="sans" font-size="11" fill="#cbd5e1">Org Commits</text>

      <rect x="308" y="0" width="120" height="30" rx="8" fill="#141923" stroke="#34d399" stroke-opacity="0.45"/>
      <text x="320" y="19" class="mono" font-size="11.5" font-weight="700" fill="#34d399">{org_count}</text>
      <text x="338" y="19" class="sans" font-size="11" fill="#cbd5e1">GitHub Orgs</text>

      <rect x="438" y="0" width="126" height="30" rx="8" fill="#141923" stroke="#a78bfa" stroke-opacity="0.45"/>
      <text x="450" y="19" class="mono" font-size="11.5" font-weight="700" fill="#a78bfa">{total_repos}</text>
      <text x="476" y="19" class="sans" font-size="11" fill="#cbd5e1">Repos</text>
    </g>
  </g>

  <g transform="translate(755, 118)">
    <circle cx="0" cy="0" r="76" stroke="#1f2937" stroke-width="2" fill="none"/>
    <circle cx="0" cy="0" r="76" stroke="#38bdf8" stroke-width="2.5" stroke-dasharray="36 20 12 20" stroke-linecap="round" fill="none" class="ring-dash" opacity="0.75"/>
    <circle cx="0" cy="0" r="54" stroke="#273244" stroke-width="1.5" fill="#0b0f17"/>
    <path d="M -34 -24 A 42 42 0 0 1 34 -24" stroke="#f8fafc" stroke-width="5" stroke-linecap="round" fill="none" class="g1"/>
    <path d="M 38 14 A 42 42 0 0 1 -6 41" stroke="#ff2a4d" stroke-width="5" stroke-linecap="round" fill="none" class="g2"/>
    <path d="M -38 12 A 42 42 0 0 1 -36 -10" stroke="#38bdf8" stroke-width="5" stroke-linecap="round" fill="none" class="g3"/>
    <circle cx="0" cy="0" r="19" fill="#131a26" stroke="#334155" stroke-width="1.5"/>
    <circle cx="0" cy="0" r="6" fill="#ff2a4d" class="g2"/>
    <line x1="-18" y1="62" x2="18" y2="62" stroke="#f8fafc" stroke-width="4" stroke-linecap="round" class="g1"/>
    <text x="0" y="96" text-anchor="middle" class="mono" font-size="10.5" fill="#94a3b8" letter-spacing="1.4">ASTEROIDS • SM7635</text>
  </g>
</svg>
'''


def render_org_commits_svg(stats: dict) -> str:
    orgs = stats["orgs"]
    top_repos = [r for r in stats["all_org_repos"] if not r["is_private"]][:8]
    total_commits = stats["total_commits"]
    org_gql = stats["org_gql_total"]
    org_live = stats["org_live_total"]
    org_repos = stats["org_repo_count"]
    org_pct = round((org_gql / total_commits) * 100) if total_commits else 0

    org_rows = []
    for idx, o in enumerate(orgs):
        color = ORG_META.get(o["login"], {}).get("color", DEFAULT_COLORS[idx % len(DEFAULT_COLORS)])
        val = max(o["gql_commits"], o["live_commits"])
        org_rows.append(
            {
                "label": o["login"],
                "sub": f"{len(o['repos'])} repos • {o['gql_commits']} default / {o['live_commits']} live",
                "val": val,
                "color": color,
            }
        )
    org_rows.append(
        {
            "label": f"{USERNAME} (Personal)",
            "sub": f"{len(stats['personal_repos'])} repos • +{stats['total_restricted']} private",
            "val": stats["personal_gql"] + stats["total_restricted"],
            "color": "#64748b",
        }
    )

    max_org_val = max((r["val"] for r in org_rows), default=1)
    max_repo_val = max((r["effective_commits"] for r in top_repos), default=1)

    height = max(540, 195 + max(len(org_rows), len(top_repos)) * 44 + 28)

    left_svg = []
    for i, row in enumerate(org_rows):
        y = 202 + i * 44
        bar_w = max(8, round((row["val"] / max_org_val) * 350))
        delay = f"{i * 0.08:.2f}s"
        left_svg.append(
            f"""
    <g transform="translate(44, {y})">
      <circle cx="5" cy="7" r="4" fill="{row['color']}"/>
      <text x="16" y="11" class="sans" font-size="12.5" font-weight="600" fill="#f1f5f9">{esc(trunc(row['label'], 28))}</text>
      <text x="366" y="11" text-anchor="end" class="mono" font-size="12" font-weight="700" fill="{row['color']}">{row['val']:,}</text>
      <text x="16" y="25" class="mono" font-size="9.5" fill="#64748b">{esc(row['sub'])}</text>
      <rect x="16" y="30" width="350" height="6" rx="3" fill="#161f2e"/>
      <rect x="16" y="30" width="{min(bar_w, 350)}" height="6" rx="3" fill="{row['color']}" class="bar" style="animation-delay: {delay};"/>
    </g>"""
        )

    right_svg = []
    for i, repo in enumerate(top_repos):
        y = 202 + i * 44
        org_color = ORG_META.get(repo["owner"], {}).get("color", "#38bdf8")
        val = repo["effective_commits"]
        bar_w = max(8, round((val / max_repo_val) * 376))
        delay = f"{i * 0.08:.2f}s"
        br_count = len(repo.get("branches") or {})
        sub = f"Default: {repo['gql_commits']} • Live: {repo['live_commits']}" + (
            f" ({br_count} br)" if br_count else ""
        )
        right_svg.append(
            f"""
    <g transform="translate(476, {y})">
      <text x="0" y="11" class="mono" font-size="11.2" font-weight="600" fill="#e2e8f0">{esc(trunc(repo['nwo'], 40))}</text>
      <text x="376" y="11" text-anchor="end" class="mono" font-size="12" font-weight="700" fill="{org_color}">{val:,}</text>
      <text x="0" y="25" class="mono" font-size="9.5" fill="#64748b">{esc(sub)}</text>
      <rect x="0" y="30" width="376" height="6" rx="3" fill="#161f2e"/>
      <rect x="0" y="30" width="{min(bar_w, 376)}" height="6" rx="3" fill="{org_color}" class="bar" style="animation-delay: {delay};"/>
    </g>"""
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="{height}" viewBox="0 0 900 {height}" fill="none">
  <defs>
    <linearGradient id="cardBg" x1="0" y1="0" x2="900" y2="{height}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#090d14"/>
      <stop offset="100%" stop-color="#0e1420"/>
    </linearGradient>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
      @keyframes growBar {{ from {{ transform: scaleX(0); opacity: 0.3; }} to {{ transform: scaleX(1); opacity: 1; }} }}
      @keyframes pulseLive {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.35; }} }}
      .bar {{ transform-box: fill-box; transform-origin: left center; animation: growBar 0.9s cubic-bezier(0.22, 1, 0.36, 1) both; }}
      .live {{ animation: pulseLive 2s ease-in-out infinite; }}
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="{height - 2}" rx="16" fill="url(#cardBg)" stroke="#1f2937" stroke-width="1.5"/>

  <text x="28" y="35" class="sans" font-size="16" font-weight="700" fill="#f8fafc" letter-spacing="0.4">ORGANIZATION COMMITS &amp; ECOSYSTEM IMPACT</text>
  <circle cx="718" cy="30" r="4" fill="#34d399" class="live"/>
  <text x="728" y="34" class="mono" font-size="10.5" fill="#94a3b8">SYNCED {esc(stats['updated_at'])}</text>

  <g transform="translate(28, 52)">
    <rect x="0" y="0" width="202" height="74" rx="12" fill="#0f1623" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">ALL COMMITS</text>
    <text x="16" y="51" class="sans" font-size="25" font-weight="800" fill="#ffffff">{total_commits:,}</text>
    <text x="16" y="65" class="mono" font-size="9.5" fill="#64748b">{stats['total_public_commits']:,} public + {stats['total_restricted']} private</text>

    <rect x="214" y="0" width="202" height="74" rx="12" fill="#0f1623" stroke="#ff2a4d" stroke-opacity="0.4"/>
    <text x="230" y="23" class="mono" font-size="10" fill="#fda4af">ORG COMMITS (DEFAULT)</text>
    <text x="230" y="51" class="sans" font-size="25" font-weight="800" fill="#ff4d6d">{org_gql:,}</text>
    <text x="230" y="65" class="mono" font-size="9.5" fill="#94a3b8">{org_pct}% of all commits</text>

    <rect x="428" y="0" width="202" height="74" rx="12" fill="#0f1623" stroke="#38bdf8" stroke-opacity="0.4"/>
    <text x="444" y="23" class="mono" font-size="10" fill="#7dd3fc">ORG LIVE (ALL BRANCHES)</text>
    <text x="444" y="51" class="sans" font-size="25" font-weight="800" fill="#38bdf8">{org_live:,}</text>
    <text x="444" y="65" class="mono" font-size="9.5" fill="#94a3b8">Unique OIDs across branches</text>

    <rect x="642" y="0" width="202" height="74" rx="12" fill="#0f1623" stroke="#34d399" stroke-opacity="0.4"/>
    <text x="658" y="23" class="mono" font-size="10" fill="#6ee7b7">ORG REPOSITORIES</text>
    <text x="658" y="51" class="sans" font-size="25" font-weight="800" fill="#34d399">{org_repos}</text>
    <text x="658" y="65" class="mono" font-size="9.5" fill="#94a3b8">Across {len(orgs)} organizations</text>
  </g>

  <rect x="28" y="144" width="414" height="{height - 166}" rx="12" fill="#0c121d" stroke="#1e293b"/>
  <text x="44" y="172" class="sans" font-size="13.5" font-weight="700" fill="#e2e8f0">Commits by Organization</text>
  <line x1="44" y1="184" x2="424" y2="184" stroke="#1e293b"/>
  {''.join(left_svg)}

  <rect x="458" y="144" width="414" height="{height - 166}" rx="12" fill="#0c121d" stroke="#1e293b"/>
  <text x="476" y="172" class="sans" font-size="13.5" font-weight="700" fill="#e2e8f0">Top Organization Repositories</text>
  <line x1="476" y1="184" x2="854" y2="184" stroke="#1e293b"/>
  {''.join(right_svg)}
</svg>
'''


def render_activity_svg(stats: dict) -> str:
    org_val = stats["org_gql_total"]
    per_val = max(1, stats["personal_gql"] + stats["total_restricted"])
    tot = max(1, org_val + per_val)
    org_pct = round((org_val / tot) * 100)
    per_pct = 100 - org_pct

    radius = 36
    circ = 2 * 3.14159265 * radius
    org_len = round((org_val / tot) * circ, 2)

    months = stats["last_12_months"]
    max_m = max((v for _, v in months), default=1)
    pts = []
    dot_els = []
    label_els = []
    chart_x, chart_y, chart_w, chart_h = 24, 28, 352, 56
    step_x = chart_w / max(1, len(months) - 1)
    for i, (ym, val) in enumerate(months):
        px = round(chart_x + i * step_x, 1)
        py = round(chart_y + chart_h - (val / max_m) * chart_h, 1)
        pts.append((px, py, ym, val))
        dot_els.append(
            f'<circle cx="{px}" cy="{py}" r="3.2" fill="#38bdf8" stroke="#0b111c" stroke-width="1.5"/>'
        )
        if i in (0, len(months) // 2, len(months) - 1):
            label_els.append(
                f'<text x="{px}" y="{chart_y + chart_h + 16}" text-anchor="middle" class="mono" font-size="9" fill="#64748b">{ym[2:]}</text>'
            )

    poly_points = " ".join(f"{x},{y}" for x, y, _, _ in pts)
    area_points = f"{chart_x},{chart_y + chart_h} " + poly_points + f" {pts[-1][0]},{chart_y + chart_h}"

    cal = stats["calendar_days"][-(53 * 7) :]
    weeks = [cal[i : i + 7] for i in range(0, len(cal), 7)][-53:]
    heat_cells = []
    for wx, wk in enumerate(weeks):
        for dy, (dt, cnt) in enumerate(wk):
            cx = 44 + wx * 15.4
            cy = 216 + dy * 14.5
            if cnt == 0:
                fill = "#131b29"
            elif cnt <= 3:
                fill = "#0e4466"
            elif cnt <= 7:
                fill = "#0284c7"
            elif cnt <= 14:
                fill = "#38bdf8"
            else:
                fill = "#ff2a4d"
            cls_attr = ' class="peak-cell"' if cnt > 14 else ""
            heat_cells.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="11.5" height="11.5" rx="2.5" fill="{fill}"{cls_attr}>'
                f"<title>{dt}: {cnt} contributions</title></rect>"
            )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="350" viewBox="0 0 900 350" fill="none">
  <defs>
    <linearGradient id="actBg" x1="0" y1="0" x2="900" y2="350" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#090d14"/>
      <stop offset="100%" stop-color="#0e1420"/>
    </linearGradient>
    <linearGradient id="sparkFill" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.35"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0.0"/>
    </linearGradient>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
      @keyframes drawLine {{ from {{ stroke-dashoffset: 600; }} to {{ stroke-dashoffset: 0; }} }}
      @keyframes donutSpin {{ from {{ stroke-dashoffset: {circ:.2f}; }} to {{ stroke-dashoffset: {circ - org_len:.2f}; }} }}
      @keyframes peakGlow {{ 0%, 100% {{ opacity: 1; }} 50% {{ opacity: 0.55; }} }}
      .spark-line {{ stroke-dasharray: 600; animation: drawLine 1.4s ease-out both; }}
      .donut-arc {{ animation: donutSpin 1.2s ease-out both; }}
      .peak-cell {{ animation: peakGlow 2.4s ease-in-out infinite; }}
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="348" rx="16" fill="url(#actBg)" stroke="#1f2937" stroke-width="1.5"/>
  <text x="28" y="34" class="sans" font-size="16" font-weight="700" fill="#f8fafc" letter-spacing="0.4">ACTIVITY VELOCITY, STREAKS &amp; HEATMAP</text>
  <text x="872" y="34" text-anchor="end" class="mono" font-size="10.5" fill="#64748b">{stats['total_cal_contribs']:,} TOTAL CONTRIBUTIONS</text>

  <g transform="translate(28, 52)">
    <rect x="0" y="0" width="214" height="118" rx="12" fill="#0c121d" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">ORG VS PERSONAL</text>
    <g transform="translate(56, 70)">
      <circle cx="0" cy="0" r="{radius}" stroke="#1e293b" stroke-width="10" fill="none"/>
      <circle cx="0" cy="0" r="{radius}" stroke="#ff2a4d" stroke-width="10" stroke-dasharray="{circ:.2f}" stroke-dashoffset="{circ - org_len:.2f}" stroke-linecap="round" transform="rotate(-90)" fill="none" class="donut-arc"/>
      <text x="0" y="4" text-anchor="middle" class="mono" font-size="13" font-weight="700" fill="#ffffff">{org_pct}%</text>
    </g>
    <circle cx="114" cy="56" r="4" fill="#ff2a4d"/>
    <text x="124" y="60" class="sans" font-size="11.5" fill="#e2e8f0">Orgs ({org_pct}%)</text>
    <circle cx="114" cy="80" r="4" fill="#334155"/>
    <text x="124" y="84" class="sans" font-size="11.5" fill="#94a3b8">Personal ({per_pct}%)</text>
  </g>

  <g transform="translate(254, 52)">
    <rect x="0" y="0" width="214" height="118" rx="12" fill="#0c121d" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">CADENCE &amp; COLLAB</text>
    <text x="16" y="50" class="sans" font-size="12" fill="#94a3b8">Longest Streak</text>
    <text x="198" y="50" text-anchor="end" class="mono" font-size="14" font-weight="700" fill="#34d399">{stats['longest_streak']}d</text>
    <text x="16" y="72" class="sans" font-size="12" fill="#94a3b8">Current Streak</text>
    <text x="198" y="72" text-anchor="end" class="mono" font-size="14" font-weight="700" fill="#38bdf8">{stats['current_streak']}d</text>
    <text x="16" y="94" class="sans" font-size="12" fill="#94a3b8">Active Days / PRs</text>
    <text x="198" y="94" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#f8fafc">{stats['active_days']}d · {stats['total_prs']} PR</text>
  </g>

  <g transform="translate(480, 52)">
    <rect x="0" y="0" width="392" height="118" rx="12" fill="#0c121d" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">MONTHLY CONTRIBUTION VELOCITY</text>
    <polygon points="{area_points}" fill="url(#sparkFill)"/>
    <polyline points="{poly_points}" fill="none" stroke="#38bdf8" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" class="spark-line"/>
    {''.join(dot_els)}
    {''.join(label_els)}
  </g>

  <rect x="28" y="182" width="844" height="148" rx="12" fill="#0c121d" stroke="#1e293b"/>
  <text x="44" y="204" class="mono" font-size="10.5" fill="#94a3b8">52-WEEK CONTRIBUTION MATRIX</text>
  <text x="720" y="204" class="mono" font-size="9.5" fill="#64748b">LESS</text>
  <rect x="752" y="195" width="10" height="10" rx="2" fill="#131b29"/>
  <rect x="766" y="195" width="10" height="10" rx="2" fill="#0e4466"/>
  <rect x="780" y="195" width="10" height="10" rx="2" fill="#0284c7"/>
  <rect x="794" y="195" width="10" height="10" rx="2" fill="#38bdf8"/>
  <rect x="808" y="195" width="10" height="10" rx="2" fill="#ff2a4d"/>
  <text x="824" y="204" class="mono" font-size="9.5" fill="#64748b">PEAK</text>
  {''.join(heat_cells)}
</svg>
'''


def render_footer_svg() -> str:
    return '''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="96" viewBox="0 0 900 96" fill="none">
  <defs>
    <linearGradient id="waveGrad" x1="0" y1="0" x2="900" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ff2a4d" stop-opacity="0.35"/>
      <stop offset="50%" stop-color="#38bdf8" stop-opacity="0.35"/>
      <stop offset="100%" stop-color="#34d399" stop-opacity="0.35"/>
    </linearGradient>
    <style>
      .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    </style>
  </defs>
  <rect x="1" y="1" width="898" height="94" rx="16" fill="#090d14" stroke="#1f2937" stroke-width="1.5"/>
  <path d="M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 95 L 0 95 Z" fill="url(#waveGrad)" opacity="0.55">
    <animate attributeName="d"
      values="M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 95 L 0 95 Z;
              M 0 58 Q 150 82 300 58 T 600 58 T 900 58 L 900 95 L 0 95 Z;
              M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 95 L 0 95 Z"
      dur="6s" repeatCount="indefinite"/>
  </path>
  <text x="450" y="42" text-anchor="middle" class="mono" font-size="11.5" fill="#cbd5e1" letter-spacing="1.2">BUILT FOR ASTEROIDS (NOTHING PHONE 3A / 3A PRO) • AOSP &amp; OPEN SOURCE</text>
</svg>
'''


def render_org_ledger_markdown(stats: dict) -> str:
    lines = [
        f"> Auto-synced from GitHub GraphQL + multi-branch org scan (`{stats['updated_at']}`).  ",
        f"> **Total Commits:** `{stats['total_commits']:,}` (`{stats['org_gql_total']:,}` in organizations + `{stats['personal_gql'] + stats['total_restricted']:,}` personal/private) • **Live Branch Commits Across Orgs:** `{stats['org_live_total']:,}` across `{stats['org_repo_count']}` repositories in `{len(stats['orgs'])}` organizations.",
        "",
        "| Organization | Focus / Role | Repos | Default-Branch Commits | Live All-Branch Commits |",
        "| :--- | :--- | :---: | :---: | :---: |",
    ]
    for o in stats["orgs"]:
        role = ORG_META.get(o["login"], {}).get("role", "Open Source Contributor")
        lines.append(
            f"| **[@{o['login']}](https://github.com/{o['login']})** | {role} | `{len(o['repos'])}` | `{o['gql_commits']:,}` | `{o['live_commits']:,}` |"
        )

    lines.append("")
    lines.append("### 🔍 Complete Repository-by-Repository Org Commit Breakdown")
    lines.append("")
    for o in stats["orgs"]:
        lines.append(
            f"<details>\n<summary><b>@{o['login']}</b> — <code>{o['gql_commits']:,}</code> contribution commits / <code>{o['live_commits']:,}</code> live unique commits across <b>{len(o['repos'])}</b> repositories</summary>\n"
        )
        lines.append("| Repository | Contribution Commits | Live Branch Commits | Active Branches |")
        lines.append("| :--- | :---: | :---: | :--- |")
        private_gql = 0
        private_live = 0
        private_cnt = 0
        for r in o["repos"]:
            if r["is_private"]:
                private_cnt += 1
                private_gql += r["gql_commits"]
                private_live += r["live_commits"]
                continue
            br_str = (
                ", ".join(f"`{k}` ({v})" for k, v in sorted(r["branches"].items(), key=lambda kv: -kv[1])[:5])
                if r["branches"]
                else "`default`"
            )
            if len(r["branches"]) > 5:
                br_str += f" +{len(r['branches']) - 5} more"
            lines.append(
                f"| [{r['name']}]({r['url']}) | `{r['gql_commits']}` | `{r['live_commits']}` | {br_str} |"
            )
        if private_cnt:
            lines.append(
                f"| *({private_cnt} private repo{'s' if private_cnt > 1 else ''})* 🔒 | `{private_gql}` | `{private_live}` | `private` |"
            )
        lines.append("\n</details>\n")

    return "\n".join(lines).rstrip()


def update_readme_ledger(ledger_md: str) -> None:
    if not README_PATH.exists():
        return
    content = README_PATH.read_text(encoding="utf-8")
    pattern = re.compile(
        r"(<!-- ORG-COMMITS-START -->).*?(<!-- ORG-COMMITS-END -->)",
        re.DOTALL,
    )
    if pattern.search(content):
        updated = pattern.sub(rf"\1\n{ledger_md}\n\2", content, count=1)
        README_PATH.write_text(updated, encoding="utf-8")


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    client = GitHubClient(get_token())
    stats = collect_data(client)

    (ASSETS_DIR / "hero.svg").write_text(render_hero_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "org-commits.svg").write_text(render_org_commits_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "activity-dashboard.svg").write_text(render_activity_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "footer.svg").write_text(render_footer_svg(), encoding="utf-8")

    update_readme_ledger(render_org_ledger_markdown(stats))
    print(
        f"Generated SVGs and ledger: {stats['total_commits']} total commits, "
        f"{stats['org_gql_total']} org commits across {len(stats['orgs'])} orgs ({stats['org_repo_count']} repos, {stats['org_live_total']} live branch commits)."
    )


if __name__ == "__main__":
    main()
