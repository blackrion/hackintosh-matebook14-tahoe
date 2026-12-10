#!/usr/bin/env python3
"""upstream_watch: how far every pinned upstream in docs/manifest.json (plus a few watch-only projects) has moved.

Prints a Markdown report; with --issue it creates or updates one GitHub issue (label `upstream-watch`) with it, which is
what .github/workflows/upstream-watch.yml does every week.  Needs `gh` (authenticated, or GH_TOKEN in Actions) for
GitHub repos and `git` for the others.  Read-only towards upstreams; it never changes the manifest.

  python3 tools/upstream_watch.py            # report to stdout
  python3 tools/upstream_watch.py --issue    # create/update the tracking issue in this repo
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ISSUE_TITLE = "[bot] 上游更新巡检（upstream watch）"
ISSUE_LABEL = "upstream-watch"

# Projects this repo follows but does not pin (yet): (repo, ref we are on, why it matters).
WATCH_ONLY = [
    ("labrouss/S0ixStandby", "v0.8.2", "S0ix 待机 kext；已进正式 EFI 但 manifest 尚未锁 SHA"),
    ("retropineaple/ForbiddenItlwm", None, "AirDrop/接力（AWDL）上游；本机 AX201 7E40 需移植 MA-B0 适配"),
]


def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def gh_json(path: str):
    return json.loads(run(["gh", "api", "-H", "Accept: application/vnd.github+json", path]))


def github_status(repo: str, rev: str | None) -> dict:
    meta = gh_json(f"repos/{repo}")
    branch = meta["default_branch"]
    head = gh_json(f"repos/{repo}/commits/{branch}")
    out = {"repo": repo, "rev": rev, "branch": branch, "head": head["sha"],
           "head_date": head["commit"]["committer"]["date"][:10], "ahead": None, "latest_release": None}
    try:
        out["latest_release"] = gh_json(f"repos/{repo}/releases/latest")["tag_name"]
    except subprocess.CalledProcessError:
        pass
    if rev:
        try:
            cmp_ = gh_json(f"repos/{repo}/compare/{rev}...{branch}")
            out["ahead"] = int(cmp_["ahead_by"])
        except subprocess.CalledProcessError:
            out["ahead"] = None   # rev not on the default branch's history (another branch or a fork commit)
    return out


def git_status(url: str, rev: str | None) -> dict:
    line = run(["git", "ls-remote", url, "HEAD"]).split()
    head = line[0] if line else ""
    return {"repo": url, "rev": rev, "branch": "HEAD", "head": head, "head_date": None,
            "ahead": 0 if rev and head.startswith(rev) else None, "latest_release": None}


def collect(manifest: dict) -> list[dict]:
    seen, rows = set(), []
    for name, up in manifest.get("upstreams", {}).items():
        key = (up.get("repo") or up.get("url"), up.get("rev"))
        if key in seen:
            continue
        seen.add(key)
        try:
            # the GitHub API only for repos that live on GitHub: "mesa/mesa" also names an unrelated GitHub project
            on_github = str(up.get("url", "")).startswith("https://github.com/") and up.get("repo")
            st = github_status(up["repo"], up.get("rev")) if on_github else git_status(up["url"], up.get("rev"))
        except (subprocess.CalledProcessError, KeyError, ValueError) as exc:
            st = {"repo": up.get("repo") or up.get("url"), "rev": up.get("rev"), "error": str(exc).strip()[:160]}
        st["name"] = name
        st["pinned"] = True
        rows.append(st)
    for repo, rev, why in WATCH_ONLY:
        try:
            st = github_status(repo, rev)
        except subprocess.CalledProcessError as exc:
            st = {"repo": repo, "rev": rev, "error": str(exc).strip()[:160]}
        st["name"] = repo.split("/")[1]
        st["pinned"] = False
        st["why"] = why
        rows.append(st)
    return rows


def state(row: dict) -> str:
    if row.get("error"):
        return "⚠️ 查询失败"
    if row.get("rev") is None:
        return "—（未锁定）"
    if row.get("ahead") == 0:
        return "✅ 最新"
    if row.get("ahead") is None:
        return "🔶 有更新（提交数未知）" if row.get("head") and not str(row["head"]).startswith(str(row["rev"])) else "❔ 未知"
    return f"🔶 落后 {row['ahead']} 个提交"


def render(rows: list[dict]) -> str:
    out = ["本表由 `tools/upstream_watch.py` 自动生成（每周一次）。“落后”只是提示，升级仍按 AGENTS.md 单变量、可回滚的方式评估。", "",
           "## 已锁定（docs/manifest.json）", "",
           "| 名称 | 上游 | 锁定版本 | 状态 | 上游最新 | 最新 Release |", "| --- | --- | --- | --- | --- | --- |"]
    for r in (r for r in rows if r.get("pinned")):
        head = f"`{str(r.get('head', ''))[:9]}` {r.get('head_date') or ''}".strip() if r.get("head") else "?"
        out.append(f"| {r['name']} | {r['repo']} | `{str(r.get('rev'))[:12]}` | {state(r)} | {head} | {r.get('latest_release') or '—'} |")
    out += ["", "## 仅关注（未锁定）", "", "| 上游 | 我们在用 | 状态 | 上游最新 | 最新 Release | 为什么关注 |",
            "| --- | --- | --- | --- | --- | --- |"]
    for r in (r for r in rows if not r.get("pinned")):
        head = f"`{str(r.get('head', ''))[:9]}` {r.get('head_date') or ''}".strip() if r.get("head") else "?"
        out.append(f"| {r['repo']} | {r.get('rev') or '—'} | {state(r)} | {head} | {r.get('latest_release') or '—'} | {r.get('why', '')} |")
    errs = [r for r in rows if r.get("error")]
    if errs:
        out += ["", "<details><summary>查询失败</summary>", ""] + [f"- {r['repo']}: {r['error']}" for r in errs] + ["", "</details>"]
    return "\n".join(out) + "\n"


def upsert_issue(body: str) -> None:
    repo = run(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"]).strip()
    run(["gh", "label", "create", ISSUE_LABEL, "-R", repo, "--color", "0E8A16", "--force",
         "--description", "每周上游更新巡检（自动）"])
    found = json.loads(run(["gh", "issue", "list", "-R", repo, "--label", ISSUE_LABEL, "--state", "open",
                            "--json", "number", "--limit", "1"]))
    if found:
        run(["gh", "issue", "edit", str(found[0]["number"]), "-R", repo, "--body", body])
        print(f"updated issue #{found[0]['number']}")
    else:
        print(run(["gh", "issue", "create", "-R", repo, "--title", ISSUE_TITLE, "--label", ISSUE_LABEL, "--body", body]).strip())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--issue", action="store_true", help="create or update the tracking issue")
    a = ap.parse_args()
    manifest = json.loads((REPO_ROOT / "docs/manifest.json").read_text())
    body = render(collect(manifest))
    if a.issue:
        upsert_issue(body)
    else:
        sys.stdout.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
