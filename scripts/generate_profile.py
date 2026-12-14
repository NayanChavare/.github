#!/usr/bin/env python3
"""
Generate modern, animated bento-style profile SVGs (including Git-Wrapped 2026
highlights) and an organization commit ledger for NayanChavare/.github
(syncing both root README.md and profile/README.md).

Uses GitHub GraphQL exclusively (batched, threaded, date-bounded):
  1. contributionsCollection across all contribution years (default-branch commits,
     restricted/private counts, PRs, issues, daily calendar, and language shares).
  2. Batched repository refs/heads history(author: {id}) across all contributed and
     organization repositories so commits on non-default branches (16-qpr2, 17, calcite, etc.)
     are accurately captured and deduplicated by commit OID.
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME", "NayanChavare")
ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "profile" / "assets"
PROFILE_README_PATH = ROOT / "profile" / "README.md"
ROOT_README_PATH = ROOT / "README.md"

ORG_META = {
    "TheCloverProject-Asteroids": {
        "role": "Official Maintainer (Nothing Phone 3a / 3a Pro)",
        "short": "Clover-Asteroids",
        "color": "#ff2a4d",
    },
    "Asteroids-AOSPA": {
        "role": "Paranoid Android (AOSPA) Bringup",
        "short": "Asteroids-AOSPA",
        "color": "#38bdf8",
    },
    "pixelos-asteroids": {
        "role": "PixelOS Device, Kernel & Vendor Trees",
        "short": "pixelos-asteroids",
        "color": "#fb7185",
    },
    "fruity-aospa": {
        "role": "Shared HAL & Device Engineering",
        "short": "fruity-aospa",
        "color": "#34d399",
    },
    "TheCloverProject-Devices": {
        "role": "Official Clover Device Trees",
        "short": "Clover-Devices",
        "color": "#a78bfa",
    },
    "The-Clover-Project": {
        "role": "ROM Core & Official Updates",
        "short": "Clover-Project",
        "color": "#f59e0b",
    },
    "Zenith-KRMU": {
        "role": "University Team Projects",
        "short": "Zenith-KRMU",
        "color": "#ec4899",
    },
    "danascape-projects": {
        "role": "SM7635 Kernel & Devicetree Contributions",
        "short": "danascape-projects",
        "color": "#22d3ee",
    },
    "LineageOS": {
        "role": "Upstream AOSP Settings Contribution (lineage-24.0)",
        "short": "LineageOS",
        "color": "#167c80",
    },
    "nothing-sm7635-devs": {
        "role": "SM7635 Kernel Devicetree",
        "short": "sm7635-devs",
        "color": "#818cf8",
    },
}
# Large orgs where we only scan specific contributed repos/branches instead of enumerating all org repos
SELECTIVE_ORG_REPOS = {
    "LineageOS/android_packages_apps_Settings": ["lineage-24.0", "lineage-23.2", "lineage-23.1", "lineage-23.0"],
    "danascape-projects/android_kernel_nothing_sm7635-modules": None,
    "danascape-projects/android_kernel_nothing_sm7635-devicetrees": None,
    "nothing-sm7635-devs/android_kernel_nothing_sm7635-devicetrees": None,
}
SCAN_ALL_ORG_REPOS = {
    "TheCloverProject-Asteroids",
    "Asteroids-AOSPA",
    "pixelos-asteroids",
    "fruity-aospa",
    "TheCloverProject-Devices",
    "The-Clover-Project",
    "Zenith-KRMU",
}
DEFAULT_COLORS = ["#38bdf8", "#34d399", "#a78bfa", "#f59e0b", "#ec4899", "#22d3ee"]
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEEKDAY_SHORT = ["M", "T", "W", "T", "F", "S", "S"]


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
                primaryLanguage {{ name color }}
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


def _collect_repo_refs(
    client: GitHubClient,
    nwo: str,
    repo_data: dict,
    user_id: str,
    since_iso: str,
) -> tuple[str, int, dict[str, int]] | None:
    if not repo_data.get("refs"):
        return None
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

    return nwo, max(len(seen_oids), max_single_branch), by_branch


def fetch_selective_repo_commits(
    client: GitHubClient, repo_branches: dict[str, list[str] | None], user_id: str, since_iso: str
) -> dict[str, tuple[int, dict[str, int], dict]]:
    """Query specific external repos (e.g. LineageOS/android_packages_apps_Settings lineage-24.0)."""
    results: dict[str, tuple[int, dict[str, int], dict]] = {}
    for nwo, branches in repo_branches.items():
        owner, name = nwo.split("/", 1)
        if branches is None:
            q = f"""
            query {{
              repository(owner: "{owner}", name: "{name}") {{
                nameWithOwner name url isPrivate description
                primaryLanguage {{ name }}
                owner {{ login }}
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
            }}
            """
            try:
                rdata = client.graphql(q).get("repository")
            except Exception:
                rdata = None
            if rdata:
                res = _collect_repo_refs(client, nwo, rdata, user_id, since_iso)
                if res and res[1] > 0:
                    results[nwo] = (res[1], res[2], rdata)
        else:
            ref_blocks = "\n".join(
                f'''
                b{idx}: ref(qualifiedName: "refs/heads/{br}") {{
                  name
                  target {{
                    ... on Commit {{
                      history(first: 100, since: "{since_iso}", author: {{ id: "{user_id}" }}) {{
                        totalCount
                        nodes {{ oid }}
                      }}
                    }}
                  }}
                }}
                '''
                for idx, br in enumerate(branches)
            )
            q = f"""
            query {{
              repository(owner: "{owner}", name: "{name}") {{
                nameWithOwner name url isPrivate description
                primaryLanguage {{ name }}
                owner {{ login }}
                {ref_blocks}
              }}
            }}
            """
            try:
                rdata = client.graphql(q).get("repository")
            except Exception:
                rdata = None
            if not rdata:
                continue
            seen_oids: set[str] = set()
            by_br: dict[str, int] = {}
            for idx in range(len(branches)):
                ref = rdata.get(f"b{idx}")
                if not ref:
                    continue
                hist = (ref.get("target") or {}).get("history")
                if not hist or hist["totalCount"] == 0:
                    continue
                by_br[ref["name"]] = hist["totalCount"]
                for nd in hist["nodes"]:
                    seen_oids.add(nd["oid"])
            if seen_oids:
                results[nwo] = (len(seen_oids), by_br, rdata)
    return results


def fetch_branch_commits_batch(
    client: GitHubClient, repo_names: list[str], user_id: str, since_iso: str
) -> dict[str, tuple[int, dict[str, int]]]:
    """Batch & parallelize GraphQL queries for branch commit counts & OIDs."""
    results: dict[str, tuple[int, dict[str, int]]] = {}
    batch_size = 10
    chunks = [repo_names[i : i + batch_size] for i in range(0, len(repo_names), batch_size)]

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

    def process_chunk(chunk: list[str]) -> list[tuple[str, int, dict[str, int]]]:
        out: list[tuple[str, int, dict[str, int]]] = []
        data = run_chunk(chunk)
        if data is None and len(chunk) > 1:
            for single in chunk:
                sdata = run_chunk([single])
                if sdata and sdata.get("r0"):
                    res = _collect_repo_refs(client, single, sdata["r0"], user_id, since_iso)
                    if res:
                        out.append(res)
            return out
        if not data:
            return out
        for idx, nwo in enumerate(chunk):
            repo_data = data.get(f"r{idx}")
            if repo_data:
                res = _collect_repo_refs(client, nwo, repo_data, user_id, since_iso)
                if res:
                    out.append(res)
        return out

    with ThreadPoolExecutor(max_workers=4) as pool:
        for chunk_out in pool.map(process_chunk, chunks):
            for nwo, uniq, by_br in chunk_out:
                results[nwo] = (uniq, by_br)

    return results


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
              primaryLanguage {{ name color }}
              languages(first: 5, orderBy: {{field: SIZE, direction: DESC}}) {{
                edges {{ size node {{ name color }} }}
              }}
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

    current_year = years[-1] if years else datetime.now(timezone.utc).year
    year_commits = 0
    year_cal_contribs = 0
    year_calendar_days: dict[str, int] = {}
    lang_scores: dict[str, float] = {}
    lang_colors: dict[str, str] = {}

    for yr in years:
        block = full[f"y{yr}"]
        total_public_commits += block["totalCommitContributions"]
        total_restricted += block["restrictedContributionsCount"]
        total_prs += block["totalPullRequestContributions"]
        total_issues += block["totalIssueContributions"]
        total_cal_contribs += block["contributionCalendar"]["totalContributions"]

        if yr == current_year:
            year_commits = block["totalCommitContributions"] + block["restrictedContributionsCount"]
            year_cal_contribs = block["contributionCalendar"]["totalContributions"]

        for week in block["contributionCalendar"]["weeks"]:
            for day in week["contributionDays"]:
                dt = day["date"]
                cnt = day["contributionCount"]
                calendar_days[dt] = max(calendar_days.get(dt, 0), cnt)
                if yr == current_year:
                    year_calendar_days[dt] = max(year_calendar_days.get(dt, 0), cnt)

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

            # Weight language breakdown by commit count across contributed repos in current year
            if yr == current_year:
                edges = (repo.get("languages") or {}).get("edges") or []
                total_sz = sum(e["size"] for e in edges)
                if total_sz > 0:
                    for e in edges:
                        nm = e["node"]["name"]
                        lang_scores[nm] = lang_scores.get(nm, 0.0) + cnt * (e["size"] / total_sz)
                        lang_colors[nm] = e["node"].get("color") or "#38bdf8"
                elif repo.get("primaryLanguage"):
                    pl = repo["primaryLanguage"]
                    lang_scores[pl["name"]] = lang_scores.get(pl["name"], 0.0) + cnt
                    lang_colors[pl["name"]] = pl.get("color") or "#38bdf8"

    discovered_meta: dict[str, dict] = {}
    scan_orgs = sorted(SCAN_ALL_ORG_REPOS)
    with ThreadPoolExecutor(max_workers=6) as pool:
        org_lists = list(pool.map(lambda o: fetch_org_repo_list(client, o), scan_orgs))
    for org, rlist in zip(scan_orgs, org_lists):
        for r in rlist:
            nwo = r["nameWithOwner"]
            if org in ("TheCloverProject-Asteroids", "Asteroids-AOSPA", "pixelos-asteroids", "Zenith-KRMU") or (
                (r.get("pushedAt") or "") >= "2025-01-01"
            ):
                discovered_meta[nwo] = r

    candidate_names = sorted((set(repos_map.keys()) | set(discovered_meta.keys())) - set(SELECTIVE_ORG_REPOS.keys()))
    since_iso = f"{years[0]}-01-01T00:00:00Z" if years else "2024-01-01T00:00:00Z"
    branch_stats = fetch_branch_commits_batch(client, candidate_names, user_id, since_iso)
    selective_stats = fetch_selective_repo_commits(client, SELECTIVE_ORG_REPOS, user_id, since_iso)

    for nwo, (uniq_cnt, by_br, rmeta) in selective_stats.items():
        branch_stats[nwo] = (uniq_cnt, by_br)
        if nwo not in discovered_meta:
            discovered_meta[nwo] = rmeta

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

    # Git-Wrapped style annual highlights for current_year
    yr_months: dict[str, int] = {}
    yr_weekdays = [0] * 7
    peak_day = ("", 0)
    yr_active_days = 0
    for dt, cnt in sorted(year_calendar_days.items()):
        if dt > today_str:
            continue
        if cnt > 0:
            yr_active_days += 1
        yr_months[dt[:7]] = yr_months.get(dt[:7], 0) + cnt
        wd = datetime.strptime(dt, "%Y-%m-%d").weekday()
        yr_weekdays[wd] += cnt
        if cnt > peak_day[1]:
            peak_day = (dt, cnt)

    best_month = max(yr_months.items(), key=lambda x: x[1]) if yr_months else (f"{current_year}-01", 0)
    top_wd_idx = max(range(7), key=lambda i: yr_weekdays[i])

    tot_lang = sum(lang_scores.values()) or 1.0
    top_langs = [
        {
            "name": nm,
            "pct": round((sc / tot_lang) * 100, 1),
            "color": lang_colors.get(nm, "#38bdf8"),
        }
        for nm, sc in sorted(lang_scores.items(), key=lambda x: -x[1])[:5]
    ]

    if year_commits >= 1000:
        power_rank, power_title = "S+", "AOSP & KERNEL ARCHITECT"
    elif year_commits >= 600:
        power_rank, power_title = "S", "SYSTEMS MAINTAINER"
    elif year_commits >= 300:
        power_rank, power_title = "A+", "CORE CONTRIBUTOR"
    else:
        power_rank, power_title = "A", "ACTIVE BUILDER"

    org_gql_total = sum(o["gql_commits"] for o in sorted_orgs)
    org_live_total = sum(o["live_commits"] for o in sorted_orgs)
    org_repo_count = sum(len(o["repos"]) for o in sorted_orgs)
    total_commits = total_public_commits + total_restricted

    return {
        "user": user_info,
        "years": years,
        "current_year": current_year,
        "year_commits": year_commits,
        "year_cal_contribs": year_cal_contribs,
        "year_active_days": yr_active_days,
        "best_month": best_month,
        "peak_day": peak_day,
        "yr_weekdays": yr_weekdays,
        "top_wd_idx": top_wd_idx,
        "top_langs": top_langs,
        "power_rank": power_rank,
        "power_title": power_title,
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

    cmd_text = "lunch clover_asteroids-userdebug && mka bacon"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="300" viewBox="0 0 900 300" fill="none">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="900" y2="300" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#070a10"/>
      <stop offset="55%" stop-color="#0d1320"/>
      <stop offset="100%" stop-color="#130e1a"/>
    </linearGradient>
    <linearGradient id="nameGrad" x1="34" y1="0" x2="460" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="65%" stop-color="#f1f5f9"/>
      <stop offset="100%" stop-color="#38bdf8"/>
    </linearGradient>
    <linearGradient id="beamGrad" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ff2a4d" stop-opacity="0"/>
      <stop offset="50%" stop-color="#ff2a4d" stop-opacity="0.95"/>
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
    <pattern id="dotGrid" width="20" height="20" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1" fill="#1e293b" opacity="0.6"/>
    </pattern>
    <clipPath id="cardClip">
      <rect x="1" y="1" width="898" height="298" rx="18"/>
    </clipPath>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
      @keyframes blink {{ 0%, 49% {{ opacity: 1; }} 50%, 100% {{ opacity: 0.15; }} }}
      @keyframes glyphPulseA {{ 0%, 100% {{ opacity: 0.95; }} 50% {{ opacity: 0.45; }} }}
      @keyframes glyphPulseB {{ 0%, 100% {{ opacity: 0.5; }} 50% {{ opacity: 1; }} }}
      .cursor {{ animation: blink 1.05s infinite; }}
      .g-a {{ animation: glyphPulseA 2.8s ease-in-out infinite; }}
      .g-b {{ animation: glyphPulseB 2.8s ease-in-out infinite; }}
    </style>
  </defs>

  <g clip-path="url(#cardClip)">
    <rect x="1" y="1" width="898" height="298" rx="18" fill="url(#bgGrad)"/>
    <rect x="1" y="1" width="898" height="298" rx="18" fill="url(#dotGrid)"/>

    <circle cx="745" cy="145" r="145" fill="url(#redGlow)">
      <animate attributeName="r" values="135;160;135" dur="5.5s" repeatCount="indefinite"/>
    </circle>
    <circle cx="160" cy="70" r="120" fill="url(#cyanGlow)">
      <animate attributeName="r" values="110;135;110" dur="6.5s" repeatCount="indefinite"/>
    </circle>

    <rect x="-260" y="1" width="260" height="2.5" fill="url(#beamGrad)">
      <animate attributeName="x" values="-260;920" dur="4.2s" repeatCount="indefinite"/>
    </rect>
  </g>
  <rect x="1" y="1" width="898" height="298" rx="18" stroke="#1e293b" stroke-width="1.5"/>

  <g>
    <rect x="34" y="28" width="428" height="28" rx="14" fill="#111826" stroke="#253247"/>
    <circle cx="50" cy="42" r="4.5" fill="#ff2a4d">
      <animate attributeName="r" values="4;5.6;4" dur="2s" repeatCount="indefinite"/>
      <animate attributeName="opacity" values="1;0.45;1" dur="2s" repeatCount="indefinite"/>
    </circle>
    <text x="64" y="46" class="mono" font-size="11" font-weight="600" fill="#e2e8f0" letter-spacing="0.7">OFFICIAL MAINTAINER • @THE-CLOVER-PROJECT</text>

    <text x="34" y="102" class="sans" font-size="37" font-weight="800" fill="url(#nameGrad)" letter-spacing="-0.6">Nayan Yogesh Chavare</text>

    <text x="34" y="130" class="sans" font-size="13.8" font-weight="500" fill="#cbd5e1">AOSP ROM &amp; Kernel Engineer · Nothing Phone (3a) / (3a) Pro · Kotlin Apps</text>

    <!-- Terminal Bar with inline tspan cursor (never overlaps text on any font) -->
    <rect x="34" y="148" width="538" height="34" rx="9" fill="#0b1019" stroke="#1f2c3f"/>
    <text x="48" y="169" class="mono" font-size="12.5">
      <tspan fill="#34d399" font-weight="700">$ </tspan><tspan fill="#e2e8f0">{esc(cmd_text)}</tspan><tspan fill="#38bdf8" class="cursor"> ▊</tspan>
    </text>

    <g transform="translate(34, 200)">
      <rect x="0" y="0" width="127" height="72" rx="11" fill="#0d1421" stroke="#233044"/>
      <rect x="0" y="0" width="127" height="3" rx="1.5" fill="#ff2a4d"/>
      <text x="14" y="34" class="sans" font-size="22" font-weight="800" fill="#ffffff">{total_commits:,}</text>
      <text x="14" y="54" class="mono" font-size="9.5" fill="#94a3b8">TOTAL COMMITS</text>

      <rect x="137" y="0" width="127" height="72" rx="11" fill="#0d1421" stroke="#233044"/>
      <rect x="137" y="0" width="127" height="3" rx="1.5" fill="#38bdf8"/>
      <text x="151" y="34" class="sans" font-size="22" font-weight="800" fill="#38bdf8">{org_commits:,}</text>
      <text x="151" y="54" class="mono" font-size="9.5" fill="#94a3b8">ORG COMMITS</text>

      <rect x="274" y="0" width="127" height="72" rx="11" fill="#0d1421" stroke="#233044"/>
      <rect x="274" y="0" width="127" height="3" rx="1.5" fill="#34d399"/>
      <text x="288" y="34" class="sans" font-size="22" font-weight="800" fill="#34d399">{org_count}</text>
      <text x="288" y="54" class="mono" font-size="9.5" fill="#94a3b8">GITHUB ORGS</text>

      <rect x="411" y="0" width="127" height="72" rx="11" fill="#0d1421" stroke="#233044"/>
      <rect x="411" y="0" width="127" height="3" rx="1.5" fill="#a78bfa"/>
      <text x="425" y="34" class="sans" font-size="22" font-weight="800" fill="#a78bfa">{total_repos}</text>
      <text x="425" y="54" class="mono" font-size="9.5" fill="#94a3b8">CONTRIBUTED REPOS</text>
    </g>
  </g>

  <g transform="translate(598, 28)">
    <rect x="0" y="0" width="268" height="244" rx="14" fill="#0a0f18" stroke="#1f2b3d"/>
    <text x="18" y="24" class="mono" font-size="10" fill="#64748b" letter-spacing="1.2">DEVICE • ASTEROIDS</text>
    <circle cx="246" cy="20" r="3.5" fill="#34d399">
      <animate attributeName="opacity" values="1;0.35;1" dur="2.2s" repeatCount="indefinite"/>
    </circle>

    <g transform="translate(134, 122)">
      <circle cx="0" cy="0" r="70" stroke="#1e293b" stroke-width="1.5"/>
      <g>
        <circle cx="0" cy="0" r="70" stroke="#38bdf8" stroke-width="2.4" stroke-dasharray="32 18 10 18" stroke-linecap="round" opacity="0.85"/>
        <animateTransform attributeName="transform" type="rotate" from="0 0 0" to="360 0 0" dur="18s" repeatCount="indefinite"/>
      </g>
      <circle cx="0" cy="0" r="50" fill="#070b12" stroke="#243145" stroke-width="1.5"/>
      <path d="M -31 -22 A 38 38 0 0 1 31 -22" stroke="#f8fafc" stroke-width="5" stroke-linecap="round" class="g-a"/>
      <path d="M 35 12 A 38 38 0 0 1 -6 37" stroke="#ff2a4d" stroke-width="5" stroke-linecap="round" class="g-b"/>
      <path d="M -35 11 A 38 38 0 0 1 -33 -9" stroke="#38bdf8" stroke-width="5" stroke-linecap="round" class="g-a"/>
      <circle cx="0" cy="0" r="17" fill="#111826" stroke="#334155" stroke-width="1.5"/>
      <circle cx="0" cy="0" r="5.5" fill="#ff2a4d">
        <animate attributeName="r" values="5;7;5" dur="2.6s" repeatCount="indefinite"/>
      </circle>
      <line x1="-18" y1="56" x2="18" y2="56" stroke="#f8fafc" stroke-width="3.8" stroke-linecap="round" class="g-b"/>
    </g>

    <text x="134" y="226" text-anchor="middle" class="mono" font-size="10.5" font-weight="600" fill="#94a3b8" letter-spacing="1.2">NOTHING (3a) • SM7635</text>
  </g>
</svg>
'''


def render_about_bento_svg() -> str:
    return '''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="210" viewBox="0 0 900 210" fill="none">
  <defs>
    <linearGradient id="bentoBg" x1="0" y1="0" x2="900" y2="210" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#080c13"/>
      <stop offset="100%" stop-color="#0e1420"/>
    </linearGradient>
    <style>
      .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
      .sans { font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="208" rx="16" fill="url(#bentoBg)" stroke="#1e293b" stroke-width="1.5"/>
  <text x="26" y="32" class="sans" font-size="15" font-weight="700" fill="#f8fafc" letter-spacing="0.4">ENGINEERING FOCUS &amp; STACK</text>
  <text x="874" y="32" text-anchor="end" class="mono" font-size="10.5" fill="#64748b">AOSP · KERNEL · APPS · CLOUD</text>

  <g transform="translate(26, 48)">
    <rect x="0" y="0" width="270" height="142" rx="12" fill="#0c121e" stroke="#1f2d42"/>
    <rect x="0" y="0" width="270" height="3" rx="1.5" fill="#ff2a4d"/>
    <circle cx="20" cy="24" r="4.5" fill="#ff2a4d">
      <animate attributeName="opacity" values="1;0.4;1" dur="2.4s" repeatCount="indefinite"/>
    </circle>
    <text x="32" y="28" class="sans" font-size="13.5" font-weight="700" fill="#ffffff">AOSP &amp; Device Bringup</text>
    <text x="16" y="52" class="sans" font-size="11.5" fill="#cbd5e1">Official Clover Project &amp; AOSPA trees</text>
    <text x="16" y="70" class="sans" font-size="11.5" fill="#94a3b8">Glyph Interface, AssistKey, Pocket Mode</text>
    <text x="16" y="88" class="sans" font-size="11.5" fill="#94a3b8">Dolby Atmos &amp; Nothing Camera HALs</text>
    <g transform="translate(16, 105)">
      <rect x="0" y="0" width="66" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="33" y="15" text-anchor="middle" class="mono" font-size="10" fill="#fda4af">Android 17</text>
      <rect x="74" y="0" width="48" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="98" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">AOSP</text>
      <rect x="130" y="0" width="48" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="154" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">HALs</text>
      <rect x="186" y="0" width="54" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="213" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">SELinux</text>
    </g>
  </g>

  <g transform="translate(315, 48)">
    <rect x="0" y="0" width="270" height="142" rx="12" fill="#0c121e" stroke="#1f2d42"/>
    <rect x="0" y="0" width="270" height="3" rx="1.5" fill="#38bdf8"/>
    <circle cx="20" cy="24" r="4.5" fill="#38bdf8">
      <animate attributeName="opacity" values="0.45;1;0.45" dur="2.4s" repeatCount="indefinite"/>
    </circle>
    <text x="32" y="28" class="sans" font-size="13.5" font-weight="700" fill="#ffffff">Kernel &amp; Systems (SM7635)</text>
    <text x="16" y="52" class="sans" font-size="11.5" fill="#cbd5e1">Linux 6.1 / 6.6 Kernel &amp; Kleaf Builds</text>
    <text x="16" y="70" class="sans" font-size="11.5" fill="#94a3b8">Out-of-tree Techpack Modules &amp; DTS</text>
    <text x="16" y="88" class="sans" font-size="11.5" fill="#94a3b8">Proprietary Vendor &amp; Audio/Display</text>
    <g transform="translate(16, 105)">
      <rect x="0" y="0" width="32" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="16" y="15" text-anchor="middle" class="mono" font-size="10" fill="#7dd3fc">C</text>
      <rect x="38" y="0" width="38" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="57" y="15" text-anchor="middle" class="mono" font-size="10" fill="#7dd3fc">C++</text>
      <rect x="82" y="0" width="44" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="104" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">DTS</text>
      <rect x="132" y="0" width="52" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="158" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">Shell</text>
      <rect x="190" y="0" width="48" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="214" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">Make</text>
    </g>
  </g>

  <g transform="translate(604, 48)">
    <rect x="0" y="0" width="270" height="142" rx="12" fill="#0c121e" stroke="#1f2d42"/>
    <rect x="0" y="0" width="270" height="3" rx="1.5" fill="#34d399"/>
    <circle cx="20" cy="24" r="4.5" fill="#34d399">
      <animate attributeName="opacity" values="1;0.45;1" dur="2.4s" repeatCount="indefinite"/>
    </circle>
    <text x="32" y="28" class="sans" font-size="13.5" font-weight="700" fill="#ffffff">Apps, Cloud &amp; Tooling</text>
    <text x="16" y="52" class="sans" font-size="11.5" fill="#cbd5e1">PrismTube &amp; PrismTube-Music Apps</text>
    <text x="16" y="70" class="sans" font-size="11.5" fill="#94a3b8">Frosted-Glass UI, PiP &amp; Media Playback</text>
    <text x="16" y="88" class="sans" font-size="11.5" fill="#94a3b8">Python Tooling, AWS &amp; Azure Cloud</text>
    <g transform="translate(16, 105)">
      <rect x="0" y="0" width="54" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="27" y="15" text-anchor="middle" class="mono" font-size="10" fill="#6ee7b7">Kotlin</text>
      <rect x="60" y="0" width="44" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="82" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">Java</text>
      <rect x="110" y="0" width="54" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="137" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">Python</text>
      <rect x="170" y="0" width="36" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="188" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">AWS</text>
      <rect x="212" y="0" width="34" height="22" rx="6" fill="#171f2e" stroke="#2c3b52"/>
      <text x="229" y="15" text-anchor="middle" class="mono" font-size="10" fill="#e2e8f0">C#</text>
    </g>
  </g>
</svg>
'''


def render_wrapped_svg(stats: dict) -> str:
    yr = stats["current_year"]
    best_ym, best_m_cnt = stats["best_month"]
    try:
        best_month_label = datetime.strptime(best_ym, "%Y-%m").strftime("%b %Y")
    except Exception:
        best_month_label = best_ym

    peak_dt, peak_cnt = stats["peak_day"]
    try:
        peak_day_label = datetime.strptime(peak_dt, "%Y-%m-%d").strftime("%b %d")
    except Exception:
        peak_day_label = peak_dt or "N/A"

    top_wd_idx = stats["top_wd_idx"]
    top_wd_name = WEEKDAY_NAMES[top_wd_idx]
    top_wd_cnt = stats["yr_weekdays"][top_wd_idx]
    max_wd = max(stats["yr_weekdays"]) or 1

    # 7 weekday mini bars
    wd_bars = []
    for i, cnt in enumerate(stats["yr_weekdays"]):
        bx = 16 + i * 24
        bh = max(6, round((cnt / max_wd) * 44))
        by = 152 - bh
        is_top = i == top_wd_idx
        fill = "#38bdf8" if is_top else "#1e3a5f"
        wd_bars.append(
            f'<rect x="{bx}" y="{by}" width="15" height="{bh}" rx="3.5" fill="{fill}">'
            + (
                '<animate attributeName="opacity" values="1;0.6;1" dur="2s" repeatCount="indefinite"/>'
                if is_top
                else ""
            )
            + f"</rect>"
            f'<text x="{bx + 7.5}" y="168" text-anchor="middle" class="mono" font-size="9" fill="{"#e2e8f0" if is_top else "#64748b"}">{WEEKDAY_SHORT[i]}</text>'
        )

    # Top languages stacked bar + list
    langs = stats["top_langs"]
    tot_pct = sum(l["pct"] for l in langs) or 100.0
    seg_x = 0.0
    lang_segs = []
    lang_rows = []
    for idx, l in enumerate(langs):
        seg_w = (l["pct"] / tot_pct) * 168.0
        lang_segs.append(
            f'<rect x="{16 + seg_x:.1f}" y="52" width="{max(4.0, seg_w):.1f}" height="8" rx="2" fill="{esc(l["color"])}"/>'
        )
        seg_x += seg_w
        ly = 82 + idx * 19
        lang_rows.append(
            f'<circle cx="20" cy="{ly - 4}" r="3.5" fill="{esc(l["color"])}"/>'
            f'<text x="30" y="{ly}" class="sans" font-size="11" fill="#e2e8f0">{esc(trunc(l["name"], 15))}</text>'
            f'<text x="184" y="{ly}" text-anchor="end" class="mono" font-size="10.5" font-weight="600" fill="#94a3b8">{l["pct"]:.1f}%</text>'
        )

    org_pct = round((stats["org_gql_total"] / stats["total_commits"]) * 100) if stats["total_commits"] else 0

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="260" viewBox="0 0 900 260" fill="none">
  <defs>
    <linearGradient id="wrapBg" x1="0" y1="0" x2="900" y2="260" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#090b14"/>
      <stop offset="50%" stop-color="#0e1222"/>
      <stop offset="100%" stop-color="#140e20"/>
    </linearGradient>
    <linearGradient id="wrapBeam" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#a78bfa" stop-opacity="0"/>
      <stop offset="50%" stop-color="#ec4899" stop-opacity="0.9"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0"/>
    </linearGradient>
    <clipPath id="wrapClip">
      <rect x="1" y="1" width="898" height="258" rx="16"/>
    </clipPath>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
    </style>
  </defs>

  <g clip-path="url(#wrapClip)">
    <rect x="1" y="1" width="898" height="258" rx="16" fill="url(#wrapBg)"/>
    <rect x="-260" y="1" width="260" height="2.5" fill="url(#wrapBeam)">
      <animate attributeName="x" values="-260;920" dur="4.8s" repeatCount="indefinite"/>
    </rect>
  </g>
  <rect x="1" y="1" width="898" height="258" rx="16" stroke="#242b42" stroke-width="1.5"/>

  <text x="28" y="34" class="sans" font-size="15.5" font-weight="800" fill="#f8fafc" letter-spacing="0.4">{yr} YEAR IN CODE • GIT WRAPPED</text>
  <rect x="652" y="16" width="222" height="24" rx="12" fill="#181b2e" stroke="#a78bfa" stroke-opacity="0.45"/>
  <text x="763" y="32" text-anchor="middle" class="mono" font-size="10" font-weight="700" fill="#c4b5fd">{esc(stats['power_rank'])} TIER • {esc(stats['power_title'])}</text>

  <!-- Card 1: Peak Output -->
  <g transform="translate(26, 54)">
    <rect x="0" y="0" width="200" height="184" rx="12" fill="#0d1321" stroke="#1f2c42"/>
    <rect x="0" y="0" width="200" height="3" rx="1.5" fill="#ff2a4d"/>
    <text x="16" y="25" class="mono" font-size="10" fill="#fda4af">PEAK OUTPUT</text>
    <text x="16" y="54" class="sans" font-size="11" fill="#94a3b8">Best Month</text>
    <text x="16" y="78" class="sans" font-size="21" font-weight="800" fill="#ffffff">{esc(best_month_label)}</text>
    <text x="16" y="95" class="mono" font-size="10.5" fill="#ff4d6d">{best_m_cnt:,} contributions</text>

    <line x1="16" y1="110" x2="184" y2="110" stroke="#1e293b"/>
    <text x="16" y="130" class="sans" font-size="11" fill="#94a3b8">Biggest Single Day</text>
    <text x="16" y="153" class="sans" font-size="19" font-weight="800" fill="#f8fafc">{esc(peak_day_label)}</text>
    <text x="16" y="170" class="mono" font-size="10.5" fill="#38bdf8">{peak_cnt} contributions in 24h</text>
  </g>

  <!-- Card 2: Weekday Rhythm -->
  <g transform="translate(242, 54)">
    <rect x="0" y="0" width="200" height="184" rx="12" fill="#0d1321" stroke="#1f2c42"/>
    <rect x="0" y="0" width="200" height="3" rx="1.5" fill="#38bdf8"/>
    <text x="16" y="25" class="mono" font-size="10" fill="#7dd3fc">MOST PRODUCTIVE DAY</text>
    <text x="16" y="56" class="sans" font-size="22" font-weight="800" fill="#ffffff">{esc(top_wd_name)}</text>
    <text x="16" y="75" class="mono" font-size="10.5" fill="#38bdf8">{top_wd_cnt:,} contribs on {esc(top_wd_name[:3])}s</text>
    {''.join(wd_bars)}
  </g>

  <!-- Card 3: Power Level -->
  <g transform="translate(458, 54)">
    <rect x="0" y="0" width="200" height="184" rx="12" fill="#0d1321" stroke="#1f2c42"/>
    <rect x="0" y="0" width="200" height="3" rx="1.5" fill="#a78bfa"/>
    <text x="16" y="25" class="mono" font-size="10" fill="#c4b5fd">{yr} POWER LEVEL</text>
    <text x="16" y="66" class="sans" font-size="34" font-weight="800" fill="#a78bfa">{esc(stats['power_rank'])}</text>
    <text x="82" y="56" class="mono" font-size="11" font-weight="700" fill="#e2e8f0">CLASS</text>
    <text x="82" y="71" class="mono" font-size="10" fill="#94a3b8">{stats['year_commits']:,} commits</text>

    <line x1="16" y1="88" x2="184" y2="88" stroke="#1e293b"/>
    <text x="16" y="112" class="sans" font-size="11.5" fill="#94a3b8">Active Days ({yr})</text>
    <text x="184" y="112" text-anchor="end" class="mono" font-size="12" font-weight="700" fill="#34d399">{stats['year_active_days']}d</text>
    <text x="16" y="136" class="sans" font-size="11.5" fill="#94a3b8">Contributions</text>
    <text x="184" y="136" text-anchor="end" class="mono" font-size="12" font-weight="700" fill="#f8fafc">{stats['year_cal_contribs']:,}</text>
    <text x="16" y="160" class="sans" font-size="11.5" fill="#94a3b8">Org Share</text>
    <text x="184" y="160" text-anchor="end" class="mono" font-size="12" font-weight="700" fill="#ff4d6d">{org_pct}%</text>
  </g>

  <!-- Card 4: Top Languages -->
  <g transform="translate(674, 54)">
    <rect x="0" y="0" width="200" height="184" rx="12" fill="#0d1321" stroke="#1f2c42"/>
    <rect x="0" y="0" width="200" height="3" rx="1.5" fill="#34d399"/>
    <text x="16" y="25" class="mono" font-size="10" fill="#6ee7b7">TOP LANGUAGES ({yr})</text>
    <text x="16" y="42" class="mono" font-size="9.5" fill="#64748b">Weighted by repo commits</text>
    {''.join(lang_segs)}
    {''.join(lang_rows)}
  </g>
</svg>
'''


def render_org_commits_svg(stats: dict) -> str:
    orgs = stats["orgs"]
    top_repos = [r for r in stats["all_org_repos"] if not r["is_private"]][:10]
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
                "sub": f"{len(o['repos'])} repos · {o['gql_commits']} default · {o['live_commits']} live",
                "val": val,
                "color": color,
            }
        )
    org_rows.append(
        {
            "label": f"{USERNAME} (Personal)",
            "sub": f"{len(stats['personal_repos'])} repos · +{stats['total_restricted']} private",
            "val": stats["personal_gql"] + stats["total_restricted"],
            "color": "#94a3b8",
        }
    )

    max_org_val = max((r["val"] for r in org_rows), default=1)
    max_repo_val = max((r["effective_commits"] for r in top_repos), default=1)

    row_step = 43
    height = max(620, 206 + max(len(org_rows), len(top_repos)) * row_step + 24)

    left_svg = []
    for i, row in enumerate(org_rows):
        y = 202 + i * row_step
        bar_w = max(14, round((row["val"] / max_org_val) * 356))
        clip_id = f"lbar{i}"
        left_svg.append(
            f"""
    <g transform="translate(42, {y})">
      <circle cx="5" cy="7" r="4" fill="{row['color']}"/>
      <text x="16" y="11" class="sans" font-size="12.2" font-weight="700" fill="#f1f5f9">{esc(trunc(row['label'], 27))}</text>
      <text x="372" y="11" text-anchor="end" class="mono" font-size="12.2" font-weight="700" fill="{row['color']}">{row['val']:,}</text>
      <text x="16" y="24" class="mono" font-size="9.3" fill="#64748b">{esc(row['sub'])}</text>
      <rect x="16" y="30" width="356" height="6.5" rx="3.2" fill="#151e2e"/>
      <clipPath id="{clip_id}"><rect x="16" y="30" width="{min(bar_w, 356)}" height="6.5" rx="3.2"/></clipPath>
      <rect x="16" y="30" width="{min(bar_w, 356)}" height="6.5" rx="3.2" fill="{row['color']}" opacity="0.92"/>
      <rect x="-60" y="30" width="70" height="6.5" fill="url(#shimmer)" clip-path="url(#{clip_id})">
        <animate attributeName="x" values="-60;380" dur="3.6s" begin="{i * 0.25:.2f}s" repeatCount="indefinite"/>
      </rect>
    </g>"""
        )

    right_svg = []
    for i, repo in enumerate(top_repos):
        y = 202 + i * row_step
        org_color = ORG_META.get(repo["owner"], {}).get("color", "#38bdf8")
        org_short = ORG_META.get(repo["owner"], {}).get("short", repo["owner"])
        val = repo["effective_commits"]
        bar_w = max(14, round((val / max_repo_val) * 384))
        clip_id = f"rbar{i}"
        br_count = len(repo.get("branches") or {})
        sub = f"@{org_short} · {repo['gql_commits']} default · {repo['live_commits']} live" + (
            f" ({br_count} br)" if br_count else ""
        )
        right_svg.append(
            f"""
    <g transform="translate(472, {y})">
      <circle cx="5" cy="7" r="3.5" fill="{org_color}"/>
      <text x="15" y="11" class="mono" font-size="11.2" font-weight="600" fill="#f1f5f9">{esc(trunc(repo['name'], 36))}</text>
      <text x="384" y="11" text-anchor="end" class="mono" font-size="12.2" font-weight="700" fill="{org_color}">{val:,}</text>
      <text x="15" y="24" class="mono" font-size="9.3" fill="#64748b">{esc(trunc(sub, 58))}</text>
      <rect x="0" y="30" width="384" height="6.5" rx="3.2" fill="#151e2e"/>
      <clipPath id="{clip_id}"><rect x="0" y="30" width="{min(bar_w, 384)}" height="6.5" rx="3.2"/></clipPath>
      <rect x="0" y="30" width="{min(bar_w, 384)}" height="6.5" rx="3.2" fill="{org_color}" opacity="0.92"/>
      <rect x="-70" y="30" width="70" height="6.5" fill="url(#shimmer)" clip-path="url(#{clip_id})">
        <animate attributeName="x" values="-70;390" dur="3.6s" begin="{i * 0.25:.2f}s" repeatCount="indefinite"/>
      </rect>
    </g>"""
        )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="{height}" viewBox="0 0 900 {height}" fill="none">
  <defs>
    <linearGradient id="cardBg" x1="0" y1="0" x2="900" y2="{height}" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#080c13"/>
      <stop offset="100%" stop-color="#0e1420"/>
    </linearGradient>
    <linearGradient id="shimmer" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#ffffff" stop-opacity="0"/>
      <stop offset="50%" stop-color="#ffffff" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="#ffffff" stop-opacity="0"/>
    </linearGradient>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="{height - 2}" rx="16" fill="url(#cardBg)" stroke="#1e293b" stroke-width="1.5"/>

  <text x="28" y="35" class="sans" font-size="16" font-weight="700" fill="#f8fafc" letter-spacing="0.4">ORGANIZATION COMMITS &amp; ECOSYSTEM IMPACT</text>
  <circle cx="688" cy="30" r="4" fill="#34d399">
    <animate attributeName="opacity" values="1;0.35;1" dur="2s" repeatCount="indefinite"/>
  </circle>
  <text x="872" y="34" text-anchor="end" class="mono" font-size="10.2" fill="#94a3b8">SYNCED {esc(stats['updated_at'])}</text>

  <g transform="translate(28, 52)">
    <rect x="0" y="0" width="202" height="76" rx="12" fill="#0d1421" stroke="#1f2d42"/>
    <rect x="0" y="0" width="202" height="3" rx="1.5" fill="#e2e8f0"/>
    <text x="16" y="25" class="mono" font-size="10" fill="#94a3b8">ALL COMMITS</text>
    <text x="16" y="53" class="sans" font-size="25" font-weight="800" fill="#ffffff">{total_commits:,}</text>
    <text x="16" y="67" class="mono" font-size="9.5" fill="#64748b">{stats['total_public_commits']:,} public + {stats['total_restricted']} private</text>

    <rect x="214" y="0" width="202" height="76" rx="12" fill="#0d1421" stroke="#1f2d42"/>
    <rect x="214" y="0" width="202" height="3" rx="1.5" fill="#ff2a4d"/>
    <text x="230" y="25" class="mono" font-size="10" fill="#fda4af">ORG COMMITS (DEFAULT)</text>
    <text x="230" y="53" class="sans" font-size="25" font-weight="800" fill="#ff4d6d">{org_gql:,}</text>
    <text x="230" y="67" class="mono" font-size="9.5" fill="#94a3b8">{org_pct}% of all commits</text>

    <rect x="428" y="0" width="202" height="76" rx="12" fill="#0d1421" stroke="#1f2d42"/>
    <rect x="428" y="0" width="202" height="3" rx="1.5" fill="#38bdf8"/>
    <text x="444" y="25" class="mono" font-size="10" fill="#7dd3fc">ORG LIVE (ALL BRANCHES)</text>
    <text x="444" y="53" class="sans" font-size="25" font-weight="800" fill="#38bdf8">{org_live:,}</text>
    <text x="444" y="67" class="mono" font-size="9.5" fill="#94a3b8">Unique OIDs across branches</text>

    <rect x="642" y="0" width="202" height="76" rx="12" fill="#0d1421" stroke="#1f2d42"/>
    <rect x="642" y="0" width="202" height="3" rx="1.5" fill="#34d399"/>
    <text x="658" y="25" class="mono" font-size="10" fill="#6ee7b7">ORG REPOSITORIES</text>
    <text x="658" y="53" class="sans" font-size="25" font-weight="800" fill="#34d399">{org_repos}</text>
    <text x="658" y="67" class="mono" font-size="9.5" fill="#94a3b8">Across {len(orgs)} organizations</text>
  </g>

  <rect x="28" y="144" width="410" height="{height - 166}" rx="12" fill="#0c121e" stroke="#1e293b"/>
  <text x="42" y="172" class="sans" font-size="13.5" font-weight="700" fill="#e2e8f0">Commits by Organization</text>
  <line x1="42" y1="184" x2="424" y2="184" stroke="#1e293b"/>
  {''.join(left_svg)}

  <rect x="454" y="144" width="418" height="{height - 166}" rx="12" fill="#0c121e" stroke="#1e293b"/>
  <text x="472" y="172" class="sans" font-size="13.5" font-weight="700" fill="#e2e8f0">Top Organization Repositories</text>
  <line x1="472" y1="184" x2="856" y2="184" stroke="#1e293b"/>
  {''.join(right_svg)}
</svg>
'''


def render_activity_svg(stats: dict) -> str:
    org_val = stats["org_gql_total"]
    per_val = max(1, stats["personal_gql"] + stats["total_restricted"])
    tot = max(1, org_val + per_val)
    org_pct = round((org_val / tot) * 100)
    per_pct = 100 - org_pct

    radius = 35
    circ = 2 * 3.14159265 * radius
    org_len = round((org_val / tot) * circ, 2)

    months = stats["last_12_months"]
    max_m = max((v for _, v in months), default=1)
    pts = []
    dot_els = []
    label_els = []
    chart_x, chart_y, chart_w, chart_h = 24, 34, 322, 54
    step_x = chart_w / max(1, len(months) - 1)
    for i, (ym, val) in enumerate(months):
        px = round(chart_x + i * step_x, 1)
        py = round(chart_y + chart_h - (val / max_m) * chart_h, 1)
        pts.append((px, py, ym, val))
        dot_els.append(
            f'<circle cx="{px}" cy="{py}" r="3" fill="#38bdf8" stroke="#0b111c" stroke-width="1.5"/>'
        )
        if i in (0, len(months) // 2, len(months) - 1):
            label_els.append(
                f'<text x="{px}" y="{chart_y + chart_h + 18}" text-anchor="middle" class="mono" font-size="9" fill="#64748b">{ym[2:]}</text>'
            )

    poly_points = " ".join(f"{x},{y}" for x, y, _, _ in pts)
    path_d = "M " + " L ".join(f"{x} {y}" for x, y, _, _ in pts)
    area_points = f"{chart_x},{chart_y + chart_h} " + poly_points + f" {pts[-1][0]},{chart_y + chart_h}"

    cal = stats["calendar_days"][-(53 * 7) :]
    weeks = [cal[i : i + 7] for i in range(0, len(cal), 7)][-53:]
    heat_cells = []
    for wx, wk in enumerate(weeks):
        for dy, (dt, cnt) in enumerate(wk):
            cx = 44 + wx * 15.4
            cy = 224 + dy * 14.5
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
            pulse = (
                '<animate attributeName="opacity" values="1;0.55;1" dur="2.5s" repeatCount="indefinite"/>'
                if cnt > 14
                else ""
            )
            heat_cells.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="11.5" height="11.5" rx="2.5" fill="{fill}">'
                f"{pulse}<title>{dt}: {cnt} contributions</title></rect>"
            )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="360" viewBox="0 0 900 360" fill="none">
  <defs>
    <linearGradient id="actBg" x1="0" y1="0" x2="900" y2="360" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#080c13"/>
      <stop offset="100%" stop-color="#0e1420"/>
    </linearGradient>
    <linearGradient id="sparkFill" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#38bdf8" stop-opacity="0.02"/>
    </linearGradient>
    <style>
      .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }}
      .sans {{ font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
    </style>
  </defs>

  <rect x="1" y="1" width="898" height="358" rx="16" fill="url(#actBg)" stroke="#1e293b" stroke-width="1.5"/>
  <text x="28" y="34" class="sans" font-size="16" font-weight="700" fill="#f8fafc" letter-spacing="0.4">ACTIVITY VELOCITY, STREAKS &amp; HEATMAP</text>
  <text x="872" y="34" text-anchor="end" class="mono" font-size="10.5" fill="#94a3b8">{stats['total_cal_contribs']:,} TOTAL CONTRIBUTIONS</text>

  <g transform="translate(28, 52)">
    <rect x="0" y="0" width="224" height="126" rx="12" fill="#0c121e" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">ORG VS PERSONAL</text>
    <g transform="translate(58, 74)">
      <circle cx="0" cy="0" r="{radius}" stroke="#1e293b" stroke-width="10" fill="none"/>
      <circle cx="0" cy="0" r="{radius}" stroke="#ff2a4d" stroke-width="10" stroke-dasharray="{org_len:.2f} {circ:.2f}" stroke-linecap="round" transform="rotate(-90)" fill="none">
        <animate attributeName="opacity" values="0.95;0.7;0.95" dur="3.2s" repeatCount="indefinite"/>
      </circle>
      <text x="0" y="5" text-anchor="middle" class="mono" font-size="13.5" font-weight="700" fill="#ffffff">{org_pct}%</text>
    </g>
    <circle cx="116" cy="58" r="4" fill="#ff2a4d"/>
    <text x="126" y="62" class="sans" font-size="12" font-weight="600" fill="#f1f5f9">Orgs ({org_pct}%)</text>
    <text x="126" y="75" class="mono" font-size="9.5" fill="#64748b">{org_val:,} commits</text>
    <circle cx="116" cy="94" r="4" fill="#38bdf8"/>
    <text x="126" y="98" class="sans" font-size="12" font-weight="600" fill="#cbd5e1">Personal ({per_pct}%)</text>
    <text x="126" y="111" class="mono" font-size="9.5" fill="#64748b">{per_val:,} commits</text>
  </g>

  <g transform="translate(264, 52)">
    <rect x="0" y="0" width="224" height="126" rx="12" fill="#0c121e" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">CADENCE &amp; COLLAB</text>

    <text x="16" y="48" class="sans" font-size="12" fill="#94a3b8">Longest Streak</text>
    <text x="208" y="48" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#34d399">{stats['longest_streak']} days</text>

    <text x="16" y="69" class="sans" font-size="12" fill="#94a3b8">Current Streak</text>
    <text x="208" y="69" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#38bdf8">{stats['current_streak']} days</text>

    <text x="16" y="90" class="sans" font-size="12" fill="#94a3b8">Active Days</text>
    <text x="208" y="90" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#f8fafc">{stats['active_days']} days</text>

    <text x="16" y="111" class="sans" font-size="12" fill="#94a3b8">PRs &amp; Issues</text>
    <text x="208" y="111" text-anchor="end" class="mono" font-size="13" font-weight="700" fill="#a78bfa">{stats['total_prs']} PR · {stats['total_issues']} Iss</text>
  </g>

  <g transform="translate(500, 52)">
    <rect x="0" y="0" width="372" height="126" rx="12" fill="#0c121e" stroke="#1e293b"/>
    <text x="16" y="23" class="mono" font-size="10" fill="#94a3b8">MONTHLY CONTRIBUTION VELOCITY</text>
    <text x="356" y="23" text-anchor="end" class="mono" font-size="10" fill="#38bdf8">PEAK {max_m}</text>
    <polygon points="{area_points}" fill="url(#sparkFill)"/>
    <path d="{path_d}" fill="none" stroke="#38bdf8" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>
    {''.join(dot_els)}
    <circle r="5" fill="#ff2a4d" stroke="#ffffff" stroke-width="1.5">
      <animateMotion dur="5s" repeatCount="indefinite" path="{path_d}"/>
    </circle>
    {''.join(label_els)}
  </g>

  <rect x="28" y="190" width="844" height="150" rx="12" fill="#0c121e" stroke="#1e293b"/>
  <text x="44" y="212" class="mono" font-size="10.5" fill="#94a3b8">52-WEEK CONTRIBUTION MATRIX</text>
  <text x="720" y="212" class="mono" font-size="9.5" fill="#64748b">LESS</text>
  <rect x="752" y="203" width="10" height="10" rx="2" fill="#131b29"/>
  <rect x="766" y="203" width="10" height="10" rx="2" fill="#0e4466"/>
  <rect x="780" y="203" width="10" height="10" rx="2" fill="#0284c7"/>
  <rect x="794" y="203" width="10" height="10" rx="2" fill="#38bdf8"/>
  <rect x="808" y="203" width="10" height="10" rx="2" fill="#ff2a4d"/>
  <text x="824" y="212" class="mono" font-size="9.5" fill="#64748b">PEAK</text>
  {''.join(heat_cells)}
</svg>
'''


def render_footer_svg() -> str:
    return '''<svg xmlns="http://www.w3.org/2000/svg" width="900" height="100" viewBox="0 0 900 100" fill="none">
  <defs>
    <linearGradient id="waveGrad1" x1="0" y1="0" x2="900" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ff2a4d" stop-opacity="0.35"/>
      <stop offset="50%" stop-color="#38bdf8" stop-opacity="0.35"/>
      <stop offset="100%" stop-color="#34d399" stop-opacity="0.35"/>
    </linearGradient>
    <linearGradient id="waveGrad2" x1="0" y1="0" x2="900" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0.22"/>
      <stop offset="50%" stop-color="#a78bfa" stop-opacity="0.25"/>
      <stop offset="100%" stop-color="#ff2a4d" stop-opacity="0.22"/>
    </linearGradient>
    <clipPath id="footClip">
      <rect x="1" y="1" width="898" height="98" rx="16"/>
    </clipPath>
    <style>
      .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; }
    </style>
  </defs>
  <g clip-path="url(#footClip)">
    <rect x="1" y="1" width="898" height="98" rx="16" fill="#080c13"/>
    <path d="M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 100 L 0 100 Z" fill="url(#waveGrad1)">
      <animate attributeName="d"
        values="M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 100 L 0 100 Z;
                M 0 58 Q 150 84 300 58 T 600 58 T 900 58 L 900 100 L 0 100 Z;
                M 0 58 Q 150 28 300 58 T 600 58 T 900 58 L 900 100 L 0 100 Z"
        dur="6s" repeatCount="indefinite"/>
    </path>
    <path d="M 0 66 Q 180 86 360 66 T 720 66 T 900 66 L 900 100 L 0 100 Z" fill="url(#waveGrad2)">
      <animate attributeName="d"
        values="M 0 66 Q 180 86 360 66 T 720 66 T 900 66 L 900 100 L 0 100 Z;
                M 0 66 Q 180 38 360 66 T 720 66 T 900 66 L 900 100 L 0 100 Z;
                M 0 66 Q 180 86 360 66 T 720 66 T 900 66 L 900 100 L 0 100 Z"
        dur="7.5s" repeatCount="indefinite"/>
    </path>
    <text x="450" y="42" text-anchor="middle" class="mono" font-size="11.5" font-weight="600" fill="#cbd5e1" letter-spacing="1.2">BUILT FOR ASTEROIDS (NOTHING PHONE 3A / 3A PRO) • AOSP &amp; OPEN SOURCE</text>
  </g>
  <rect x="1" y="1" width="898" height="98" rx="16" stroke="#1e293b" stroke-width="1.5"/>
</svg>
'''


def render_org_ledger_markdown(stats: dict) -> str:
    lines = [
        f"> Auto-synced via GitHub GraphQL multi-branch scan (`{stats['updated_at']}`).  ",
        f"> **Total Commits:** `{stats['total_commits']:,}` (`{stats['org_gql_total']:,}` in organizations + `{stats['personal_gql'] + stats['total_restricted']:,}` personal/private) · **Live All-Branch Org Commits:** `{stats['org_live_total']:,}` across `{stats['org_repo_count']}` repositories in `{len(stats['orgs'])}` organizations.",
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
    lines.append("### 🔍 Repository-by-Repository Org Commit Breakdown")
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

    lines.append("")
    lines.append(
        "> **Upstream Impact:** Upstream `LineageOS/android_packages_apps_Settings` (`lineage-24.0`) and `asteroids` tree commits have also been synced/cherry-picked into 20+ downstream ROM organizations (`crdroidandroid`, `Evolution-X`, `PixelOS-AOSP`, `DerpFest-AOSP`, `BlissRoms`, `RisingOS-Revived`, `Project-Matrixx-Revived`, etc.)."
    )
    return "\n".join(lines).rstrip()


def build_readme(ledger_md: str) -> str:
    raw_base = f"https://raw.githubusercontent.com/{USERNAME}/.github/main/profile/assets"
    return f'''<div align="center">

<img src="{raw_base}/hero.svg" alt="Nayan Yogesh Chavare — Asteroids Maintainer" width="100%" />

<p align="center">
  <a href="mailto:nayanjinal23@gmail.com"><img src="https://img.shields.io/badge/Email-nayanjinal23%40gmail.com-D14836?style=flat-square&logo=gmail&logoColor=white" alt="Email" /></a>
  <a href="https://github.com/NayanChavare"><img src="https://img.shields.io/badge/GitHub-NayanChavare-181717?style=flat-square&logo=github&logoColor=white" alt="GitHub" /></a>
  <a href="https://github.com/The-Clover-Project"><img src="https://img.shields.io/badge/Clover_Project-Maintainer-2ea44f?style=flat-square&logo=android&logoColor=white" alt="Clover Project" /></a>
  <a href="https://github.com/TheCloverProject-Asteroids"><img src="https://img.shields.io/badge/Asteroids-SM7635-ff2a4d?style=flat-square&logo=android&logoColor=white" alt="Asteroids SM7635" /></a>
  <a href="https://git-wrapped.com"><img src="https://img.shields.io/badge/Git_Wrapped-2026-a78bfa?style=flat-square&logo=github&logoColor=white" alt="Git Wrapped" /></a>
  <a href="https://github.com/NayanChavare"><img src="https://komarev.com/ghpvc/?username=NayanChavare&style=flat-square&color=0e75b6&label=VIEWS" alt="Profile Views" /></a>
</p>

<img src="{raw_base}/about-bento.svg" alt="Engineering Focus and Stack" width="100%" />

<br />

<img src="{raw_base}/wrapped-2026.svg" alt="Year in Code — Git Wrapped Highlights" width="100%" />

</div>

---

## 🏢 Organization Commits & Ecosystem Impact

<div align="center">
  <img src="{raw_base}/org-commits.svg" alt="Organization Commits and Ecosystem Impact" width="100%" />
</div>

<br />

<!-- ORG-COMMITS-START -->
{ledger_md}
<!-- ORG-COMMITS-END -->

---

## 📈 Contribution Activity, Streaks & Heatmap

<div align="center">
  <img src="{raw_base}/activity-dashboard.svg" alt="Activity Velocity, Streaks and 52-Week Heatmap" width="100%" />
</div>

---

## 🚀 Featured Projects & Organizations

| Project / Organization | What It Does | Stack |
| :--- | :--- | :--- |
| **[TheCloverProject-Asteroids](https://github.com/TheCloverProject-Asteroids)** | Official Clover Project & PixelOS device, kernel (`6.1`/`6.6`), vendor, camera, and Dolby trees for Nothing Phone (3a) / (3a) Pro | `C` `C++` `Kotlin` `Shell` |
| **[Asteroids-AOSPA](https://github.com/Asteroids-AOSPA)** | Paranoid Android (AOSPA `calcite`) bringup, Qualcomm HALs, devicetrees, and vendor integration for `SM7635` | `C` `C++` `Makefile` `DTS` |
| **[PrismTube-Music](https://github.com/NayanChavare/PrismTube-Music)** | Modern YouTube Music client with clean Apple Music-inspired aesthetics | `Kotlin` `Android` |
| **[PrismTube](https://github.com/NayanChavare/PrismTube)** | Aesthetic YouTube & Music client with frosted-glass UI, ad-free playback, PiP, and background playback | `Kotlin` `Android` |

---

<div align="center">
  <img src="{raw_base}/footer.svg" alt="Built for Asteroids — AOSP & Open Source" width="100%" />
</div>
'''


def main() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    client = GitHubClient(get_token())
    stats = collect_data(client)

    (ASSETS_DIR / "hero.svg").write_text(render_hero_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "about-bento.svg").write_text(render_about_bento_svg(), encoding="utf-8")
    (ASSETS_DIR / "wrapped-2026.svg").write_text(render_wrapped_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "org-commits.svg").write_text(render_org_commits_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "activity-dashboard.svg").write_text(render_activity_svg(stats), encoding="utf-8")
    (ASSETS_DIR / "footer.svg").write_text(render_footer_svg(), encoding="utf-8")

    ledger_md = render_org_ledger_markdown(stats)
    readme_text = build_readme(ledger_md)
    PROFILE_README_PATH.write_text(readme_text, encoding="utf-8")
    ROOT_README_PATH.write_text(readme_text, encoding="utf-8")

    print(
        f"Generated SVGs and synced READMEs: {stats['total_commits']} total commits, "
        f"{stats['org_gql_total']} org commits across {len(stats['orgs'])} orgs "
        f"({stats['org_repo_count']} repos, {stats['org_live_total']} live branch commits)."
    )


if __name__ == "__main__":
    main()
