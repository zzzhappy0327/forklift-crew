"""确定性门禁：文件完整性 + pytest，全是机器判定，没有主观分。

check() 在临时目录里把 baseline（已通过的历史交付）+ 本次交付 +
门禁测试组装成完整源码树，跑 pytest。返回 GateResult：
passed、逐条 failures（打回单的内容）、pytest 摘要行。
同一交付最多过 max_rounds 轮门禁（轮次由协调者管，gate 只判定）。
"""
import py_compile
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field


@dataclass
class GateResult:
    passed: bool
    round: int
    failures: list = field(default_factory=list)   # 逐条打回原因
    pytest_summary: str = ""
    tests_passed: int = 0
    tests_failed: int = 0


class Gate:
    def __init__(self, python=None, timeout=180):
        self.python = python or sys.executable
        self.timeout = timeout

    def check(self, *, deliverables: dict, baseline: dict, tests: dict,
              required: list, round_no: int) -> GateResult:
        failures = []

        # 1) 文件完整性：必交文件齐全、非空、可编译
        for path in required:
            content = deliverables.get(path)
            if content is None:
                failures.append(f"MISSING: {path} 未交付")
            elif not content.strip():
                failures.append(f"EMPTY: {path} 是空文件")

        with tempfile.TemporaryDirectory(prefix="forklift-gate-") as tmp:
            tree = dict(baseline)
            tree.update(deliverables)
            tree.update(tests)
            for rel, text in tree.items():
                dest = _join(tmp, rel)
                _write(dest, text)

            for path in required:
                if deliverables.get(path):
                    try:
                        py_compile.compile(_join(tmp, path), doraise=True)
                    except py_compile.PyCompileError as e:
                        failures.append(f"SYNTAX: {path}: {e.msg.strip()}")

            # 2) pytest
            test_targets = sorted(tests.keys())
            proc = subprocess.run(
                [self.python, "-m", "pytest", "-q", "--no-header",
                 "-p", "no:cacheprovider", *test_targets],
                cwd=tmp, capture_output=True, text=True,
                timeout=self.timeout)
            out = proc.stdout + proc.stderr
            summary = _last_summary_line(out)
            n_pass, n_fail = _parse_counts(summary)
            for line in out.splitlines():
                if line.startswith("FAILED "):
                    failures.append("TEST: " + line[len("FAILED "):].strip())
            if proc.returncode != 0 and not any(
                    f.startswith("TEST:") for f in failures):
                tail = "\n".join(out.splitlines()[-5:])
                failures.append(f"PYTEST: exit {proc.returncode}\n{tail}")

        return GateResult(
            passed=not failures,
            round=round_no,
            failures=failures,
            pytest_summary=summary,
            tests_passed=n_pass,
            tests_failed=n_fail,
        )


def _join(root, rel):
    import os
    return os.path.join(root, *rel.split("/"))


def _write(path, text):
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _last_summary_line(out):
    for line in reversed(out.splitlines()):
        if "passed" in line or "failed" in line or "error" in line:
            return line.strip()
    return ""


def _parse_counts(summary):
    p = re.search(r"(\d+) passed", summary)
    f = re.search(r"(\d+) failed", summary)
    return (int(p.group(1)) if p else 0, int(f.group(1)) if f else 0)
