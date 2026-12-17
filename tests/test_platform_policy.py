"""Check literal host-changing commands in maintained automation, never execute them."""
import ast
import os
from pathlib import Path
import re
import shlex
import subprocess

from _paths import REPO, run_cases


def forbidden(argv):
    while argv:
        cmd, *argv = argv
        cmd = Path(cmd).name
        if cmd in {"sudo", "exec", "command", "env"} or cmd.startswith("-") or "=" in cmd:
            continue
        if cmd in {"bash", "sh", "zsh"} and len(argv) >= 2 and argv[0] in {"-c", "-lc"}:
            return next(shell_violations(argv[1]), None)
        if cmd in {"reboot", "shutdown", "halt"}:
            return cmd
        if cmd == "xcode-select" and any(x.split("=")[0] in {"-s", "--switch", "-r", "--reset"} for x in argv):
            return cmd
        if cmd == "nvram" and any("=" in x or x.startswith(("-d", "-c", "-f")) for x in argv):
            return cmd
        if cmd == "pmset" and argv and not argv[0].startswith("-g"):
            return cmd
        break
    return None


def shell_violations(line):
    lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    segment = []
    try:
        for token in lexer:
            if token and not token.strip(";&|()"):
                if problem := forbidden(segment):
                    yield problem
                segment = []
            elif token not in {"then", "do", "if", "else", "!", "run:"}:
                segment.append(token)
    except ValueError:
        pass  # a physical line can be part of a multiline string
    if problem := forbidden(segment):
        yield problem


def violations(path, src):
    if path.suffix == ".py" or path.name == "flmh":
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            if ast.unparse(node.func) not in {"subprocess.run", "subprocess.Popen", "subprocess.call",
                                             "subprocess.check_call", "subprocess.check_output", "os.system"}:
                continue
            arg = node.args[0]
            if isinstance(arg, (ast.List, ast.Tuple)):
                words = [x.value if isinstance(x, ast.Constant) and isinstance(x.value, str) else "?"
                         for x in arg.elts]
                if problem := forbidden(words):
                    yield node.lineno, problem
            elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                for problem in shell_violations(arg.value):
                    yield node.lineno, problem
    else:
        for n, line in enumerate(src.replace("\\\n", " ").splitlines(), 1):
            if re.search(r"\b(reboot|shutdown|halt|nvram|pmset|xcode-select)\b", line):
                for problem in shell_violations(line):
                    yield n, problem


def test_automation():
    files = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.sh", "*.py", ".githooks/*",
                                     ".github/workflows/*", "flmh"], cwd=REPO)
    failures = []
    for rel in os.fsdecode(files).split("\0"):
        if not rel or rel.startswith("tests/"):
            continue
        path = REPO / rel
        if path.is_symlink() or not path.is_file():
            continue
        failures.extend((rel, n, cmd) for n, cmd in violations(path, path.read_text()))
    assert not failures, failures


def test_literals():
    for cmd in ("sudo /sbin/reboot", "true && shutdown -r now", "sudo nvram boot-args=x",
                "xcode-select --switch /other", "run: pmset -a sleep 1", "sh -c 'nvram -d foo'"):
        assert list(violations(Path("tool.sh"), cmd)), cmd
    assert list(violations(Path("tool.py"), "subprocess.run(['sudo', '/sbin/shutdown', '-r', now])"))
    for cmd in ('echo "manual reboot"', 'pmset -g batt', 'nvram boot-args', '# shutdown', 'xcode-select -p'):
        assert not list(shell_violations(cmd)), cmd


if __name__ == "__main__":
    run_cases(globals())
