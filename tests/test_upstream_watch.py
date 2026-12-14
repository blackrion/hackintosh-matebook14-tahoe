#!/usr/bin/env python3
"""Offline tests for platform/tools/upstream_watch.py rendering (no network)."""
import importlib.util, json, pathlib, sys
from unittest.mock import patch
spec = importlib.util.spec_from_file_location("uw", pathlib.Path(__file__).resolve().parents[1] / "platform/tools/upstream_watch.py")
uw = importlib.util.module_from_spec(spec); spec.loader.exec_module(uw)


def main() -> int:
    rows = [
        {"name": "a", "repo": "o/a", "rev": "1111111111111", "head": "1111111111111", "head_date": "2026-12-01", "ahead": 0, "pinned": True},
        {"name": "b", "repo": "o/b", "rev": "2222222222222", "head": "3333333333333", "head_date": "2026-12-02", "ahead": 5, "pinned": True, "latest_release": "v1"},
        {"name": "c", "repo": "https://gitlab.example/c.git", "rev": "4444444", "head": "5555555", "head_date": None, "ahead": None, "pinned": True},
        {"name": "d", "repo": "o/d", "rev": "x", "error": "boom", "pinned": True},
        {"name": "e", "repo": "o/e", "rev": None, "head": "6666666", "head_date": "2026-12-03", "ahead": None, "pinned": False, "why": "w"},
    ]
    md = uw.render(rows)
    checks = {
        "up to date": "| a | o/a | `111111111111` | ✅ 最新 |" in md,
        "behind count": "🔶 落后 5 个提交" in md and "| v1 |" in md,
        "non-github update": "🔶 有更新（提交数未知）" in md,
        "error row + details": "⚠️ 查询失败" in md and "- o/d: boom" in md,
        "watch-only section": "| o/e | — | —（未锁定） |" in md and "| w |" in md,
        "on_github routing": "on_github" in pathlib.Path(uw.__file__).read_text(),
    }
    bad = [k for k, ok in checks.items() if not ok]
    if bad:
        print("FAIL:", bad); print(md); return 1
    # Sharing a label must never give the bot permission to overwrite another issue.
    issues = [{"number": 99, "title": "manual", "body": "preserve"},
              {"number": 36, "title": uw.ISSUE_TITLE, "body": md}]
    with patch.object(uw, "run", side_effect=["owner/repo", json.dumps([issues[:1], issues[1:]])]) as invoke:
        uw.upsert_issue(md)
        assert invoke.call_count == 2
        assert "--paginate" in invoke.call_args.args[0]
    with patch.object(uw, "run", side_effect=["owner/repo", json.dumps([issues[:1], issues[1:]]), ""]) as invoke:
        uw.upsert_issue("updated")
        assert invoke.call_args.args[0][:4] == ["gh", "issue", "edit", "36"]
    with patch.object(uw, "run", side_effect=["owner/repo", json.dumps([issues[:1]])]):
        try:
            uw.upsert_issue(md)
        except RuntimeError:
            pass
        else:
            raise AssertionError("must not overwrite a manually labelled issue")
    print(f"PASS: upstream_watch render ({len(checks)} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
