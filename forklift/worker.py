"""工人：轮询共享盘领任务 -> 调 LLM 写代码 -> 写交付，全程只经 Board。

LLM 走环境变量配置的 OpenAI 兼容接口（stdlib urllib，零新依赖）：
  LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
mock 模式用 FakeLLM：按 prompt 里的 TASK/ROUND/STRATEGY 标记，
从 fakeimpl/ 取罐头实现返回（其中 T2 第一轮故意交缺陷版，
让门禁打回 -> 返工的闭环在演示里真实发生）。
"""
import json
import os
import re
import urllib.request

TASKS_PREFIX = "tasks/"
LIB_PREFIX = "lib/"


# ------------------------------------------------------------------ LLM

class LLMClient:
    """OpenAI 兼容 chat/completions 客户端（真实路径）。"""

    def __init__(self, base_url=None, api_key=None, model=None):
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        self.model = model or os.environ.get("LLM_MODEL", "")
        if not (self.base_url and self.model):
            raise ValueError(
                "LLM 未配置：需要环境变量 LLM_BASE_URL / LLM_MODEL"
                "（LLM_API_KEY 视服务端要求）")

    def complete(self, prompt: str) -> str:
        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system",
                 "content": "You are a coding worker. Reply with a single "
                            "JSON object mapping file paths to full file "
                            "contents. No prose outside the JSON."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
        }).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.api_key}"})
        with urllib.request.urlopen(req, timeout=600) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return payload["choices"][0]["message"]["content"]


class FakeLLM:
    """mock 用假 LLM：读 fakeimpl/ 下的罐头实现，按标记选文件。"""

    def __init__(self, fakeimpl_root):
        self.root = fakeimpl_root

    def _read(self, rel):
        with open(os.path.join(self.root, *rel.split("/")),
                  encoding="utf-8") as f:
            return f.read()

    def complete(self, prompt: str) -> str:
        task = _marker(prompt, "TASK")
        round_no = int(_marker(prompt, "ROUND", "1"))
        files = [f.strip() for f in _marker(prompt, "FILES").split(",")]
        out = {}
        for path in files:
            name = path.split("/")[-1]
            if task == "T2" and name == "evaluator.py":
                rel = ("T2/minisheet/evaluator_buggy.py" if round_no == 1
                       else "T2/minisheet/evaluator.py")
            elif task == "T4":
                strategy = _marker(prompt, "STRATEGY")
                rel = f"T4/{strategy}/minisheet/parser.py"
            else:
                rel = f"{task}/minisheet/{name}"
            out[path] = self._read(rel)
        return json.dumps(out)


def _marker(prompt, name, default=None):
    m = re.search(rf"^{name}: (.+)$", prompt, flags=re.MULTILINE)
    if m:
        return m.group(1).strip()
    if default is not None:
        return default
    raise ValueError(f"prompt missing marker {name}:")


def parse_llm_files(reply: str, wanted: list) -> dict:
    """把 LLM 回复解析成 {path: content}。优先 JSON；单文件时兜底整段。"""
    text = reply.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n|```$", "", text, flags=re.MULTILINE)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if isinstance(v, str)}
    except json.JSONDecodeError:
        pass
    if len(wanted) == 1:
        return {wanted[0]: reply}
    raise ValueError("LLM reply is not a JSON file map")


# ------------------------------------------------------------------ Worker

class Worker:
    """一个工人身份。真实模式下这段循环跑在沙箱里（盘挂在本地或经
    对象接口访问同一块 Board）；mock 模式由协调者在进程内驱动。"""

    def __init__(self, board, worker_id, llm):
        self.board = board
        self.worker_id = worker_id
        self.llm = llm

    # -- 任务文件读写 --
    def _task_key(self, task_id):
        return f"{TASKS_PREFIX}{task_id}/task.json"

    def _load_task(self, task_id):
        raw = self.board.get_text(self._task_key(task_id))
        return json.loads(raw) if raw else None

    def _save_task(self, task):
        self.board.put_text(self._task_key(task["id"]),
                            json.dumps(task, ensure_ascii=False, indent=1))

    def claimable_tasks(self):
        ids = set()
        for key in self.board.list_keys(TASKS_PREFIX):
            parts = key.split("/")
            if len(parts) == 3 and parts[2] == "task.json":
                task = self._load_task(parts[1])
                if task and task["status"] in ("pending", "rework"):
                    ids.add(parts[1])
        return sorted(ids)

    # -- 主循环的一步：领一个任务并交付 --
    def run_once(self):
        claimable = self.claimable_tasks()
        if not claimable:
            return None
        task = self._load_task(claimable[0])
        task["status"] = "claimed"
        task["claimed_by"] = self.worker_id
        self._save_task(task)

        prompt = self._build_prompt(task)
        reply = self.llm.complete(prompt)
        files = parse_llm_files(reply, task["deliver"])

        for path, content in files.items():
            self.board.put_text(
                f"{TASKS_PREFIX}{task['id']}/deliverable/{path}", content)
        task["status"] = "delivered"
        task["delivered_files"] = sorted(files.keys())
        self._save_task(task)
        return task["id"]

    def _build_prompt(self, task):
        spec = self.board.get_text("spec/SPEC.md") or ""
        lib_files = {}
        for key in self.board.list_keys(LIB_PREFIX):
            lib_files[key[len(LIB_PREFIX):]] = self.board.get_text(key)
        lib_blob = "\n\n".join(
            f"--- {p} ---\n{c}" for p, c in sorted(lib_files.items()))
        slip = task.get("gate_slip") or "none"
        strategy = task.get("strategy")
        lines = [
            f"TASK: {task['id']}",
            f"ROUND: {task.get('round', 1)}",
            f"FILES: {', '.join(task['deliver'])}",
        ]
        if strategy:
            lines.append(f"STRATEGY: {strategy}")
        lines += [
            f"TITLE: {task['title']}",
            "SPEC:",
            spec,
            "ALREADY-PASSED FILES (interfaces to build on):",
            lib_blob or "(none)",
            "GATE REJECTION SLIP (fix every item if present):",
            slip,
            "Implement exactly the FILES listed. Reply with a JSON object "
            "mapping each file path to its full content.",
        ]
        return "\n".join(lines)
