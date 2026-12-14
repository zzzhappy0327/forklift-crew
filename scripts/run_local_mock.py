#!/usr/bin/env python3
"""一键 mock 全流程：MockArchil + FakeLLM，无 key、无网络。

拆分 -> 派发 -> 交付 -> 门禁打回（T2 第一轮故意缺陷）-> 返工 ->
分叉竞速（T4）-> 汇总组装 -> 生成 replay.html。
产物落在 ~/workspace/archil-hackathon/out/。

用法（需带 pytest 的解释器）：
  .venv/bin/python scripts/run_local_mock.py
"""
import json
import os
import shutil
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT)

from forklift.archil_wrap import make_client          # noqa: E402
from forklift.coordinator import Coordinator          # noqa: E402
from forklift.dashboard import generate               # noqa: E402
from forklift.worker import FakeLLM                     # noqa: E402


def load_tests():
    tests = {}
    tdir = os.path.join(PROJECT, "taskspec", "tests")
    for name in sorted(os.listdir(tdir)):
        if name.endswith(".py"):
            with open(os.path.join(tdir, name), encoding="utf-8") as f:
                tests[f"tests/{name}"] = f.read()
    return tests


def main():
    out_dir = os.path.join(PROJECT, "out")
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir)

    client = make_client("mock", root=os.path.join(out_dir, "archil"))
    board = client.create_board("crew-disk")
    llm = FakeLLM(os.path.join(PROJECT, "forklift", "fakeimpl"))

    with open(os.path.join(PROJECT, "taskspec", "SPEC.md"),
              encoding="utf-8") as f:
        spec_md = f.read()
    with open(os.path.join(PROJECT, "taskspec", "tasks.json"),
              encoding="utf-8") as f:
        tasks_doc = json.load(f)

    coord = Coordinator(board, client, llm, workers=3, tests=load_tests())
    coord.setup(spec_md, tasks_doc)
    summary = coord.run_all()

    events = coord.events.read_all()
    with open(os.path.join(out_dir, "events.jsonl"), "w",
              encoding="utf-8") as f:
        f.write(board.get_text("events.jsonl") or "")
    with open(os.path.join(out_dir, "summary.json"), "w",
              encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    # 最终产物从盘上 final/ 拷到 out/final/
    for key in board.list_keys("final/"):
        rel = key[len("final/"):]
        dest = os.path.join(out_dir, "final", *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(board.get_text(key))
    with open(os.path.join(out_dir, "replay.html"), "w",
              encoding="utf-8") as f:
        f.write(generate(events, summary))

    rejections = [e for e in events if e["kind"] == "gate_rejected"]
    print(f"events: {len(events)}")
    print(f"tasks: {json.dumps(summary['tasks'], ensure_ascii=False)}")
    print(f"gate rejections: {len(rejections)}")
    if summary.get("race"):
        print(f"race winner: {summary['race']['winner']} "
              f"{json.dumps(summary['race']['results'], ensure_ascii=False)}")
    print(f"final gate passed: {summary['final_gate_passed']}")
    print(f"replay: {os.path.join(out_dir, 'replay.html')}")
    return 0 if summary["final_gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
