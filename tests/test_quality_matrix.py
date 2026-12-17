"""Check evidence/state pairs in the public scenario matrix."""
from enum import Enum
import re
from _paths import REPO, run_cases


class State(Enum):
    PASS = "已验证通过"
    HISTORICAL = "历史通过待复测"
    PENDING = "待验证"
    FAILED = "已知失败"
    UNSUPPORTED = "未支持"
    NA = "不适用"


def validate(levels: str, states: str, evidence: str):
    grades = levels.split("<br>")
    labels = states.split("<br>")
    if len(grades) != len(labels):
        raise ValueError("each scenario variant needs a grade and a state")
    for grade, label in zip(grades, labels):
        state = State(re.sub(r"（[^（）]+）$", "", label.strip()))
        grade = grade.strip().strip("`")
        if state == State.NA:
            if grade != "—":
                raise ValueError("inapplicable hardware cannot be graded")
        elif not re.fullmatch("M[0-7]", grade):
            raise ValueError("invalid maturity")
        elif state in (State.PASS, State.HISTORICAL):
            if int(grade[1]) < 4 or evidence.strip() in ("", "—", "无"):
                raise ValueError("passing scenarios require functional evidence")


def test_matrix():
    text = (REPO / "docs/quality.md").read_text()
    rows = text.split("## 独立场景验证矩阵", 1)[1].splitlines()
    seen = set()
    for row in rows:
        if not row.startswith("|") or row.startswith(("| 场景 |", "| ---")):
            continue
        name, grades, states, evidence, _ = (s.strip() for s in row.strip("|").split("|"))
        assert name and name not in seen, name
        seen.add(name)
        try:
            validate(grades, states, evidence)
        except ValueError as exc:
            raise AssertionError(f"{name}: {exc}") from exc
    assert seen


def test_bad_pairs():
    for fields in [("M3", "已验证通过", "load"), ("M4", "已验证通过", ""),
                   ("M8", "待验证", ""), ("M0", "不适用", ""),
                   ("M6<br>M3", "已验证通过", "mixed"), ("M4", "OK", "x")]:
        try:
            validate(*fields)
        except ValueError:
            continue
        raise AssertionError(fields)


if __name__ == "__main__":
    run_cases(globals())
