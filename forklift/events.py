"""事件日志：往共享盘上的 events.jsonl 追加结构化事件。

事件是全流程的审计链：协调者/工人/门禁的每个动作都落一条，
dashboard 只读这份日志就能回放全程。字段：seq、ts（epoch 秒）、
ts_iso、kind、其余为各 kind 的自定义字段。

注意：RealBoard.append_line 非原子，事件写入只由协调者单点执行，
工人不直写 events.jsonl（工人动作由协调者代记或经任务文件回传）。
"""
import json
import time
from datetime import datetime, timezone

EVENTS_KEY = "events.jsonl"


class EventLog:
    def __init__(self, board, key=EVENTS_KEY):
        self.board = board
        self.key = key
        self._seq = len(self.read_all())

    def emit(self, kind, **fields):
        self._seq += 1
        now = time.time()
        event = {
            "seq": self._seq,
            "ts": now,
            "ts_iso": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
            "kind": kind,
        }
        event.update(fields)
        self.board.append_line(self.key, json.dumps(event, ensure_ascii=False))
        return event

    def read_all(self):
        text = self.board.get_text(self.key)
        if not text:
            return []
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def load_events_file(path):
    """从本地 JSONL 文件读事件（dashboard 离线回放用）。"""
    events = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events
