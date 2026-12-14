# Forklift Crew 🚜

**A crew of AI agents that builds tested software together, communicating only through one shared [Archil](https://archil.com) durable disk.**

A coordinator breaks a real coding job into subtasks and writes them to a shared Archil disk — the blackboard. Workers pick up tasks, write code with an LLM, and deliver back onto the same disk. Every delivery must pass a **deterministic gate** (pytest, run inside Archil — machines judge, models don't). Rejections come back as itemized slips and the worker reworks, up to 3 rounds. For the hardest module, the crew **forks the disk into two branches** from a checkpoint and races two implementations against the same tests and benchmarks; the winner is merged. Every action is appended to `events.jsonl` on the disk and can be replayed as a single-page dashboard.

The demo job is real work: the crew collaboratively builds **minisheet**, a small spreadsheet formula engine (lexer, parser, evaluator, cell references, SUM/AVG ranges, cycle detection — spec in `taskspec/SPEC.md`, 26 gate tests).

## The live run (real Archil, 2026-12-14)

One full run against the production Archil API, disk `dsk-00000000002b1155`:

- **4/4 subtasks passed** the deterministic gate; the gate rejected deliveries **4 times** along the way, and every rejection was reworked to green.
- **Fork race on disk branches**: checkpoint → two branches, two parser strategies, same 10 tests each. Both passed 10/10, so the stress benchmark decided it: recursive descent **10.41 ms** vs shunting-yard **10.64 ms**. Winner merged.
- **Final assembly gate: 26/26 tests passed** (after one integration fix round).
- **Sandbox showpiece**: a sandbox with the shared disk mounted was created, stopped and restarted over the REST API; an unmounted sandbox was forked.
- The winning run's LLM bill: 10 calls, 20,199 output tokens, **≈ $0.81**. Full evidence in [`out_live/`](out_live/) — `events.jsonl` (32 events), `summary.json`, `replay.html`, and the finished `minisheet` package, read back from the disk and verified file by file.

Three real engineering lessons fell out of the loop, all fixed in code: rejection slips must carry assertion details or workers can't aim their fixes; rework prompts must include the previous delivery or fixes regress; and a failing test in one task can be a bug in another task's file, so the crew can patch baseline files under coordinator control (logged as `baseline_patched` events).

## How it works

```
        ┌────────────┐   task files    ┌──────────────────────┐
        │ Coordinator│ ───────────────▶│  Shared Archil Disk  │
        │            │◀─────────────── │  spec/ tasks/ lib/   │
        └────────────┘  deliverables   │  events.jsonl final/ │
              │                        └──────────────────────┘
              │ gate (pytest in Archil exec)   ▲        ▲
              ▼                                │        │
        rejection slip → rework        ephemeral Archil exec
                                       containers do the file
        fork race: disk checkpoint     work + run the tests;
        → 2 branches → race → merge    the disk is the only
                                       thing that persists
```

- **Blackboard = ledger.** Coordinator and workers never talk directly. Tasks, deliveries, rejection slips and the event log all live on the durable disk: auditable, replayable, resumable. Kill any compute — the work survives on the disk.
- **Deterministic gate.** Deliveries are judged by pytest and file-integrity checks executed *inside* Archil (`POST /api/disks/{id}/exec`), never by a model's opinion. The gate emits itemized rejection slips; the LLM only reworks.
- **Fork race.** One module, one checkpoint, two disk branches, two implementations in parallel. Tests first, benchmark breaks ties, winner merges into the final assembly.
- **Thin REST client.** `forklift/archil_wrap.py` wraps the Archil REST API (disks, exec, checkpoints, branches, sandbox lifecycle) behind a small Board/Sandbox interface, with a local Mock implementation of the same interface so the whole pipeline also runs offline.

Two Archil behaviours worth knowing, both discovered live and handled in code: checkpoints are created from inside the disk (`archil checkpoints create`), not via REST; and a sandbox with mounted disks cannot be forked from its stop checkpoint — fork an unmounted sandbox after its pause settles instead.

## Layout

```
forklift/            the crew engine
  archil_wrap.py     Archil REST client + local Mock, one interface
  events.py          append-only events.jsonl log
  coordinator.py     split / dispatch / gate / rework / race / assemble
  worker.py          worker loop + OpenAI-compatible LLM client (stdlib)
  gate.py            deterministic gate (integrity + pytest)
  dashboard.py       events.jsonl -> single-file replay.html
  fakeimpl/          canned implementations for the offline mock run
taskspec/            the demo job: SPEC.md, tasks.json, tests/ (26 tests)
scripts/
  run_local_mock.py  full pipeline offline, no keys needed
  run_live.py        full pipeline against real Archil
out_live/            evidence from the live run (events, summary, replay)
```

## Run the mock (offline, no keys)

```bash
uv venv .venv && uv pip install --python .venv/bin/python pytest
.venv/bin/python scripts/run_local_mock.py
```

Expected: all 4 subtasks pass (one delivery is rejected and reworked), the fork race prints a winner with benchmark numbers, the final gate passes, and `out/replay.html` renders the run.

## Run it live

You need an Archil account with an API key and any OpenAI-compatible LLM endpoint for the workers:

```bash
export ARCHIL_API_KEY=...        # or wire your own credential source
export LLM_BASE_URL=... LLM_API_KEY=... LLM_MODEL=...
.venv/bin/python scripts/run_live.py
```

The live runner creates a fresh board disk, runs the same pipeline with the gate executing inside Archil, races the parser on disk branches, performs the sandbox lifecycle showpiece, and writes its evidence to `out_live/`. The board disk is left in your account so you can inspect the blackboard yourself.

## Built for the Archil Holiday Hackathon

By le zhu, with an AI crew on both sides of the disk. MIT licensed.
