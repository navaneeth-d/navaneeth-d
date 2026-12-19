#!/usr/bin/env python3
"""Generate Tokyo-Night SVG stats cards from ALL authored commits.

Uses only Python's standard library (Python 3.9+ compatible).
Reads:
  GITHUB_USERNAME  (default: "navaneeth-d")
  GITHUB_TOKEN     (optional; strongly recommended in GitHub Actions for 5,000 req/hr limit)
  OUTPUT_DIR       (default: "assets")
  EXCLUDE_REPOS    (optional comma-separated list of "owner/repo" to skip)
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.github.com"

# Practice/onboarding repos that add noise (e.g. editing Contributors.md)
SKIP_REPO_PATTERNS = (
    "first-contrib",
    "1st-contrib",
    "firstcontribution",
    "first-contribution",
    "practice-open-source",
    "my-git-practice",
    "git-demo",
    "workshop-fork",
    "entrega-final",
    "repo-reparado",
    "proyecto-git",
)

# Extensions mapped to (Display Name, GitHub Linguist Color)
# Intentionally excludes .ipynb, .md, .json, .yaml, .yml, .txt, .csv, .svg, etc.
# so notebook output blobs, datasets, and docs do not distort code percentages.
EXT_TO_LANG: dict[str, tuple[str, str]] = {
    ".py": ("Python", "#3572A5"),
    ".pyw": ("Python", "#3572A5"),
    ".ts": ("TypeScript", "#3178c6"),
    ".tsx": ("TypeScript", "#3178c6"),
    ".mts": ("TypeScript", "#3178c6"),
    ".js": ("JavaScript", "#f1e05a"),
    ".jsx": ("JavaScript", "#f1e05a"),
    ".mjs": ("JavaScript", "#f1e05a"),
    ".cjs": ("JavaScript", "#f1e05a"),
    ".java": ("Java", "#b07219"),
    ".c": ("C", "#555555"),
    ".h": ("C", "#555555"),
    ".cc": ("C++", "#f34b7d"),
    ".cpp": ("C++", "#f34b7d"),
    ".cxx": ("C++", "#f34b7d"),
    ".hpp": ("C++", "#f34b7d"),
    ".rs": ("Rust", "#dea584"),
    ".dart": ("Dart", "#00B4AB"),
    ".svelte": ("Svelte", "#ff3e00"),
    ".vue": ("Vue", "#41b883"),
    ".go": ("Go", "#00ADD8"),
    ".kt": ("Kotlin", "#A97BFF"),
    ".kts": ("Kotlin", "#A97BFF"),
    ".swift": ("Swift", "#F05138"),
    ".rb": ("Ruby", "#701516"),
    ".php": ("PHP", "#4F5D95"),
    ".cs": ("C#", "#178600"),
    ".html": ("HTML", "#e34c26"),
    ".htm": ("HTML", "#e34c26"),
    ".css": ("CSS", "#663399"),
    ".scss": ("SCSS", "#c6538c"),
    ".sh": ("Shell", "#89e051"),
    ".bash": ("Shell", "#89e051"),
    ".zsh": ("Shell", "#89e051"),
    ".sql": ("SQL", "#e38c00"),
    ".tf": ("HCL", "#844FBA"),
    ".hcl": ("HCL", "#844FBA"),
    ".r": ("R", "#198CE7"),
    ".scala": ("Scala", "#c22d40"),
    ".lua": ("Lua", "#000080"),
    ".wat": ("WebAssembly", "#04133b"),
}

SPECIAL_FILENAMES: dict[str, tuple[str, str]] = {
    "dockerfile": ("Dockerfile", "#384d54"),
    "makefile": ("Makefile", "#427819"),
    "jenkinsfile": ("Groovy", "#4298b8"),
}

IGNORED_PATH_PARTS = (
    "/node_modules/",
    "/vendor/",
    "/dist/",
    "/build/",
    "/.next/",
    "/.nuxt/",
    "/pods/",
    "/.gradle/",
    "/__pycache__/",
    "/.venv/",
    "/venv/",
    "/target/",
)

IGNORED_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".map",
    ".g.dart",
    ".freezed.dart",
    ".pb.go",
    ".lock",
)

IGNORED_FILENAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "uv.lock",
    "cargo.lock",
    "poetry.lock",
    "pubspec.lock",
    "generatedpluginregistrant.java",
    "generatedpluginregistrant.swift",
    "generated_plugin_registrant.cc",
    "generated_plugin_registrant.h",
}

# Ignore single-file dumps larger than this to avoid vendored code skewing percentages
MAX_FILE_ADDITIONS = 5000


class GitHubClient:
    def __init__(self, token: str | None) -> None:
        self.token = token
        self.headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "navaneeth-d-profile-stats",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def get(self, path_or_url: str, params: dict[str, str | int] | None = None) -> tuple[object | None, dict[str, str]]:
        url = path_or_url if path_or_url.startswith("http") else f"{API_BASE}{path_or_url}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"

        for attempt in range(4):
            req = urllib.request.Request(url, headers=self.headers)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    headers = {k.lower(): v for k, v in resp.headers.items()}
                    return json.loads(resp.read().decode("utf-8")), headers
            except urllib.error.HTTPError as exc:
                status = exc.code
                resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
                if status in (404, 409, 422, 451):
                    return None, resp_headers
                if status in (403, 429):
                    retry_after = resp_headers.get("retry-after")
                    remaining = resp_headers.get("x-ratelimit-remaining")
                    reset_ts = resp_headers.get("x-ratelimit-reset")
                    if retry_after and retry_after.isdigit():
                        wait = min(int(retry_after) + 1, 65)
                    elif remaining == "0" and reset_ts and reset_ts.isdigit():
                        wait = min(max(int(reset_ts) - int(time.time()) + 2, 2), 90)
                    else:
                        wait = 3 * (attempt + 1)
                    if attempt < 3:
                        print(f"[rate-limit {status}] waiting {wait}s for {url}", file=sys.stderr)
                        time.sleep(wait)
                        continue
                    print(f"[warn] giving up after {status} on {url}", file=sys.stderr)
                    return None, resp_headers
                if status >= 500 and attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"[warn] HTTP {status} on {url}", file=sys.stderr)
                return None, resp_headers
            except Exception as exc:
                if attempt < 3:
                    time.sleep(2 * (attempt + 1))
                    continue
                print(f"[warn] error {exc} on {url}", file=sys.stderr)
                return None, {}
        return None, {}


def should_skip_repo(full_name: str, extra_excludes: set[str]) -> bool:
    low = full_name.lower()
    if low in extra_excludes:
        return True
    repo_part = low.split("/", 1)[-1]
    return any(pat in repo_part for pat in SKIP_REPO_PATTERNS)


def detect_language(filename: str) -> tuple[str, str] | None:
    norm = "/" + filename.replace("\\", "/").lower()
    if any(part in norm for part in IGNORED_PATH_PARTS):
        return None
    base = norm.rsplit("/", 1)[-1]
    if base in IGNORED_FILENAMES or any(base.endswith(suf) for suf in IGNORED_SUFFIXES):
        return None
    if base in SPECIAL_FILENAMES:
        return SPECIAL_FILENAMES[base]
    # Handle Dockerfile.* variants
    if base.startswith("dockerfile."):
        return SPECIAL_FILENAMES["dockerfile"]
    _, dot, ext = base.rpartition(".")
    if not dot:
        return None
    return EXT_TO_LANG.get(f".{ext}")


def search_commit_repos_and_shas(
    client: GitHubClient, username: str, extra_excludes: set[str]
) -> tuple[dict[str, set[str]], set[str]]:
    """Find authored commits across all public repos using GitHub commit search."""
    repo_shas: dict[str, set[str]] = {}
    all_repos: set[str] = set()

    def fetch_query(q: str) -> int:
        total = 0
        for page in range(1, 11):
            data, _ = client.get(
                "/search/commits",
                {"q": q, "sort": "committer-date", "order": "desc", "per_page": 100, "page": page},
            )
            if not isinstance(data, dict):
                break
            total = int(data.get("total_count", 0))
            items = data.get("items") or []
            if not items:
                break
            for item in items:
                repo = (item.get("repository") or {}).get("full_name")
                sha = item.get("sha")
                if not repo or not sha or should_skip_repo(repo, extra_excludes):
                    continue
                all_repos.add(repo)
                repo_shas.setdefault(repo, set()).add(sha)
            if len(items) < 100:
                break
            # Respect search API secondary rate limits
            time.sleep(2.1)
        return total

    base_q = f"author:{username}"
    total = fetch_query(base_q)
    # If ever above 1,000 indexed commits, split by year to bypass the 1,000-result cap
    if total > 1000:
        this_year = datetime.now(timezone.utc).year
        for year in range(2020, this_year + 1):
            fetch_query(f"{base_q} committer-date:{year}-01-01..{year}-12-31")

    return repo_shas, all_repos


def search_pr_stats(client: GitHubClient, username: str, extra_excludes: set[str]) -> tuple[int, int, set[str]]:
    pr_repos: set[str] = set()
    total_prs = 0
    merged_prs = 0

    data, _ = client.get("/search/issues", {"q": f"author:{username} type:pr", "per_page": 100, "page": 1})
    if isinstance(data, dict):
        total_prs = int(data.get("total_count", 0))
        for item in data.get("items") or []:
            repo_url = item.get("repository_url", "")
            repo = repo_url.replace(f"{API_BASE}/repos/", "")
            if repo and not should_skip_repo(repo, extra_excludes):
                pr_repos.add(repo)

    time.sleep(1.5)
    mdata, _ = client.get("/search/issues", {"q": f"author:{username} type:pr is:merged", "per_page": 1})
    if isinstance(mdata, dict):
        merged_prs = int(mdata.get("total_count", 0))

    return total_prs, merged_prs, pr_repos


def list_owned_repos(client: GitHubClient, username: str, extra_excludes: set[str]) -> set[str]:
    repos: set[str] = set()
    for page in range(1, 5):
        data, _ = client.get(f"/users/{username}/repos", {"per_page": 100, "page": page, "type": "owner"})
        if not isinstance(data, list) or not data:
            break
        for r in data:
            fn = r.get("full_name")
            if not fn or r.get("fork") or should_skip_repo(fn, extra_excludes):
                continue
            repos.add(fn)
        if len(data) < 100:
            break
    return repos


def fetch_repo_info(client: GitHubClient, full_name: str, cache: dict[str, dict]) -> dict:
    if full_name not in cache:
        data, _ = client.get(f"/repos/{full_name}")
        cache[full_name] = data if isinstance(data, dict) else {}
    return cache[full_name]


def fetch_repo_authored_commits(client: GitHubClient, full_name: str, username: str) -> list[str]:
    shas: list[str] = []
    for page in range(1, 11):
        data, _ = client.get(f"/repos/{full_name}/commits", {"author": username, "per_page": 100, "page": page})
        if not isinstance(data, list) or not data:
            break
        for c in data:
            sha = c.get("sha")
            if sha:
                shas.append(sha)
        if len(data) < 100:
            break
    return shas


def collect_stats(username: str, token: str | None, extra_excludes: set[str]) -> dict:
    client = GitHubClient(token)

    print(f"Collecting authored commits for @{username}...", file=sys.stderr)
    repo_shas, search_repos = search_commit_repos_and_shas(client, username, extra_excludes)
    owned_repos = list_owned_repos(client, username, extra_excludes)
    total_prs, merged_prs, pr_repos = search_pr_stats(client, username, extra_excludes)

    candidate_repos = sorted(owned_repos | search_repos | pr_repos)
    print(f"Discovered {len(candidate_repos)} candidate repos (owned={len(owned_repos)}, search={len(search_repos)}, pr={len(pr_repos)})", file=sys.stderr)

    # Fetch repo metadata so we prefer non-fork upstream repos when deduplicating commit SHAs
    repo_info_cache: dict[str, dict] = {}
    for repo in candidate_repos:
        fetch_repo_info(client, repo, repo_info_cache)

    # Also pull commits directly from each repo's default branch to catch very recent / unindexed commits
    for repo in candidate_repos:
        info = repo_info_cache.get(repo, {})
        if not info:
            continue
        direct_shas = fetch_repo_authored_commits(client, repo, username)
        if direct_shas:
            repo_shas.setdefault(repo, set()).update(direct_shas)

    # Sort repos so non-forks come before forks, and username-owned before others on ties
    def repo_priority(full_name: str) -> tuple[int, int, str]:
        info = repo_info_cache.get(full_name, {})
        is_fork = 1 if info.get("fork") else 0
        is_owned = 0 if full_name.lower().startswith(f"{username.lower()}/") else 1
        return (is_fork, is_owned, full_name.lower())

    ordered_repos = sorted(repo_shas.keys(), key=repo_priority)

    seen_shas: set[str] = set()
    lang_bytes: dict[str, int] = {}
    lang_colors: dict[str, str] = {}
    total_additions = 0
    total_commits = 0
    active_owned: set[str] = set()
    active_external: set[str] = set()

    for repo in ordered_repos:
        shas = sorted(repo_shas[repo])
        repo_counted = False
        for sha in shas:
            if sha in seen_shas:
                continue
            commit_data, _ = client.get(f"/repos/{repo}/commits/{sha}")
            if not isinstance(commit_data, dict):
                continue
            seen_shas.add(sha)

            # Skip merge commits so teammates' merged code is not double-counted
            if len(commit_data.get("parents") or []) > 1:
                continue

            total_commits += 1
            repo_counted = True

            for f in commit_data.get("files") or []:
                fname = f.get("filename") or ""
                adds = int(f.get("additions") or 0)
                if adds <= 0 or adds > MAX_FILE_ADDITIONS:
                    continue
                detected = detect_language(fname)
                if not detected:
                    continue
                lang, color = detected
                lang_bytes[lang] = lang_bytes.get(lang, 0) + adds
                lang_colors[lang] = color
                total_additions += adds

        if repo_counted:
            if repo.lower().startswith(f"{username.lower()}/"):
                active_owned.add(repo)
            else:
                active_external.add(repo)

    ranked_langs = sorted(lang_bytes.items(), key=lambda x: -x[1])
    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    return {
        "username": username,
        "updated_at": updated_at,
        "total_commits": total_commits,
        "total_additions": total_additions,
        "owned_repos": len(active_owned),
        "external_repos": len(active_external),
        "total_repos": len(active_owned) + len(active_external),
        "total_prs": total_prs,
        "merged_prs": merged_prs,
        "languages": [
            {"name": name, "lines": lines, "color": lang_colors[name]}
            for name, lines in ranked_langs
        ],
    }


def fmt_num(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}k"
    return f"{n:,}"


def render_top_langs_svg(stats: dict) -> str:
    width, height = 430, 195
    langs = stats["languages"][:8]
    total_lines = sum(item["lines"] for item in langs) or 1

    # Stacked horizontal progress bar
    bar_x, bar_y, bar_w, bar_h = 25, 52, width - 50, 9
    segments: list[str] = []
    cur_x = 0.0
    for idx, item in enumerate(langs):
        pct = item["lines"] / total_lines
        seg_w = max(pct * bar_w, 2.0) if pct > 0 else 0.0
        if idx == len(langs) - 1:
            seg_w = max(bar_w - cur_x, 0.0)
        delay = 0.08 * idx
        segments.append(
            f'<rect x="{bar_x + cur_x:.2f}" y="{bar_y}" width="0" height="{bar_h}" fill="{item["color"]}">'
            f'<animate attributeName="width" from="0" to="{seg_w:.2f}" dur="0.7s" begin="{delay:.2f}s" fill="freeze" '
            f'calcMode="spline" keySplines="0.22 1 0.36 1" keyTimes="0;1" />'
            f"</rect>"
        )
        cur_x += seg_w

    # 2-column legend
    legend_rows: list[str] = []
    for i, item in enumerate(langs):
        col = i % 2
        row = i // 2
        lx = 25 + col * 195
        ly = 84 + row * 22
        pct_text = f"{(item['lines'] / total_lines) * 100:.1f}%"
        safe_name = html.escape(item["name"])
        legend_rows.append(
            f'<g transform="translate({lx}, {ly})">'
            f'<circle cx="5" cy="-4" r="4.5" fill="{item["color"]}" />'
            f'<text x="16" y="0" class="lang-name">{safe_name}</text>'
            f'<text x="185" y="0" text-anchor="end" class="lang-pct">{pct_text}</text>'
            f"</g>"
        )

    footnote = (
        f'{stats["total_commits"]} authored commits · '
        f'{stats["total_repos"]} repos ({stats["external_repos"]} external)'
    )
    if not langs:
        legend_rows.append(
            '<text x="25" y="102" class="lang-name">No code language data found yet.</text>'
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Top Languages across all authored commits">
  <style>
    .title {{ font: 700 15px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #7aa2f7; }}
    .sub {{ font: 400 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #7982a9; }}
    .lang-name {{ font: 500 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #c0caf5; }}
    .lang-pct {{ font: 400 11.5px "JetBrains Mono", ui-monospace, SFMono-Regular, monospace; fill: #9aa5ce; }}
  </style>
  <defs>
    <clipPath id="bar-clip">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4.5" ry="4.5" />
    </clipPath>
  </defs>
  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="#1a1b27" stroke="#292e42" />
  <text x="25" y="33" class="title">Top Languages (All Commits)</text>
  <text x="{width - 25}" y="33" text-anchor="end" class="sub">by authored lines</text>
  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4.5" fill="#292e42" />
  <g clip-path="url(#bar-clip)">
    {"".join(segments)}
  </g>
  {"".join(legend_rows)}
  <line x1="25" y1="{height - 30}" x2="{width - 25}" y2="{height - 30}" stroke="#292e42" stroke-width="1" />
  <text x="25" y="{height - 12}" class="sub">{html.escape(footnote)}</text>
  <text x="{width - 25}" y="{height - 12}" text-anchor="end" class="sub">{html.escape(stats["updated_at"])}</text>
</svg>
"""


def render_commit_stats_svg(stats: dict) -> str:
    width, height = 430, 195
    tiles = [
        ("Authored Commits", fmt_num(stats["total_commits"]), "#7aa2f7"),
        ("Repos Contributed", f'{stats["total_repos"]} ({stats["external_repos"]} ext)', "#bb9af7"),
        ("Code Lines Added", fmt_num(stats["total_additions"]), "#7dcfff"),
        ("Pull Requests", f'{stats["total_prs"]} ({stats["merged_prs"]} merged)', "#9ece6a"),
    ]

    cells: list[str] = []
    for i, (label, value, accent) in enumerate(tiles):
        col = i % 2
        row = i // 2
        tx = 25 + col * 195
        ty = 52 + row * 56
        delay = 0.08 * i
        cells.append(
            f'<g transform="translate({tx}, {ty})" opacity="0">'
            f'<animate attributeName="opacity" from="0" to="1" dur="0.5s" begin="{delay:.2f}s" fill="freeze" />'
            f'<rect width="185" height="46" rx="8" fill="#24283b" stroke="#2f354f" />'
            f'<rect x="0" y="10" width="3" height="26" rx="1.5" fill="{accent}" />'
            f'<text x="14" y="19" class="label">{html.escape(label)}</text>'
            f'<text x="14" y="37" class="val">{html.escape(value)}</text>'
            f"</g>"
        )

    footnote = f'Owned ({stats["owned_repos"]}) + external ({stats["external_repos"]}) · deduplicated by SHA'
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Authored Commit Stats across owned and contributed repositories">
  <style>
    .title {{ font: 700 15px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #7aa2f7; }}
    .sub {{ font: 400 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #7982a9; }}
    .label {{ font: 500 10.5px -apple-system, BlinkMacSystemFont, "Segoe UI", Ubuntu, sans-serif; fill: #9aa5ce; }}
    .val {{ font: 700 15px "JetBrains Mono", ui-monospace, SFMono-Regular, monospace; fill: #c0caf5; }}
  </style>
  <rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="#1a1b27" stroke="#292e42" />
  <text x="25" y="33" class="title">{html.escape(stats["username"])}&#39;s Code Impact</text>
  <text x="{width - 25}" y="33" text-anchor="end" class="sub">all public repos</text>
  {"".join(cells)}
  <line x1="25" y1="{height - 30}" x2="{width - 25}" y2="{height - 30}" stroke="#292e42" stroke-width="1" />
  <text x="25" y="{height - 12}" class="sub">{html.escape(footnote)}</text>
  <text x="{width - 25}" y="{height - 12}" text-anchor="end" class="sub">{html.escape(stats["updated_at"])}</text>
</svg>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate GitHub profile SVG stats from all authored commits.")
    parser.add_argument("--demo", action="store_true", help="Render sample SVGs without calling the GitHub API.")
    args = parser.parse_args()

    username = os.getenv("GITHUB_USERNAME", "navaneeth-d").strip()
    token = os.getenv("GITHUB_TOKEN", "").strip() or None
    out_dir = Path(os.getenv("OUTPUT_DIR", "assets"))
    extra_excludes = {
        r.strip().lower() for r in os.getenv("EXCLUDE_REPOS", "").split(",") if r.strip()
    }

    if args.demo:
        stats = {
            "username": username,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "total_commits": 250,
            "total_additions": 18420,
            "owned_repos": 11,
            "external_repos": 9,
            "total_repos": 20,
            "total_prs": 5,
            "merged_prs": 3,
            "languages": [
                {"name": "Python", "lines": 6200, "color": "#3572A5"},
                {"name": "TypeScript", "lines": 4100, "color": "#3178c6"},
                {"name": "Dart", "lines": 3200, "color": "#00B4AB"},
                {"name": "C", "lines": 1800, "color": "#555555"},
                {"name": "Java", "lines": 1200, "color": "#b07219"},
                {"name": "Svelte", "lines": 920, "color": "#ff3e00"},
                {"name": "Rust", "lines": 600, "color": "#dea584"},
                {"name": "Shell", "lines": 400, "color": "#89e051"},
            ],
        }
    else:
        stats = collect_stats(username, token, extra_excludes)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "top-langs.svg").write_text(render_top_langs_svg(stats), encoding="utf-8")
    (out_dir / "commit-stats.svg").write_text(render_commit_stats_svg(stats), encoding="utf-8")

    # Clean log summary (also useful in GitHub Actions logs)
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
