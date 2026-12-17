#!/usr/bin/env python3
"""upstream_watch: how far every pinned upstream in platform/manifest.json (plus a few watch-only projects) has moved.

Prints a Markdown report; with --issue it creates or updates one GitHub issue (label `upstream-watch`) with it, which is
what .github/workflows/upstream-watch.yml does every week.  Needs `gh` (authenticated, or GH_TOKEN in Actions) for
GitHub repos and `git` for the others.  Read-only towards upstreams; it never changes the manifest.

  python3 platform/tools/upstream_watch.py            # report to stdout
  python3 platform/tools/upstream_watch.py --issue    # create/update the tracking issue in this repo
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ISSUE_TITLE = "[bot] 上游更新巡检（upstream watch）"
ISSUE_LABEL = "upstream-watch"

# Projects this repo follows but does not pin (yet): (repo, ref we are on, why it matters).
WATCH_ONLY = [
    # Wi-Fi / 蓝牙 / Continuity（#28）；retropineaple/ForbiddenItlwm 已锁定在 manifest.json (upstreams.btleadvfixup)
    ("Ersiter/Eric-AirportItlwm", None, "BE200/BE201 MLD+AWDL+llw0 路径参考；评估迁移到 AX201 8086:7E40（#28）"),
    ("Ersiter/Eric-BlueToolFixup", None, "Intel 蓝牙与 Continuity 配套修复；评估对 AX201 蓝牙链路的适配面（#28）"),
    ("kevineduardo/ax210-airdrop-awdl-hackintosh", None, "AX210 AirDrop/AWDL 实机路径参考；对照本机 AX201 7E40 缺口（#28）"),
    ("DexterSLamb/itlwm", None, "itlwm 下游变体；对照 OpenIntelWireless 上游与本机 AX201 7E40 支持（#28）"),
    # 图形栈 / 显示 / Sidecar（#29、#38）
    ("longurara/ArcMTL", None, "Display IP v14/Arc Metal 驱动路径参考；用于 USB-C DP 第一断点定位（#29）"),
    ("KSLengYu/SidecarFix-Xe", None, "有线 Sidecar 60 fps 编码链路与签名/沙盒处理参考（#29）"),
    ("KSLengYu/WTLIntelGfx", None, "WTLIntelGfx 下游变体；对照图形栈修复与补丁漂移（#29/#38）"),
    ("lems-hardware/lhl-srcu-patch", None, "SRCU/低层同步补丁参考；排查合成卡顿或卡顿根因（#38）"),
    ("nullmoth/1401", None, "Xe/MTL 图形实验参考；对照自采样快照合成减速根因（#38）"),
    # 华为同系 S0ix / 唤醒 / 指纹（#27）
    ("guojunwh/Huawei-MateBook-16s-2023-Hackintosh", None, "华为同系 S0ix/唤醒经验；评估 DeepIdleInputWake 与 EC wake 借鉴面（#27）"),
    ("labrouss/RidgeKey", None, "指纹驱动参考；先核对本机指纹模组 VID:PID 再评估适配（#27）"),
    # SOF DMIC 内置麦（#30）
    ("labrouss/TGLDmic", None, "TGL DMIC 伴生 kext + CoreAudio HAL 参考；评估按需上电路径（#30）"),
    ("xiananliu/TGLDmic-HAL-Fix", None, "TGLDmic HAL 修复变体；对照 CoreAudio 插件稳定性（#30）"),
    ("pokipoi/LatSOF-Audio", None, "SOF 音频变体；参考 hdaInit=0 与 64-bit BDL，避免影响 SimpleHDA（#30）"),
    ("adjirade/IntelSST-DMIC", None, "Intel SST DMIC 路径参考；对照 MTL sof-mtl IPC4 原型（#30）"),
    ("Jeffrey-tech14/TGLDmicJK", None, "TGL DMIC 另一变体；补充对比实现差异（#30）"),
    # L1 安全与签名机制参考
    ("b00t0x/WhateverXe-Graphics", None, "L1 安全/签名机制参考；对照 Xe 图形栈签名与信任链处理"),
    ("chris1111/HDAUniversal-Bootloader-Injector", None, "注入/签名机制参考；评估引导链与驱动加载信任边界"),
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
    out = ["本表由 `platform/tools/upstream_watch.py` 自动生成（每周一次）。“落后”只是提示，升级风险与回退见 docs/runbooks/recovery.md。", "",
           "## 已锁定（platform/manifest.json）", "",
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
    pages = json.loads(run(["gh", "api", "--paginate", "--slurp",
                            f"repos/{repo}/issues?state=open&labels={ISSUE_LABEL}&per_page=100"]))
    issues = [item for page in pages for item in page if "pull_request" not in item]
    target = next((i for i in issues if i["title"] == ISSUE_TITLE), None)
    if target:
        number = str(target["number"])
        if (target["body"] or "").strip() == body.strip():
            print(f"unchanged issue #{number}")
            return
        run(["gh", "issue", "edit", number, "-R", repo, "--body", body])
        print(f"updated issue #{number}")
        return
    if issues:
        raise RuntimeError("Tracking label in use but title changed. Check the existing issue before creating another.")
    run(["gh", "label", "create", ISSUE_LABEL, "-R", repo, "--color", "0E8A16", "--force",
         "--description", "每周上游更新巡检（自动）"])
    print(run(["gh", "issue", "create", "-R", repo, "--title", ISSUE_TITLE, "--label", ISSUE_LABEL, "--body", body]).strip())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--issue", action="store_true", help="create or update the tracking issue")
    a = ap.parse_args()
    manifest = json.loads((REPO_ROOT / "platform/manifest.json").read_text())
    body = render(collect(manifest))
    if a.issue:
        upsert_issue(body)
    else:
        sys.stdout.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
