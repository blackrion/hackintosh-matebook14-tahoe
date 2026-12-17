"""Exercise the actual repository gates against Git and exported trees."""
import subprocess
import tempfile
from pathlib import Path

from _paths import REPO, run_cases
from check_docs import check_docs, markdown


def test_rule_discovery():
    with tempfile.TemporaryDirectory() as tmp:
        root = (Path(tmp) / "repo").resolve()
        rules = [".cursor/rules/a/b.mdc", ".cursor/rules/top.mdc",
                 ".agents/skills/tool/SKILL.md", ".claude/skills/tool/SKILL.md"]
        for name in rules + ["docs/unrelated.mdc", "platform/reports/old.md"]:
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("~~~\n[skip](missing)\n~~~\n[bad](missing)\n")
        for checkout in (False, True):
            if checkout:
                subprocess.run(["git", "init", "-q", root], check=True)
                assert (root / ".git").is_dir()
            errors, summary = check_docs(root)
            assert summary == "4 markdown files", summary
            assert sorted(e.split(":4:")[0] for e in errors) == sorted(rules), errors
        (root / ".gitignore").write_text(".cursor/\n.agents/\n.claude/\n")
        assert check_docs(root) == ([], "0 markdown files")
        subprocess.run(["git", "add", "-f", rules[0]], cwd=root, check=True)
        assert list(markdown(root)) == [root / rules[0]]


def test_export_containment():
    with tempfile.TemporaryDirectory() as tmp:
        root = (Path(tmp) / "repo").resolve()
        root.mkdir()
        (root.parent / "skills").mkdir()
        outside = root.parent / "skills/SKILL.md"
        outside.write_text("x")
        (root / ".agents").symlink_to(root.parent)
        (root / "link.md").symlink_to(outside)
        (root / "README.md").write_text("[a](target#L1)\n[b](target#L2)\n")
        (root / "target").write_text("one\n")
        errors, summary = check_docs(root)
        assert summary == "2 markdown files"
        assert sorted(e.split(": ")[0] for e in errors) == ["README.md:2", "link.md:1"], errors


def test_pre_push_protects_remote_main():
    record = "refs/heads/topic " + "a" * 40 + " refs/heads/{} " + "b" * 40 + "\n"
    r = subprocess.run(["bash", ".githooks/pre-push"], cwd=REPO, text=True,
                       input=record.format("feature") + record.format("main"), capture_output=True)
    assert r.returncode == 1 and "pull request" in r.stderr, r


if __name__ == "__main__":
    run_cases(globals())
