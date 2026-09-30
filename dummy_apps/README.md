# dummy_apps — Demo Workload for zTracer

Seven modules that simulate real embedded subsystems. Each module auto-starts via
`SYS_INIT` and creates one or more Zephyr threads — no `main()` required.

**Purpose:** Provide a realistic multi-threaded workload for demonstrating and testing
zTracer dashboards. Delete this directory after demo.

---

## Modules

| Module | Kconfig flag | Threads created | Simulates |
|--------|-------------|-----------------|-----------|
| `dummy_camera/` | `CONFIG_DUMMY_CAMERA_ENABLED` | `cam_capture`, `cam_isp`, `cam_encoder` | Camera pipeline (capture → ISP → encode) |
| `dummy_audio/` | `CONFIG_DUMMY_AUDIO_ENABLED` | `aud_decoder`, `aud_mixer` | Audio codec pipeline |
| `dummy_network/` | `CONFIG_DUMMY_NETWORK_ENABLED` | `net_rx`, `net_tx` | Network packet RX/TX stack |
| `dummy_display/` | `CONFIG_DUMMY_DISPLAY_ENABLED` | `disp_render` | Display renderer |
| `dummy_sensor/` | `CONFIG_DUMMY_SENSOR_ENABLED` | `sns_poll`, `sns_proc` | Sensor polling and processing |
| `dummy_sync/` | `CONFIG_DUMMY_SYNC_ENABLED` | `sync_waiter`, `mutex_low`, `mutex_high` | Semaphore / mutex synchronization workload |
| `dummy_mem_test/` | `CONFIG_DUMMY_MEM_TEST_ENABLED` | `mem_test` | Deterministic A/B/C/D heap allocation chain (Call-Chain Ledger test) |

**Total threads: 14**

---

## Enabling Modules

All modules are disabled by default. Enable them in `zTracer/prj.conf`:

```kconfig
CONFIG_DUMMY_APPS_ENABLED=y
CONFIG_DUMMY_CAMERA_ENABLED=y
CONFIG_DUMMY_AUDIO_ENABLED=y
CONFIG_DUMMY_NETWORK_ENABLED=y
CONFIG_DUMMY_DISPLAY_ENABLED=y
CONFIG_DUMMY_SENSOR_ENABLED=y
CONFIG_DUMMY_SYNC_ENABLED=y
CONFIG_DUMMY_MEM_TEST_ENABLED=y
```

---

## SYS_INIT Priorities

| Module | Priority | Notes |
|--------|----------|-------|
| `dummy_camera` | 50 | First to start |
| `dummy_audio` | 51 | |
| `dummy_network` | 52 | |
| `dummy_display` | 53 | |
| `dummy_sensor` | 54 | |
| `dummy_sync` | 55 | |
| `dummy_mem_test` | 56 | Last to start |

---

## dummy_mem_test — Call-Chain Ledger Test

`dummy_mem_test` implements the canonical A→B→C→D call-chain analogy used in the
Call-Chain Memory Ledger documentation. It runs a bounded number of allocation batches
and is designed to produce a small, hand-verifiable ledger.

**Scenario selector:** Change `MEM_TEST_SCENARIO` in `dummy_mem_test/dummy_mem_test.c`
to exercise different edge cases (1 = clean baseline, 2 = pure leak, 3 = mixed, 4 = partial).

See `docs/04c-heap-profiler.md` §6 for the expected ledger output.