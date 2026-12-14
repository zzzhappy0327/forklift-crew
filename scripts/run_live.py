#!/usr/bin/env python3
"""Forklift Crew 真实全流程：REST 直连 Archil + Jarvis 工人。

建共享盘 -> 装 pytest 到盘上 .pylibs -> 协调者拆分派发（T1-T4）->
工人经 Jarvis 写代码、文件经 exec 落盘 -> 门禁 pytest 在 Archil
exec 内跑（打回/返工由门禁结果自然决定）-> T4 竞速用磁盘分支
（checkpoint -> 两分支各跑候选+测试+基准，同 mock 规则定胜者）->
final gate -> 沙箱生命周期秀（可选，失败不影响主流程）->
经 exec 读回校验最终包 -> 产物落 out_live/ -> 清理多余盘。

用法：
  .venv/bin/python scripts/run_live.py
产物：~/workspace/archil-hackathon/out_live/{events.jsonl,
summary.json, replay.html, final/}。最终板盘保留（diskId 打印
在 summary 与 stdout），其余本次新建的盘删掉。
"""
import json
import os
import py_compile
import re
import shutil
import sys
import tempfile
import time
import urllib.request

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")

from dynamic_credentials import add_surrogate_to_request      # noqa: E402
from forklift.archil_wrap import make_client                  # noqa: E402
from forklift.coordinator import (                            # noqa: E402
    Coordinator, _BENCH_TEMPLATE, _count, _last_json)
from forklift.dashboard import generate                       # noqa: E402
from forklift.gate import GateResult, _last_summary_line      # noqa: E402
from forklift.worker import Worker, parse_llm_files           # noqa: E402

PYLIBS = "/mnt/archil/.pylibs"
JARVIS_BASE = "https://jarvisai.to/v1"
JARVIS_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
             "AppleWebKit/537.36 (KHTML, like Gecko) "
             "Chrome/131.0.0.0 Safari/537.36")
WORKER_SYSTEM = ("You are a coding worker. Reply with a single JSON "
                 "object mapping file paths to full file contents. "
                 "No prose outside the JSON.")


# ------------------------------------------------------------------ LLM

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


class JarvisLLM:
    """工人脑：贾维斯站 Responses API（必须 stream），代理值鉴权。

    每次调用记录 usage；complete() 返回回复文本，并尽量把被
    散文包裹的 JSON 对象提取出来（parse_llm_files 再做正式解析）。
    """

    def __init__(self, model="gpt-6.3-astra"):
        self.model = model
        self.calls = []

    def complete(self, prompt: str) -> str:
        last_exc = None
        for attempt in range(3):
            try:
                text, usage = self._call_once(prompt)
                self.calls.append({"model": self.model, "usage": usage})
                if text.strip():
                    return _extract_json(text)
                last_exc = RuntimeError("empty reply")
            except Exception as e:  # noqa: BLE001 - 记录后重试
                last_exc = e
            time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"JarvisLLM failed after 3 attempts: {last_exc}")

    def _call_once(self, prompt):
        body = {"model": self.model,
                "input": WORKER_SYSTEM + "\n\n" + prompt,
                "stream": True}
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            JARVIS_BASE + "/responses", data=data, method="POST",
            headers={"User-Agent": JARVIS_UA,
                     "Content-Type": "application/json"})
        add_surrogate_to_request(req, "custom.jarvisai",
                                 allowed_hosts=["jarvisai.to"])
        text, usage = "", None
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(req, timeout=600) as resp:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    event = json.loads(payload)
                except ValueError:
                    continue
                if event.get("type") == "response.output_text.delta":
                    text += event.get("delta", "")
                elif event.get("type") == "response.completed":
                    usage = event.get("response", {}).get("usage")
        return text, usage

    def totals(self):
        inp = sum((c["usage"] or {}).get("input_tokens", 0)
                  for c in self.calls)
        out = sum((c["usage"] or {}).get("output_tokens", 0)
                  for c in self.calls)
        return {"calls": len(self.calls), "input_tokens": inp,
                "output_tokens": out,
                "est_cost_usd": round(out * 40 / 1_000_000, 4)}


def _extract_json(text):
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-z]*\n|```$", "", t, flags=re.MULTILINE)
    try:
        if isinstance(json.loads(t), dict):
            return t
    except ValueError:
        pass
    start, end = t.find("{"), t.rfind("}")
    if 0 <= start < end:
        candidate = t[start:end + 1]
        try:
            if isinstance(json.loads(candidate), dict):
                return candidate
        except ValueError:
            pass
    return text


# ------------------------------------------------------------------ 门禁

class RemoteGate:
    """确定性门禁（远程版）：完整性与语法检查在本地对内容字符串
    做（与 forklift.gate.Gate 同规则同文案），pytest 把源码树
    stage 到共享盘 work/gate-NN/ 后在 Archil exec 内跑。"""

    def __init__(self, board):
        self.board = board
        self._n = 0

    def check(self, *, deliverables, baseline, tests, required, round_no):
        failures = []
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
                dest = os.path.join(tmp, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8") as f:
                    f.write(text)
            for path in required:
                if deliverables.get(path):
                    try:
                        py_compile.compile(
                            os.path.join(tmp, *path.split("/")),
                            doraise=True)
                    except py_compile.PyCompileError as e:
                        failures.append(
                            f"SYNTAX: {path}: {e.msg.strip()}")

        self._n += 1
        scratch = f"work/gate-{self._n:02d}"
        for rel, text in tree.items():
            self.board.put_text(f"{scratch}/{rel}", text)
        targets = " ".join(sorted(tests.keys()))
        code, out, err = self.board.exec_raw(
            f"cd /mnt/archil/{scratch} && "
            f"PYTHONPATH={PYLIBS} python3 -m pytest -v --no-header "
            f"--tb=short -p no:cacheprovider {targets}")
        combined = out + err
        summary = _last_summary_line(combined)
        n_pass = _count(combined, "passed")
        n_fail = _count(combined, "failed") + _count(combined, "error")
        for line in combined.splitlines():
            if line.startswith("FAILED "):
                failures.append("TEST: " + line[len("FAILED "):].strip())
        # --tb=short 的 E 行含完整断言细节（如 "At index 3 diff:
        # 'OP' != 'COLON'"）；--tb=line 会把长 repr 截断成 "..."，
        # 关键差异恰好被截掉（第二轮实测教训），故改收 E 行入单。
        details = []
        for line in combined.splitlines():
            stripped = line.strip()
            if stripped.startswith("E ") or stripped.startswith("E\t"):
                entry = "DETAIL: " + stripped[1:].strip()
                if entry not in details:
                    details.append(entry)
        failures.extend(details[:12])
        # 回溯帧位置：错误可能出在已通过的 baseline 文件里（如 T2 的
        # 测试失败实为 T1 parser 对裸区间抛 #NAME?），帧行指明责任
        # 文件，供协调者算 implicated 并让工人连带修复。
        frames = []
        for line in combined.splitlines():
            m = re.search(r"(minisheet/[\w.]+\.py):(\d+):", line)
            if m:
                entry = f"TRACE: {m.group(1)}:{m.group(2)}"
                if entry not in frames:
                    frames.append(entry)
        failures.extend(frames[:8])
        if code != 0 and not any(f.startswith("TEST:") for f in failures):
            tail = "\n".join(combined.splitlines()[-5:])
            failures.append(f"PYTEST: exit {code}\n{tail}")
        return GateResult(passed=not failures, round=round_no,
                          failures=failures, pytest_summary=summary,
                          tests_passed=n_pass, tests_failed=n_fail)


# ------------------------------------------------------------------ 工人

class LiveWorker(Worker):
    """返工轮把上一轮交付原文带进 prompt：真实 LLM 没有跨轮记忆，
    只给打回单会让它整文件重写、把已修好的部分又改坏（第三轮实测：
    第 2 轮只剩 1 个失败，第 3 轮重写后退回 3 个）。带上旧交付后
    返工变成按单定点修复。"""

    def _build_prompt(self, task):
        prompt = super()._build_prompt(task)
        prev = {}
        for path in task["deliver"]:
            content = self.board.get_text(
                f"tasks/{task['id']}/deliverable/{path}")
            if content is not None:
                prev[path] = content
        if prev:
            blob = "\n\n".join(f"--- {p} ---\n{c}"
                               for p, c in sorted(prev.items()))
            prompt += ("\nYOUR PREVIOUS ROUND DELIVERY (keep what "
                       "works; fix only what the gate slip lists):\n"
                       + blob)
        if task.get("also_fix"):
            prompt += ("\nNOTE ON BASELINE FILES: the ALREADY-PASSED "
                       "FILES above are the current baseline. If the "
                       "gate failure originates in one of them rather "
                       "than in your FILES, you may include a corrected "
                       "version of that baseline file in your JSON "
                       "reply as well; it will replace the baseline "
                       "copy before the gate re-runs.")
        return prompt


# ------------------------------------------------------------------ 竞速

class LiveCoordinator(Coordinator):
    """工人换 LiveWorker（返工带旧交付）；run_race 改用磁盘分支：
    checkpoint 当前板盘 -> 每策略建一个分支 -> 候选实现+测试+bench
    stage 到分支 work/race-<策略>/ -> pytest 与 bench 在分支
    exec 内跑 -> 同 mock 规则定胜者。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.workers = [LiveWorker(self.board, f"worker-{i + 1}",
                                   self.llm)
                        for i in range(len(self.workers))]

    def run_task(self, task_spec, max_rounds):
        """同父类流程，多一步 baseline 连带修复：失败若源于
        已通过的 lib 文件（跨任务缺陷，如 T1 parser 连累 T2），
        工人可连带交付该文件的修正版，协调者在门禁前把它写回
        lib/ 并记 baseline_patched 事件，门禁仍是唯一裁判。"""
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
                raise RuntimeError(
                    f"worker claimed {done!r}, expected {tid!r}")
            self.events.emit("task_delivered", task=tid,
                             worker=worker.worker_id, round=round_no)

            # 连带修复落 lib（须在门禁取 baseline 之前）
            for path in task.get("also_fix") or []:
                content = self.board.get_text(
                    f"tasks/{tid}/deliverable/{path}")
                if content is not None:
                    self.board.put_text("lib/" + path, content)
                    self.events.emit("baseline_patched", task=tid,
                                     file=path, round=round_no)

            deliverables = {}
            for path in task_spec["deliver"]:
                content = self.board.get_text(
                    f"tasks/{tid}/deliverable/{path}")
                if content is not None:
                    deliverables[path] = content
            result = self.gate.check(
                deliverables=deliverables, baseline=self._lib_files(),
                tests=self._tests_for(task_spec),
                required=task_spec["deliver"], round_no=round_no)
            self.board.put_text(
                f"tasks/{tid}/gate_round{round_no}.json",
                json.dumps({"passed": result.passed,
                            "failures": result.failures,
                            "pytest_summary": result.pytest_summary},
                           ensure_ascii=False, indent=1))

            task = self._read_task(tid)
            if result.passed:
                for path, content in deliverables.items():
                    self.board.put_text("lib/" + path, content)
                task["status"] = "passed"
                self._write_task(task)
                self.events.emit("gate_passed", task=tid,
                                 round=round_no,
                                 pytest=result.pytest_summary)
                self.events.emit("task_passed", task=tid,
                                 round=round_no)
                self.summary["tasks"][tid] = {"status": "passed",
                                              "rounds": round_no}
                return True

            self.events.emit("gate_rejected", task=tid,
                             round=round_no, failures=result.failures,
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
            # 连带修复范围 = 全部 baseline：pytest.raises 型测试的
            # 失败回溯里没有被测代码的帧（异常被捕获后只剩断言
            # 帧），靠回溯定位责任文件不可靠（第五轮实测）；而
            # baseline 本来就在工人 prompt 里（ALREADY-PASSED
            # FILES），放开全体、由工人对照打回单自行定位，
            # 门禁仍是唯一裁判。
            task["also_fix"] = sorted(self._lib_files())
            self._write_task(task)
        return False

    def assemble_final(self):
        """总装门禁 + 集成修复轮（覆盖父类的一次性总装）：
        全套测试不过时，把打回单 + 全部 lib + 全部测试交给工人
        做集成修复（只许改 lib 已有文件），门禁复判，最多 2 轮。
        动机（第六轮实测）：竞速胜者 parser 只过了竞速口径的
        parser 测试，却不支持 Sheet 传入的 "=" 前缀，总装时
        sheet 测试整片 #NAME?——集成问题只能在总装层修。"""
        max_repairs = 2
        for attempt in range(1, max_repairs + 2):
            lib = self._lib_files()
            result = self.gate.check(
                deliverables=lib, baseline={}, tests=self.tests,
                required=sorted(lib.keys()), round_no=attempt)
            self.events.emit("final_gate", passed=result.passed,
                             pytest=result.pytest_summary,
                             failures=result.failures)
            if result.passed or attempt > max_repairs:
                for path, content in lib.items():
                    self.board.put_text(f"final/{path}", content)
                self.summary["final_gate_passed"] = result.passed
                self.summary["final_files"] = sorted(lib.keys())
                self.events.emit("assembled",
                                 files=sorted(lib.keys()))
                return result.passed
            lib_blob = "\n\n".join(
                f"--- {p} ---\n{c}" for p, c in sorted(lib.items()))
            tests_blob = "\n\n".join(
                f"--- {p} ---\n{c}"
                for p, c in sorted(self.tests.items()))
            prompt = "\n".join([
                "TASK: FINAL-REPAIR", f"ROUND: {attempt}",
                f"FILES: {', '.join(sorted(lib.keys()))}",
                "TITLE: fix the assembled library so the full "
                "test suite passes",
                "SPEC:", self.board.get_text("spec/SPEC.md") or "",
                "CURRENT LIBRARY FILES:", lib_blob,
                "GATE TESTS:", tests_blob,
                "FINAL GATE REJECTION SLIP (fix every item):",
                "\n".join(result.failures),
                "Reply with a JSON object containing ONLY the "
                "files you change, mapping each file path to its "
                "full corrected content.",
            ])
            try:
                files = parse_llm_files(self.llm.complete(prompt),
                                        sorted(lib.keys()))
            except Exception as e:  # noqa: BLE001 - 修复失败如实收尾
                self.events.emit("final_repair_failed",
                                 round=attempt, error=str(e))
                files = {}
            changed = []
            for path, content in files.items():
                if path in lib:
                    self.board.put_text("lib/" + path, content)
                    changed.append(path)
            self.events.emit("final_repair", round=attempt,
                             changed=changed)
        return False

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
        cp_name = f"race-{tid}-{int(time.time())}"
        self.board.checkpoint(cp_name)
        self.events.emit("race_checkpoint", task=tid, checkpoint=cp_name)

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

            branch = self.board.branch(f"race-{tid}-{strategy}", cp_name)
            prefix = f"work/race-{strategy}"
            tree = dict(baseline)
            tree[module] = files[module]
            tree.update(tests)
            tree["bench.py"] = _BENCH_TEMPLATE.format(
                formula=race["bench_formula"])
            for rel, text in tree.items():
                branch.put_text(f"{prefix}/{rel}", text)
            _, out, err = branch.exec_raw(
                f"cd /mnt/archil/{prefix} && "
                f"PYTHONPATH={PYLIBS} python3 -m pytest -q --no-header "
                f"-p no:cacheprovider "
                + " ".join(sorted(tests.keys())))
            combined = out + err
            n_pass = _count(combined, "passed")
            n_fail = _count(combined, "failed") + _count(combined, "error")
            _, bench_out, bench_err = branch.exec_raw(
                f"cd /mnt/archil/{prefix} && python3 bench.py")
            bench = _last_json(bench_out + bench_err)
            results[strategy] = {
                "tests_passed": n_pass, "tests_failed": n_fail,
                "median_ms": bench.get("median_ms"),
                "stress_median_ms": bench.get("stress_median_ms"),
            }
            self.events.emit("race_candidate", task=tid,
                             strategy=strategy, **results[strategy])

        def score(item):
            r = item[1]
            bench_ms = r["stress_median_ms"]
            if bench_ms is None:
                bench_ms = r["median_ms"] or float("inf")
            return (r["tests_passed"], -bench_ms)

        winner = max(results.items(), key=score)[0]
        self.board.put_text("lib/" + module, contents[winner])
        self.board.put_text(
            f"tasks/{tid}/race_result.json",
            json.dumps({"winner": winner, "results": results},
                       ensure_ascii=False, indent=1))
        task["status"] = "passed"
        self._write_task(task)
        self.events.emit("race_decided", task=tid, winner=winner,
                         results=results)
        self.summary["race"] = {"task": tid, "winner": winner,
                                "results": results}
        self.summary["tasks"][tid] = {"status": "passed", "rounds": 1}
        return True


# ------------------------------------------------------------------ 秀场

def _wait_status(sb, wanted, timeout_s=240):
    deadline = time.time() + timeout_s
    while time.time() < deadline and sb.status not in wanted + (
            "failed", "deleted"):
        time.sleep(5)
        sb.refresh()
    return sb.status


def sandbox_showpiece(client, board, ts):
    """沙箱秀分两段（实测约束：挂盘沙箱 fork 被 API 拒绝——
    pause 路径 409 "mounted disks"，stop 后 fork 又缺 checkpoint；
    fork 只对无挂载沙箱成立）：
    A 挂共享盘沙箱：create -> running -> stop -> start（生命周期
      与盘持久性）；B 无挂载沙箱：create -> running -> fork。
    失败只记录，不影响主流程结论。"""
    result = {"attempted": True}
    sb = plain = fork = None
    try:
        sb = client.create_sandbox(f"forklift-show-{ts}",
                                   mounts=[(board, "/mnt/archil")])
        result["sandbox_id"] = sb.sandbox_id
        result["mounted_booted_status"] = _wait_status(sb, ("running",))
        if sb.status == "running":
            sb.stop()
            result["mounted_stopped_status"] = sb.status
            sb.start()
            result["mounted_restarted_status"] = _wait_status(
                sb, ("running",))
        plain = client.create_sandbox(f"forklift-fork-{ts}")
        result["fork_source_id"] = plain.sandbox_id
        result["plain_booted_status"] = _wait_status(plain, ("running",))
        if plain.status == "running":
            fork = plain.fork(f"forklift-fork-child-{ts}")
            result["fork_id"] = fork.sandbox_id
            result["fork_status"] = fork.status
    except Exception as e:  # noqa: BLE001 - 秀场失败如实记录
        result["error"] = f"{type(e).__name__}: {e}"
    finally:
        for obj in (fork, plain, sb):
            if obj is not None:
                try:
                    obj.delete()
                except Exception:  # noqa: BLE001
                    pass
    return result


# ------------------------------------------------------------------ 主流程

def load_tests():
    tests = {}
    tdir = os.path.join(PROJECT, "taskspec", "tests")
    for name in sorted(os.listdir(tdir)):
        if name.endswith(".py"):
            with open(os.path.join(tdir, name), encoding="utf-8") as f:
                tests[f"tests/{name}"] = f.read()
    return tests


def _disk_ids(rest):
    ids = set()
    for d in rest.list_disks():
        did = d.get("id") or d.get("diskId")
        if did:
            ids.add(did)
    return ids


def main():
    out_dir = os.path.join(PROJECT, "out_live")
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    ts = int(time.time())

    client = make_client("real")
    rest = client.rest
    before_ids = _disk_ids(rest)

    board = client.create_board(f"forklift-crew-{ts}")
    print(f"board disk: {board.disk_id} (name=forklift-crew-{ts})",
          flush=True)

    # pytest 装到盘上一次，之后所有 gate/race exec 经 PYTHONPATH 复用
    code, out, err = board.exec_raw(
        "pip3 install --quiet --target /mnt/archil/.pylibs pytest && "
        f"PYTHONPATH={PYLIBS} python3 -m pytest --version",
        timeout_seconds=300)
    print(f"pytest setup exit={code}: {(out + err).strip()[-200:]}",
          flush=True)
    if code != 0:
        return 1

    with open(os.path.join(PROJECT, "taskspec", "SPEC.md"),
              encoding="utf-8") as f:
        spec_md = f.read()
    with open(os.path.join(PROJECT, "taskspec", "tasks.json"),
              encoding="utf-8") as f:
        tasks_doc = json.load(f)

    llm = JarvisLLM()
    coord = LiveCoordinator(board, client, llm, workers=3,
                            gate=RemoteGate(board), tests=load_tests())
    coord.setup(spec_md, tasks_doc)
    summary = coord.run_all()
    print(f"tasks: {json.dumps(summary['tasks'], ensure_ascii=False)}",
          flush=True)

    showpiece = sandbox_showpiece(client, board, ts)
    print(f"sandbox showpiece: {json.dumps(showpiece, ensure_ascii=False)}",
          flush=True)

    # 经 exec 读回校验：事件日志与最终包都绕过缓存从盘上重读
    events_text = board.get_text("events.jsonl", fresh=True) or ""
    events = [json.loads(line) for line in events_text.splitlines()
              if line.strip()]
    final_keys = board.list_keys_fresh("final/")
    final_files = sorted(k[len("final/"):] for k in final_keys)
    verified = final_files == sorted(summary.get("final_files") or [])
    for key in final_keys:
        rel = key[len("final/"):]
        dest = os.path.join(out_dir, "final", *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(board.get_text(key, fresh=True) or "")

    llm_totals = llm.totals()
    live_summary = dict(summary)
    live_summary["live"] = {
        "disk_id": board.disk_id,
        "disk_name": f"forklift-crew-{ts}",
        "llm": llm_totals,
        "sandbox_showpiece": showpiece,
        "verification": {"final_files_match": verified,
                         "final_files_on_disk": final_files},
    }
    with open(os.path.join(out_dir, "events.jsonl"), "w",
              encoding="utf-8") as f:
        f.write(events_text)
    with open(os.path.join(out_dir, "summary.json"), "w",
              encoding="utf-8") as f:
        json.dump(live_summary, f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "replay.html"), "w",
              encoding="utf-8") as f:
        f.write(generate(events, summary))

    # 清理：删本次新建的非板盘（重复建盘/探针残留），板盘保留
    after = rest.list_disks()
    for d in after:
        did = d.get("id") or d.get("diskId")
        name = d.get("name") or ""
        if did and did not in before_ids and did != board.disk_id and (
                name.startswith("forklift-crew-")
                or name.startswith("probe")):
            try:
                rest.delete_disk(did)
                print(f"cleaned extra disk {did} ({name})", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"cleanup failed for {did}: {e}", flush=True)

    rejections = [e for e in events if e["kind"] == "gate_rejected"]
    print(f"events: {len(events)}")
    print(f"gate rejections: {len(rejections)}")
    if summary.get("race"):
        print(f"race winner: {summary['race']['winner']} "
              f"{json.dumps(summary['race']['results'], ensure_ascii=False)}")
    print(f"final gate passed: {summary['final_gate_passed']}")
    print(f"final files verified on disk: {verified} {final_files}")
    print(f"llm usage: {json.dumps(llm_totals)}")
    print(f"board disk kept: {board.disk_id}")
    print(f"replay: {os.path.join(out_dir, 'replay.html')}")
    ok = bool(summary["final_gate_passed"]) and verified
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
