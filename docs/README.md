<!-- SPDX-License-Identifier: Apache-2.0 -->

# zTracer Documentation

> **Audience:** Engineers onboarding to zTracer, contributors, and maintainers.
> This documentation set covers the full system — from motivation and architecture to
> dashboard internals and developer workflow.

---

## Document Index

| # | Document | Description |
|---|----------|-------------|
| 1 | [Introduction](./01-introduction.md) | Why zTracer, features, use cases, competitive positioning |
| 2 | [System Architecture](./02-system-architecture.md) | System architecture, data flow, component diagrams |
| 3 | [Source Code Structure](./03-source-code-structure.md) | Directory tree, purpose, contents, ownership |
| 4a | [CPU Dashboard](./04a-cpu-dashboard.md) | CPU timeline, thread lanes, load curves, range selection |
| 4b | [Memory Dashboard](./04b-memory-dashboard.md) | Stack, heap, slab, dynamic RAM quadrants |
| 4c | [Heap Profiler](./04c-heap-profiler.md) | Allocation table, flamegraph, CPU profiling |
| 5 | [Developer Guide](./05-developer-guide.md) | Local setup, build, test, contribution workflow |

---

## Quick Start

```bash
# 1. Build firmware
cd zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run

# 2. Capture trace (Terminal 2)
babeltrace2 ctf/ > trace.txt

# 3. Launch visualizer
python ztracer_visualizer/post_process/main.py trace.txt
```

---

## Platform Requirements

| Component | Requirement |
|-----------|-------------|
| Host OS | Linux (Ubuntu 20.04+) |
| Zephyr | v4.3.0+ |
| Zephyr SDK | v0.17.4 |
| Python | 3.10+ |
| PySide6 | ≥ 6.5.0 |
| babeltrace2 | Any recent version |
| QEMU | qemu-system-aarch64 |