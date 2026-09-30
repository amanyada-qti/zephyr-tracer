<!-- SPDX-License-Identifier: Apache-2.0 -->

# zTracer Documentation

---

## Document Index

| # | Document | Description | Probe Coverage |
|---|----------|-------------|----------------|
| 1 | [Introduction](./01-introduction.md) | Why zTracer, features, use cases, competitive positioning | — |
| 2 | [System Architecture](./02-system-architecture.md) | System architecture, data flow, component diagrams | Event categories table |
| 3 | [Source Code Structure](./03-source-code-structure.md) | Directory tree, purpose, contents, ownership | — |
| 4a | [CPU Dashboard](./04a-cpu-dashboard.md) | CPU timeline, thread lanes, load curves, range selection | §2: Events, wall-clock fix, cycle scaling, CTF patch |
| 4b | [Memory Dashboard](./04b-memory-dashboard.md) | Stack, heap, slab, dynamic RAM quadrants | §2: Events, probe snippets, poll vs push, design notes |
| 4c | [Heap Profiler](./04c-heap-profiler.md) | Allocation table, flamegraph, Call-Chain Ledger, CPU profiling | §2: Linker wrap, shadow table, FP chain walk, CPU sampling |
| 5 | [Developer Guide](./05-developer-guide.md) | Local setup, build, test, contribution workflow | — |
