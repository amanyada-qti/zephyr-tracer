# zTracer probe (WASP component)

Target-side probe of [zTracer](https://github.com/qualcomm-zephyr/zTracer).
Records Zephyr RTOS thread, ISR and scheduling events in CTF format into a
RAM buffer, exposed through shell commands for capture.

This branch (`wasp-ztracer-probe`) is consumed by WASP as an application
component and is checked out at `wasp_proc/applications/zTracer`.
Host-side tools (parser, visualizer) live on the `main` branch of zTracer.

## Layout

```text
zTracer/
├── config/
│   ├── CMakeLists.txt               # component entry point
│   ├── Kconfig                      # zTracer options (enabled by default)
│   ├── prj_balsam_apss_board.conf   # balsam APSS 64-bit
│   ├── prj_balsam_apss32_board.conf # balsam APSS 32-bit
│   └── prj_qemu_cortex_a53.conf     # QEMU Cortex-A53 SMP
├── devicetree/                      # per-board overlays
├── src/                             # probe implementation
└── README.md
```

## Disabling

zTracer is **enabled by default**. To disable it for a build:

1. Set `CONFIG_ZTRACER_PROBE_MOD_ENABLED=n` in your board conf or via `menuconfig`.

To add zTracer to a new image, add `applications/zTracer` to the image YAML:
```yaml
- -DZEPHYR_APP_AREA="config;applications/zTracer"
```

## Capturing a trace

On the target shell:

```
trace_start          # start tracing (fills RAM buffer)
trace_stop           # stop tracing
trace_status         # show buffer fill level
trace_save           # save to /data:/logs/ztrace.bin (default path)
trace_save /data:/ztrace.bin   # save to a custom path
```

Copy `ztrace.bin` to the host and decode with the zTracer host tools on the
`main` branch of [zTracer](https://github.com/qualcomm-zephyr/zTracer).

## Supported targets

| Board | Backend |
|---|---|
| balsam APSS 64-bit (`balsam_apss_board`) | CTF + RAM buffer |
| balsam APSS 32-bit (`balsam_apss32_board`) | CTF + RAM buffer |
| QEMU Cortex-A53 SMP (`qemu_cortex_a53`) | CTF + UART |