"""协调者：全流程的唯一写者与调度者。

读任务规格 -> 拆子任务写上共享盘 -> 派发（工人领单）-> 收交付 ->
调确定性门禁 -> 打回（附逐条打回单，最多 max_rounds 轮）/放行 ->
分叉竞速 -> 汇总组装。每个动作落一条 events.jsonl 事件。

已通过的交付累积在盘上 lib/ 前缀下，既是后续任务的 baseline，
也是最终组装的来源。协调者不直连工人，全部经共享盘（黑板）。
"""
import json
import re
import sys

from .archil_wrap import MockSandbox, stage_tree
from .events import EventLog
from .gate import Gate
from .worker import Worker, parse_llm_files

LIB_PREFIX = "lib/"
TASKS_PREFIX = "tasks/"

_BENCH_TEMPLATE = '''
import json, statistics, sys, time
sys.path.insert(0, ".")
from minisheet.parser import parse
FORMULA = {formula!r}
SEG = "(" + FORMULA + ")"
STRESS = "+".join([SEG] * 200)
def bench(f, n):
    samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        for _ in range(n):
            parse(f)
        samples.append((time.perf_counter() - t0) / n * 1000.0)
    return statistics.median(samples)
print(json.dumps({{"median_ms": bench(FORMULA, 300),
                   "stress_median_ms": bench(STRESS, 10)}}))
'''


class Coordinator:
    def __init__(self, board, client, llm, workers=3, gate=None,
                 tests=None):
        self.board = board
        self.client = client
        self.llm = llm
        self.events = EventLog(board)
        self.gate = gate or Gate()
        self.tests = tests or {}          # {relpath: content} 全部测试
        self.workers = [Worker(board, f"worker-{i + 1}", llm)
                        for i in range(workers)]
        self._worker_idx = 0
        self.summary = {"tasks": {}, "race": None,
                        "final_gate_passed": None, "final_files": []}

    # ------------------------------------------------------------ 基础读写
    def _task_key(self, task_id):
        return f"{TASKS_PREFIX}{task_id}/task.json"

    def _write_task(self, task):
        self.board.put_text(self._task_key(task["id"]),
                            json.dumps(task, ensure_ascii=False, indent=1))

    def _read_task(self, task_id):
        raw = self.board.get_text(self._task_key(task_id))
        return json.loads(raw) if raw else None

    def _lib_files(self):
        out = {}
        for key in self.board.list_keys(LIB_PREFIX):
            out[key[len(LIB_PREFIX):]] = self.board.get_text(key)
        return out

    def _tests_for(self, task_spec):
        return {p: self.tests[p] for p in task_spec.get("tests", [])
                if p in self.tests}

    # ------------------------------------------------------------ 入口
    def setup(self, spec_md, tasks_doc):
        self.board.put_text("spec/SPEC.md", spec_md)
        self.board.put_text("spec/tasks.json",
                            json.dumps(tasks_doc, ensure_ascii=False,
                                       indent=1))
        self.tasks_doc = tasks_doc
        self.events.emit("run_started", project=tasks_doc["project"],
                         tasks=[t["id"] for t in tasks_doc["tasks"]])

    def run_all(self):
        max_rounds = self.tasks_doc.get("max_gate_rounds", 3)
        for task_spec in self.tasks_doc["tasks"]:
            if "race" in task_spec:
                ok = self.run_race(task_spec)
            else:
                ok = self.run_task(task_spec, max_rounds)
            if not ok:
                self.events.emit("run_aborted",
                                 reason=f"{task_spec['id']} failed")
                return self.summary
        self.assemble_final()
        self.events.emit("run_finished",
                         final_gate_passed=self.summary["final_gate_passed"])
        return self.summary

    # ------------------------------------------------------------ 普通任务
    def run_task(self, task_spec, max_rounds):
        tid = task_spec["id"]
        task = {"id": tid, "title": task_spec["title"],
                "deliver": task_spec["deliver"], "status": "pending",
                "round": 1, "gate_slip": None}
        self._write_task(task)
        self.events.emit("task_dispatched", task=tid,
                         title=task_spec["title"],
                         files=task_spec["deliver"])

        for round_no in range(1, max_rounds + 1):
            worker = self.workers[self._worker_idx % len(self.workers)]
            self._worker_idx += 1
            done = worker.run_once()
            if done != tid:
                raise RuntimeError(f"worker claimed {done!r}, expected {tid!r}")
            self.events.emit("task_delivered", task=tid,
                             worker=worker.worker_id, round=round_no)

            deliverables = {}
            for path in task_spec["deliver"]:
                content = self.board.get_text(
                    f"{TASKS_PREFIX}{tid}/deliverable/{path}")
                if content is not None:
                    deliverables[path] = content
            result = self.gate.check(
                deliverables=deliverables, baseline=self._lib_files(),
                tests=self._tests_for(task_spec),
                required=task_spec["deliver"], round_no=round_no)
            self.board.put_text(
                f"{TASKS_PREFIX}{tid}/gate_round{round_no}.json",
                json.dumps({"passed": result.passed,
                            "failures": result.failures,
                            "pytest_summary": result.pytest_summary},
                           ensure_ascii=False, indent=1))

            task = self._read_task(tid)
            if result.passed:
                for path, content in deliverables.items():
                    self.board.put_text(LIB_PREFIX + path, content)
                task["status"] = "passed"
                self._write_task(task)
                self.events.emit("gate_passed", task=tid, round=round_no,
                                 pytest=result.pytest_summary)
                self.events.emit("task_passed", task=tid, round=round_no)
                self.summary["tasks"][tid] = {"status": "passed",
                                              "rounds": round_no}
                return True

            self.events.emit("gate_rejected", task=tid, round=round_no,
                             failures=result.failures,
                             pytest=result.pytest_summary)
            if round_no == max_rounds:
                task["status"] = "failed"
                self._write_task(task)
                self.summary["tasks"][tid] = {"status": "failed",
                                              "rounds": round_no}
                return False
            task["status"] = "rework"
            task["round"] = round_no + 1
            task["gate_slip"] = "\n".join(result.failures)
            self._write_task(task)
        return False

    # ------------------------------------------------------------ 分叉竞速
    def run_race(self, task_spec):
        tid = task_spec["id"]
        race = task_spec["race"]
        module = race["module"]
        task = {"id": tid, "title": task_spec.get("title", "fork race"),
                "deliver": [module], "status": "racing", "round": 1,
                "gate_slip": None}
        self._write_task(task)
        self.events.emit("race_started", task=tid, module=module,
                         strategies=race["strategies"])

        baseline = self._lib_files()
        tests = {p: self.tests[p] for p in race.get("tests", [])
                 if p in self.tests}
        results = {}
        contents = {}
        for strategy in race["strategies"]:
            prompt = "\n".join([
                f"TASK: {tid}", "ROUND: 1", f"FILES: {module}",
                f"STRATEGY: {strategy}",
                f"TITLE: implement {module} with the {strategy} strategy",
                "SPEC:", self.board.get_text("spec/SPEC.md") or "",
            ])
            files = parse_llm_files(self.llm.complete(prompt), [module])
            contents[strategy] = files[module]

            sandbox = self.client.create_sandbox(f"race-{tid}-{strategy}")
            tree = dict(baseline)
            tree[module] = files[module]
            tree.update(tests)
            tree["bench.py"] = _BENCH_TEMPLATE.format(
                formula=race["bench_formula"])
            stage_tree(sandbox, tree)
            py = sys.executable if isinstance(sandbox, MockSandbox) \
                else "python3"
            _, out = sandbox.exec(
                f"{py} -m pytest -q --no-header -p no:cacheprovider "
                + " ".join(sorted(tests.keys())))
            n_pass = _count(out, "passed")
            n_fail = _count(out, "failed") + _count(out, "error")
            _, bench_out = sandbox.exec(f"{py} bench.py")
            bench = _last_json(bench_out)
            results[strategy] = {
                "tests_passed": n_pass, "tests_failed": n_fail,
                "median_ms": bench.get("median_ms"),
                "stress_median_ms": bench.get("stress_median_ms"),
            }
            self.events.emit("race_candidate", task=tid, strategy=strategy,
                             **results[strategy])

        def score(item):
            r = item[1]
            bench_ms = r["stress_median_ms"]
            if bench_ms is None:
                bench_ms = r["median_ms"] or float("inf")
            return (r["tests_passed"], -bench_ms)

        winner = max(results.items(), key=score)[0]
        self.board.put_text(LIB_PREFIX + module, contents[winner])
        self.board.put_text(f"{TASKS_PREFIX}{tid}/race_result.json",
                            json.dumps({"winner": winner,
                                        "results": results},
                                       ensure_ascii=False, indent=1))
        task["status"] = "passed"
        self._write_task(task)
        self.events.emit("race_decided", task=tid, winner=winner,
                         results=results)
        self.summary["race"] = {"task": tid, "winner": winner,
                                "results": results}
        self.summary["tasks"][tid] = {"status": "passed", "rounds": 1}
        return True

    # ------------------------------------------------------------ 汇总组装
    def assemble_final(self):
        lib = self._lib_files()
        result = self.gate.check(deliverables=lib, baseline={},
                                 tests=self.tests,
                                 required=sorted(lib.keys()), round_no=1)
        for path, content in lib.items():
            self.board.put_text(f"final/{path}", content)
        self.summary["final_gate_passed"] = result.passed
        self.summary["final_files"] = sorted(lib.keys())
        self.events.emit("final_gate", passed=result.passed,
                         pytest=result.pytest_summary,
                         failures=result.failures)
        self.events.emit("assembled", files=sorted(lib.keys()))
        return result.passed


def _count(text, word):
    m = re.search(rf"(\d+) {word}", text)
    return int(m.group(1)) if m else 0


def _last_json(text):
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {}
