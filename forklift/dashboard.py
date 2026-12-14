"""回放仪表盘：读 events.jsonl（+ summary）生成单文件 replay.html。

纯静态、零外部资源：时间线、任务状态、分叉竞速对比、门禁打回记录、
最终产物，一页看完整个建造过程。
"""
import html
import json
from datetime import datetime


def _esc(x):
    return html.escape(str(x))


def _detail(event):
    skip = {"seq", "ts", "ts_iso", "kind"}
    rest = {k: v for k, v in event.items() if k not in skip}
    return json.dumps(rest, ensure_ascii=False)


def generate(events, summary=None):
    summary = summary or {}
    tasks = summary.get("tasks", {})
    race = summary.get("race") or {}
    rejections = [e for e in events if e["kind"] == "gate_rejected"]
    race_cands = [e for e in events if e["kind"] == "race_candidate"]

    t0 = events[0]["ts"] if events else 0

    timeline_rows = "\n".join(
        f"<tr><td>{e['seq']}</td><td>+{e['ts'] - t0:.1f}s</td>"
        f"<td><span class='kind k-{_esc(e['kind'])}'>{_esc(e['kind'])}</span></td>"
        f"<td><code>{_esc(_detail(e))}</code></td></tr>"
        for e in events)

    task_rows = "\n".join(
        f"<tr><td>{_esc(tid)}</td><td>{_esc(info.get('status'))}</td>"
        f"<td>{_esc(info.get('rounds'))}</td></tr>"
        for tid, info in tasks.items()) or "<tr><td colspan=3>—</td></tr>"

    race_rows = "\n".join(
        f"<tr><td>{_esc(e.get('strategy'))}</td>"
        f"<td>{_esc(e.get('tests_passed'))}</td>"
        f"<td>{_esc(e.get('tests_failed'))}</td>"
        f"<td>{_fmt_ms(e.get('median_ms'))}</td>"
        f"<td>{_fmt_ms(e.get('stress_median_ms'))}</td>"
        f"<td>{'🏆 winner' if race.get('winner') == e.get('strategy') else ''}</td></tr>"
        for e in race_cands) or "<tr><td colspan=6>—</td></tr>"

    rejection_items = "\n".join(
        f"<li><b>{_esc(e.get('task'))}</b> round {_esc(e.get('round'))}"
        f"<ul>{''.join(f'<li><code>{_esc(f)}</code></li>' for f in e.get('failures', []))}</ul></li>"
        for e in rejections) or "<li>无打回</li>"

    final_files = summary.get("final_files", [])
    final_items = "\n".join(f"<li><code>{_esc(p)}</code></li>"
                            for p in final_files) or "<li>—</li>"
    final_gate = summary.get("final_gate_passed")

    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<title>Forklift Crew — Replay</title>
<style>
body {{ font-family: ui-monospace, Menlo, Consolas, monospace;
  background: #0d1117; color: #e6edf3; margin: 2rem auto; max-width: 1100px;
  padding: 0 1rem; }}
h1 {{ font-size: 1.4rem; }} h2 {{ font-size: 1.1rem; margin-top: 2rem;
  border-bottom: 1px solid #30363d; padding-bottom: .3rem; }}
table {{ border-collapse: collapse; width: 100%; font-size: .82rem; }}
td, th {{ border: 1px solid #30363d; padding: .3rem .5rem;
  text-align: left; vertical-align: top; }}
th {{ background: #161b22; }}
code {{ color: #79c0ff; word-break: break-all; }}
.kind {{ padding: .05rem .4rem; border-radius: .5rem; background: #21262d; }}
.k-gate_rejected {{ background: #5a1d1d; }}
.k-gate_passed, .k-task_passed, .k-final_gate {{ background: #1d4d2b; }}
.k-race_decided {{ background: #4d3d1d; }}
.badge {{ font-size: 1rem; padding: .2rem .6rem; border-radius: .5rem;
  background: #1d4d2b; }}
.badge.bad {{ background: #5a1d1d; }}
</style></head><body>
<h1>🚜 Forklift Crew — 建造回放</h1>
<p>事件 {len(events)} 条 · 打回 {len(rejections)} 次 ·
竞速胜者 <b>{_esc(race.get('winner') or '—')}</b> ·
最终门禁 <span class="badge {'bad' if final_gate is False else ''}">
{'PASS' if final_gate else 'FAIL' if final_gate is False else '—'}</span></p>
<p style="color:#8b949e">生成于 {_esc(datetime.now().isoformat(timespec='seconds'))} ·
全部通信经一块共享 Archil 持久盘，事件日志即审计链。</p>

<h2>任务状态</h2>
<table><tr><th>任务</th><th>状态</th><th>门禁轮次</th></tr>{task_rows}</table>

<h2>分叉竞速（同测试定胜负，平局比基准耗时）</h2>
<table><tr><th>策略</th><th>测试通过</th><th>测试失败</th>
<th>常规基准 ms/次</th><th>长公式基准 ms/次</th><th></th></tr>{race_rows}</table>

<h2>门禁打回记录</h2>
<ul>{rejection_items}</ul>

<h2>最终产物</h2>
<ul>{final_items}</ul>

<h2>事件时间线</h2>
<table><tr><th>#</th><th>相对时间</th><th>事件</th><th>详情</th></tr>
{timeline_rows}</table>
</body></html>
"""


def _fmt_ms(x):
    if x is None:
        return "—"
    return f"{x:.3f}"
