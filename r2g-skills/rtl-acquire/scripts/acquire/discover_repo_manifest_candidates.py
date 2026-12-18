#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import urllib.parse
import urllib.request
import urllib.error
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


import sys

_SKILL_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(_SKILL_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS_DIR))
from skill_env import (
    default_downloads_root,
    workspace_path,
)
from common import acquire_filters as filters

DEFAULT_OUT_CSV = workspace_path("manifests/repo_manifest_candidates.csv")
DEFAULT_OUT_MD = workspace_path("manifests/repo_manifest_candidates.md")
DEFAULT_DOWNLOADS = default_downloads_root()
GITHUB_SEARCH_URL = "https://api.github.com/search/repositories"
GITLAB_SEARCH_URL = "https://gitlab.com/api/v4/projects"
GITEE_SEARCH_URL = "https://gitee.com/api/v5/search/repositories"

POSITIVE_KEYWORDS = {
    "ethernet",
    "axi",
    "axil",
    "wishbone",
    "wb",
    "usb",
    "uart",
    "spi",
    "i2c",
    "bridge",
    "interconnect",
    "crossbar",
    "dma",
    "controller",
    "core",
    "mac",
    "udp",
    "ip",
    "riscv",
    "verilog",
    "rtl",
}

NEGATIVE_KEYWORDS = {
    "test",
    "tb",
    "uvm",
    "cocotb",
    "verification",
    "driver",
    "firmware",
    "software",
    "toolchain",
    "litex",
    "linux",
    "os",
}

MEDIUM_SIZE_HINTS = {
    "controller",
    "bridge",
    "adapter",
    "cdc",
    "register",
    "fifo",
    "uart",
    "spi",
    "i2c",
    "irq",
    "usb",
}

LARGE_SIZE_HINTS = {
    "ethernet",
    "crossbar",
    "interconnect",
    "dma",
    "complete",
    "mac",
    "udp",
    "ip",
    "cpu",
    "riscv",
    "axi",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def infer_dest_name(repo_url: str) -> str:
    name = repo_url.rstrip("/").rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    return name


def normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def github_auth_headers() -> dict[str, str]:
    """A token only raises the rate limit (60 -> 5000 listing calls an hour); it
    is read from the environment and never written anywhere."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    return {"Authorization": f"Bearer {token}"} if token else {}


def json_get(url: str, *, headers: dict[str, str] | None = None) -> dict | list:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "rtl-acquire",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


class RateLimited(Exception):
    pass


def github_tree(full_name: str, branch: str) -> tuple[list[tuple[str, int]], bool, int | None]:
    """The repository's whole file listing in ONE call, nothing downloaded:
    ([(path, bytes)], truncated, API calls left this hour)."""
    ref = urllib.parse.quote(branch or "HEAD", safe="")
    url = f"https://api.github.com/repos/{full_name}/git/trees/{ref}?recursive=1"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "rtl-acquire",
        **github_auth_headers()})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            left = resp.headers.get("X-RateLimit-Remaining")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429) and (exc.headers.get("X-RateLimit-Remaining") == "0"
                                       or exc.code == 429):
            raise RateLimited(str(exc)) from exc
        raise
    entries = [(e.get("path", ""), int(e.get("size") or 0))
               for e in payload.get("tree", []) if e.get("type") == "blob"]
    return entries, bool(payload.get("truncated")), int(left) if left and left.isdigit() else None


def prescreen_rows(rows: list[dict], spec: "filters.FilterSpec", *, limit: int, cache_dir: Path,
                   reserve: int = 2, fetch_tree=None) -> dict[str, int]:
    """Stage 1: screen the best `limit` GitHub rows on their file listing.

    One API call per repository instead of one clone. A listing is cached by
    (repository, last push), so a later round re-reads it for free. Rows that
    were not screened (other backends, budget spent, API error) keep
    prescreen=not_checked: unknown, never a pass or a reject.
    """
    fetch_tree = fetch_tree or github_tree
    counts = {"checked": 0, "cached": 0, "rejected": 0, "not_checked": 0}
    budget_left = True
    for row in rows:
        row.update({"est_rtl_loc": "", "hdl_files": "", "testbench_files": "",
                    "macro_hints": "", "prescreen": "not_checked", "prescreen_reason": "",
                    "filter_fit": ""})
    for row in rows[: max(0, limit)]:
        if row.get("backend") != "github" or not budget_left:
            continue
        key = re.sub(r"[^A-Za-z0-9_.-]+", "__", f"{row['full_name']}@{row.get('pushed_at', '')}")
        cache = cache_dir / f"{key}.json"
        tree = None
        if cache.is_file():
            try:
                tree = json.loads(cache.read_text(encoding="utf-8"))
                counts["cached"] += 1
            except (OSError, json.JSONDecodeError):
                tree = None
        if tree is None:
            try:
                entries, truncated, left = fetch_tree(row["full_name"], row.get("branch", ""))
            except RateLimited:
                budget_left = False
                row["prescreen_reason"] = "listing budget spent (set GITHUB_TOKEN for 5000/hour)"
                continue
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                row["prescreen_reason"] = f"listing unavailable: {type(exc).__name__}"
                continue
            tree = filters.summarize_tree(entries, truncated=truncated)
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(tree), encoding="utf-8")
            except OSError:
                pass
            if left is not None and left <= reserve:
                budget_left = False
        verdict = filters.prescreen_repo(spec, tree)
        counts["checked"] += 1
        row.update({
            "est_rtl_loc": verdict["est_rtl_loc"], "hdl_files": tree["hdl_files"],
            "testbench_files": tree["testbench_file_count"],
            "macro_hints": "+".join(Path(h).name for h in tree["macro_hints"][:4]),
            "prescreen": verdict["verdict"],
            "prescreen_reason": filters.reason_text(verdict, (filters.REJECT,))
            or filters.reason_text(verdict, (filters.UNKNOWN,)),
            "filter_fit": verdict["fit"],
        })
        if verdict["verdict"] == filters.REJECT:
            counts["rejected"] += 1
            row["clone_decision"] = "skip_filter"
    counts["not_checked"] = sum(1 for r in rows if r["prescreen"] == "not_checked")
    return counts


def filter_order_key(row: dict) -> tuple:
    """Clone order under filters: screened and still possible first (best fit
    first), then the ones whose listing was never read, then the rejects."""
    return (row["prescreen"] == filters.REJECT,
            row["prescreen"] == "not_checked",
            -float(row["filter_fit"] or 0.0),
            -int(row["score"]), -int(row["stars"]), row["full_name"])


def github_search(query: str, *, per_page: int, page: int) -> list[dict]:
    params = {
        "q": query,
        "sort": "stars",
        "order": "desc",
        "per_page": str(per_page),
        "page": str(page),
    }
    url = f"{GITHUB_SEARCH_URL}?{urllib.parse.urlencode(params)}"
    payload = json_get(url, headers={"Accept": "application/vnd.github+json",
                                     **github_auth_headers()})
    return payload.get("items", [])


def gitlab_search(query: str, *, per_page: int, page: int, base_url: str) -> list[dict]:
    params = {
        "search": query,
        "simple": "true",
        "order_by": "star_count",
        "sort": "desc",
        "per_page": str(per_page),
        "page": str(page),
    }
    url = f"{base_url.rstrip('/')}/api/v4/projects?{urllib.parse.urlencode(params)}"
    payload = json_get(url)
    return payload if isinstance(payload, list) else []


def gitee_search(query: str, *, per_page: int, page: int, base_url: str) -> list[dict]:
    params = {
        "q": query,
        "sort": "stars_count",
        "order": "desc",
        "per_page": str(per_page),
        "page": str(page),
    }
    url = f"{base_url.rstrip('/')}/api/v5/search/repositories?{urllib.parse.urlencode(params)}"
    payload = json_get(url)
    return payload if isinstance(payload, list) else []


def repo_score(item: dict, *, preferred_sizes: set[str], quality_profile: str) -> tuple[int, str, str]:
    name = normalize_text(item.get("name", ""))
    desc = normalize_text(item.get("description", ""))
    full = normalize_text(item.get("full_name", ""))
    text = " ".join(filter(None, [name, desc, full]))
    stars = int(item.get("stargazers_count", 0))

    positive = sum(1 for token in POSITIVE_KEYWORDS if token in text)
    negative = sum(1 for token in NEGATIVE_KEYWORDS if token in text)

    medium_hits = sum(1 for token in MEDIUM_SIZE_HINTS if token in text)
    large_hits = sum(1 for token in LARGE_SIZE_HINTS if token in text)

    size_guess = "unknown"
    if large_hits > medium_hits and large_hits > 0:
        size_guess = "large"
    elif medium_hits > 0:
        size_guess = "medium"

    score = positive * 10 - negative * 12 + min(stars, 200)
    if quality_profile == "pure_rtl":
        if "verilog" in text or "rtl" in text:
            score += 15
        if "systemverilog" in text:
            score -= 5
    if preferred_sizes:
        if size_guess in preferred_sizes:
            score += 20
        elif size_guess != "unknown":
            score -= 5

    rationale_bits: list[str] = []
    if stars:
        rationale_bits.append(f"stars={stars}")
    if positive:
        rationale_bits.append(f"positive_keywords={positive}")
    if negative:
        rationale_bits.append(f"negative_keywords={negative}")
    if size_guess != "unknown":
        rationale_bits.append(f"size_guess={size_guess}")
    rationale = "; ".join(rationale_bits) if rationale_bits else "heuristic_score_only"
    return score, size_guess, rationale


def quality_bucket(score: int) -> str:
    if score >= 80:
        return "recommended_now"
    if score >= 45:
        return "review"
    return "conditional"


def make_query(keywords: list[str], language: str, qualifiers: list[str] | None = None) -> str:
    parts = [kw.strip() for kw in keywords if kw.strip()]
    if language:
        parts.append(f"language:{language}")
    parts.extend(qualifiers or [])
    return " ".join(parts)


def canonical_item(item: dict, *, backend: str) -> dict[str, object]:
    if backend == "github":
        return {
            "repo_url": item.get("html_url", ""),
            "full_name": item.get("full_name", ""),
            "name": item.get("name", ""),
            "description": item.get("description", "") or "",
            "stars": int(item.get("stargazers_count", 0) or 0),
            "default_branch": item.get("default_branch", ""),
            "pushed_at": item.get("pushed_at", ""),
            "backend": backend,
            "size_kb": int(item.get("size", 0) or 0),
            "topics": list(item.get("topics") or []),
            "license": ((item.get("license") or {}).get("spdx_id") or ""),
        }
    if backend == "gitlab":
        web_url = item.get("web_url", "")
        return {
            "repo_url": web_url,
            "full_name": item.get("path_with_namespace", "") or item.get("name_with_namespace", "") or item.get("name", ""),
            "name": item.get("path", "") or item.get("name", ""),
            "description": item.get("description", "") or "",
            "stars": int(item.get("star_count", 0) or 0),
            "default_branch": item.get("default_branch", "") or "main",
            "pushed_at": item.get("last_activity_at", ""),
            "backend": backend,
        }
    if backend == "gitee":
        web_url = item.get("html_url", "")
        full_name = item.get("full_name", "") or f"{item.get('namespace', {}).get('path', '')}/{item.get('path', '')}".strip("/")
        return {
            "repo_url": web_url,
            "full_name": full_name,
            "name": item.get("path", "") or item.get("name", ""),
            "description": item.get("description", "") or "",
            "stars": int(item.get("stargazers_count", 0) or item.get("stars_count", 0) or 0),
            "default_branch": item.get("default_branch", "") or "master",
            "pushed_at": item.get("pushed_at", ""),
            "backend": backend,
        }
    raise ValueError(f"unsupported backend: {backend}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Search code-hosting backends and generate a repo_manifest_candidates shortlist for graph expansion.")
    parser.add_argument("--keyword", action="append", default=[], help="Keyword query. May be repeated.")
    parser.add_argument("--min-stars", type=int, default=5)
    parser.add_argument("--language", default="Verilog")
    parser.add_argument("--backend", action="append", choices=["github", "gitlab", "gitee"], default=[])
    parser.add_argument("--gitlab-base-url", default="https://gitlab.com")
    parser.add_argument("--gitee-base-url", default="https://gitee.com")
    parser.add_argument("--preferred-size", choices=["medium", "large"], action="append", default=[])
    parser.add_argument("--quality-profile", choices=["pure_rtl", "broad"], default="pure_rtl")
    parser.add_argument("--per-query-limit", type=int, default=20)
    parser.add_argument("--pages", type=int, default=1)
    parser.add_argument("--downloads-root", type=Path, default=DEFAULT_DOWNLOADS)
    parser.add_argument("--out-csv", type=Path, default=DEFAULT_OUT_CSV)
    parser.add_argument("--out-md", type=Path, default=DEFAULT_OUT_MD)
    parser.add_argument("--prescreen-limit", type=int, default=12,
                        help="with filters set: screen this many of the best-scoring GitHub "
                             "repositories on their file listing (one API call each, no clone). "
                             "0 disables. Unauthenticated GitHub allows 60 listings an hour; "
                             "export GITHUB_TOKEN for 5000.")
    parser.add_argument("--tree-cache-dir", type=Path, default=None,
                        help="where file listings are cached, keyed by repository + last push "
                             "(default: .tree_cache beside --out-csv)")
    filters.add_cli_args(parser)
    args = parser.parse_args()

    if not args.keyword:
        raise SystemExit("at least one --keyword is required")
    try:
        spec = filters.FilterSpec.from_args(args)
    except ValueError as exc:
        raise SystemExit(f"bad filter: {exc}")
    # Stage 0: qualifiers ride the search itself, so they cost nothing.
    qualifiers = {"github": filters.github_qualifiers(spec) if spec.active else []}

    backends = args.backend or ["github"]
    preferred_sizes = set(args.preferred_size)
    by_repo: dict[str, dict] = {}
    by_query_count: dict[str, int] = defaultdict(int)
    backend_failures: list[dict[str, str]] = []

    for backend in backends:
        for keyword in args.keyword:
            query = make_query([keyword], args.language, qualifiers.get(backend))
            for page in range(1, args.pages + 1):
                try:
                    if backend == "github":
                        items = github_search(query, per_page=min(args.per_query_limit, 100), page=page)
                    elif backend == "gitlab":
                        items = gitlab_search(query, per_page=min(args.per_query_limit, 100), page=page, base_url=args.gitlab_base_url)
                    elif backend == "gitee":
                        items = gitee_search(query, per_page=min(args.per_query_limit, 100), page=page, base_url=args.gitee_base_url)
                    else:
                        items = []
                except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                    failure = {
                        "backend": str(backend),
                        "keyword": str(keyword),
                        "page": str(page),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    }
                    backend_failures.append(failure)
                    print(
                        "[discover][warning] backend query failed: "
                        f"backend={backend} keyword={keyword!r} page={page} "
                        f"error_type={type(exc).__name__} error={exc}",
                        flush=True,
                    )
                    continue
                for raw_item in items:
                    item = canonical_item(raw_item, backend=backend)
                    stars = int(item.get("stars", 0))
                    if stars < args.min_stars:
                        continue
                    repo_url = str(item.get("repo_url", ""))
                    if not repo_url:
                        continue
                    full_name = str(item.get("full_name", ""))
                    name = str(item.get("name", ""))
                    desc = str(item.get("description", ""))
                    score, size_guess, rationale = repo_score(
                        {
                            "name": name,
                            "description": desc,
                            "full_name": full_name,
                            "stargazers_count": stars,
                        },
                        preferred_sizes=preferred_sizes,
                        quality_profile=args.quality_profile,
                    )
                    nudge, nudge_bits = filters.score_adjustment(
                        spec, f"{name} {desc}", item.get("topics") or ())
                    score += nudge
                    if nudge_bits:
                        rationale = "; ".join([rationale, *nudge_bits])
                    existing = by_repo.get(full_name)
                    entry = {
                        "source_type": "git",
                        "source_url": repo_url,
                        "repo_url": repo_url,
                        "dest_name": infer_dest_name(repo_url),
                        "branch": str(item.get("default_branch", "")),
                        "depth": "1",
                        "notes": f"discovered_from={keyword}; backend={backend}; score={score}; {rationale}",
                        "full_name": full_name,
                        "description": desc,
                        "stars": stars,
                        "query": keyword,
                        "backend": backend,
                        "quality_bucket": quality_bucket(score),
                        "size_guess": size_guess,
                        "score": score,
                        "already_cloned": str((args.downloads_root / infer_dest_name(repo_url)).exists()).lower(),
                        "clone_decision": "pending_review",
                        "pushed_at": str(item.get("pushed_at", "")),
                        "repo_size_kb": item.get("size_kb", ""),
                        "license": item.get("license", ""),
                    }
                    if existing is None or entry["score"] > existing["score"]:
                        by_repo[full_name] = entry
                    by_query_count[f"{backend}:{keyword}"] += 1

    rows = sorted(by_repo.values(), key=lambda row: (-int(row["score"]), -int(row["stars"]), row["full_name"]))
    prescreen_counts: dict[str, int] = {}
    if spec.active:
        prescreen_counts = prescreen_rows(
            rows, spec, limit=args.prescreen_limit,
            cache_dir=args.tree_cache_dir or (args.out_csv.parent / ".tree_cache"))
        # Clone order: repositories that cannot satisfy the filters go last (and
        # are marked skip_filter); before them the ones whose listing was never
        # read (nothing is known, so a screened repository is the better bet);
        # among the screened ones the best-fitting come first.
        rows.sort(key=filter_order_key)
        print(f"[discover] filters: {spec.describe()}", flush=True)
        print("[discover] prescreen: " + " ".join(f"{k}={v}" for k, v in prescreen_counts.items()),
              flush=True)
    else:
        for row in rows:
            row.update({"est_rtl_loc": "", "hdl_files": "", "testbench_files": "",
                        "macro_hints": "", "prescreen": "", "prescreen_reason": "",
                        "filter_fit": ""})
    args.out_csv.parent.mkdir(parents=True, exist_ok=True)
    with args.out_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "repo_url",
                "source_type",
                "source_url",
                "dest_name",
                "branch",
                "depth",
                "notes",
                "full_name",
                "description",
                "stars",
                "query",
                "backend",
                "quality_bucket",
                "size_guess",
                "score",
                "already_cloned",
                "clone_decision",
                "pushed_at",
                "repo_size_kb",
                "license",
                "est_rtl_loc",
                "hdl_files",
                "testbench_files",
                "macro_hints",
                "prescreen",
                "prescreen_reason",
                "filter_fit",
            ],
        )
        writer.writeheader()
        writer.writerows(rows)

    counts = defaultdict(int)
    for row in rows:
        counts[row["quality_bucket"]] += 1

    args.out_md.parent.mkdir(parents=True, exist_ok=True)
    with args.out_md.open("w", encoding="utf-8") as fh:
        fh.write("# Repo Manifest Candidates\n\n")
        fh.write(f"- generated_at: {now_iso()}\n")
        fh.write(f"- keywords: {', '.join(args.keyword)}\n")
        fh.write(f"- min_stars: {args.min_stars}\n")
        fh.write(f"- language: {args.language}\n")
        fh.write(f"- backends: {', '.join(backends)}\n")
        fh.write(f"- preferred_size: {', '.join(sorted(preferred_sizes)) or 'any'}\n")
        fh.write(f"- quality_profile: {args.quality_profile}\n")
        fh.write(f"- candidate_count: {len(rows)}\n")
        fh.write(f"- filters: {spec.describe()}\n")
        if prescreen_counts:
            fh.write("- prescreen: " + ", ".join(f"{k}={v}" for k, v in prescreen_counts.items()) + "\n")
        fh.write(f"- backend_failures: {len(backend_failures)}\n")
        fh.write(f"- recommended_now: {counts['recommended_now']}\n")
        fh.write(f"- review: {counts['review']}\n")
        fh.write(f"- conditional: {counts['conditional']}\n")
        fh.write("\n## Top Candidates\n\n")
        fh.write("| repo | stars | quality | size_guess | already_cloned | why |\n")
        fh.write("|---|---:|---|---|---|---|\n")
        for row in rows[: min(len(rows), 30)]:
            fh.write(
                f"| {row['full_name']} | {row['stars']} | {row['quality_bucket']} | {row['size_guess']} | {row['already_cloned']} | {row['notes']} |\n"
            )
        if backend_failures:
            fh.write("\n## Backend Query Failures\n\n")
            fh.write("| backend | keyword | page | error_type | error |\n")
            fh.write("|---|---|---:|---|---|\n")
            for failure in backend_failures[:50]:
                err = failure["error"].replace("|", "\\|")
                fh.write(
                    f"| {failure['backend']} | {failure['keyword']} | {failure['page']} | {failure['error_type']} | {err} |\n"
                )
        fh.write("\n## Usage\n\n")
        fh.write("This file is a shortlist only. It does not clone anything by itself.\n\n")
        fh.write("After review, copy the approved rows into a final repo manifest CSV and run.\n")
        fh.write("The final manifest may mix GitHub and non-GitHub sources.\n")
        fh.write("For non-GitHub sources, set `source_type=git` with `repo_url/source_url`, or `source_type=archive` with `archive_url`.\n\n")
        fh.write("```bash\n")
        fh.write(f"{sys.executable} {_SKILL_SCRIPTS_DIR / 'run_expansion_round.py'} \\\n")
        fh.write(f"  --repo-manifest-csv {DEFAULT_OUT_CSV.parent}/<approved_repo_manifest>.csv \\\n")
        fh.write("  --clone-missing \\\n")
        fh.write("  --discover \\\n")
        fh.write("  --priorities high medium low \\\n")
        fh.write("  --run-retry\n")
        fh.write("```\n")

    print(f"wrote {args.out_csv}")
    print(f"wrote {args.out_md}")
    print(f"candidate_count {len(rows)}")


if __name__ == "__main__":
    main()
