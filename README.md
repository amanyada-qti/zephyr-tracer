## License

This project is licensed under the BSD 3-Clause License. See [LICENSE.txt](LICENSE.txt) for details.

# zTracer probe (WASP component)

Target-side probe of [zTracer](https://github.com/qualcomm-zephyr/zephyr-tracer).
Records Zephyr RTOS thread, ISR and scheduling events in CTF format into a
RAM buffer, exposed through shell commands for capture.

This branch (`wasp-ztracer-probe`) is consumed by WASP as an application
component and is checked out at `wasp_proc/applications/zTracer`.
Host-side tools (parser, visualizer) live on the `main` branch of zTracer.

## Layout

```text
zTracer/
├── CMakeLists.txt                   # component root entry point
├── config/
│   ├── CMakeLists.txt               # app-area entry point (guards CMakeLists.txt)
│   ├── Kconfig                      # zTracer options (enabled by default)
│   ├── prj_balsam_apss_board.conf   # balsam APSS 64-bit
│   ├── prj_balsam_apss32_board.conf # balsam APSS 32-bit
│   └── prj_qemu_cortex_a53.conf     # QEMU Cortex-A53 SMP
├── dts/                             # per-board devicetree overlays
├── include/                         # public headers
├── src/                             # probe implementation
├── tests/
│   └── ztests/                      # ztest suites (CONFIG_ZTRACER_ZTEST)
└── README.md
```

## Disabling

zTracer is **enabled by default**. To disable it for a build, set
`CONFIG_ZTRACER_PROBE_MOD_ENABLED=n` in your board conf file.

## Capturing a trace

Two capture modes are available, selected by `CONFIG_ZTRACER_BOOT_TIME_ENABLE`
in the board conf file.

### Mode A — Manual capture (default, `CONFIG_ZTRACER_BOOT_TIME_ENABLE=n`)

Tracing is disabled at boot so the buffer stays empty until you are ready.

```
uart:~$ trace_status
```

Expected after a fresh boot:

```
trace_status:
  state       = DISABLED
  used        = 0 / 524288 bytes (0%)
  buffer full = no
  started     = not yet
```

Start tracing:

```
uart:~$ trace_start          # runs until buffer is full (~2.7 s at full event rate)
uart:~$ trace_start 5        # stops after 5 s or when full, whichever comes first
```

When the buffer fills, the probe prints `zTracer: buffer full, tracing disabled` and stops.

Stop early:

```
uart:~$ trace_stop
```

Check status when full:

```
trace_status:
  state       = DISABLED
  used        = 524258 / 524288 bytes (99%)
  buffer full = YES
  started     = yes (once this boot)
```

### Mode B — Boot-time capture (`CONFIG_ZTRACER_BOOT_TIME_ENABLE=y`)

Set `CONFIG_ZTRACER_BOOT_TIME_ENABLE=y` in `config/prj_balsam_apss_board.conf`
(or the 32-bit variant), rebuild, and flash. The boot console will print:

```
zTracer: boot-time capture enabled — tracing from boot
```

Tracing starts immediately at APPLICATION/0 and the buffer fills in ~2.7 s at
full event rate. `trace_start` / `trace_stop` still work normally.
`trace_status` will show `started = yes` from the first prompt.

## Save the trace to a file (recommended)

`trace_save` writes the raw CTF binary directly to the file system. This is
the recommended way to retrieve a trace because:
- It completes in under a second (versus 5+ minutes for `dump_traces` at 115200 baud).
- The file survives a reboot, so a crash during retrieval doesn't lose the capture.
- No hexdump parsing is needed on the host.

```
uart:~$ trace_save                            # saves to /data:/ztrace/ztrace.bin
uart:~$ trace_save /data:/ztrace/run2.bin     # saves to a custom path
```

Expected output:

```
trace_save: writing 524258 bytes to /data:/ztrace/ztrace.bin ...
trace_save: saved 524258 bytes to /data:/ztrace/ztrace.bin in 312 ms
trace_save: saved metadata (41234 bytes) to /data:/ztrace/metadata
Pull the ztrace/ from filesystem to host.
```

If the target directory does not exist, `trace_save` creates it automatically.
Both files are overwritten if they already exist.

`trace_save` also writes the matching CTF TSDL metadata (embedded in the
firmware image at build time) as `metadata` alongside the trace binary, so
the retrieved pair is immediately usable on the host with no dependency on
a checked-out Zephyr source tree.

The default save path is set by `CONFIG_ZTRACER_SAVE_PATH` (default:
`/data:/ztrace/ztrace.bin`).

## Retrieve the trace file via QDL (eMMC read)

`trace_save` writes the file to eMMC, which survives a reboot. Use QDL to
read the userdata partition directly.

**Prerequisites:** QDL 2.8 or later, and the Firehose programmer from the meta build.

QDL itself is available at `\\hu-amanyada-hyd\workspace\amanyada\qdl-share`.
Extract it, open a command prompt in the extracted folder, and run the
`qdl.exe` command shown in Step 3 below.

**Step 1 — Run `trace_save` on the board:**
```
uart:~$ trace_save
```
`trace_save` saves to `/data:/ztrace/ztrace.bin` by default, and also writes
the matching `metadata` file into the same directory. If `/data:/ztrace/`
does not exist (e.g. on a freshly formatted `/data:`), `trace_save` creates
it automatically. You can also save to a custom path, e.g.
`trace_save /data:/ztrace/run2.bin`.

**Step 2 — Enter EDL mode** (board-specific; typically hold the EDL button while powering on, or use `fastboot oem edl`).

**Step 3 — Read the full userdata partition** (1 GB, ~16 s at 65 MB/s):
```powershell
qdl.exe "\\anusat\ProductSW\CACAO\Track2_MetaBuilds\Track2_BOOT_Builds\EnggBoot_newCopy\boot_images\boot\QcomPkg\SocPkg\Balsam\Bin\LAA\DEBUG\xbl_s_devprg_ns.melf" read "0/51642752+2097152" userdata.img --storage=emmc
```
- Sector 51642752 is the start of `/data:` on Balsam APSS.
- 2,097,152 sectors = 1 GB (confirmed from the FAT32 boot sector: `tot32=2097152`).
- **After the read completes, QDL resets the board and Zephyr boots normally.** This is expected. The read finishes before the reset, so `userdata.img` is complete.

**Step 4 — Extract the trace files.** Open `userdata.img` in 7-Zip (it reads
FAT32 images). Extract both `ztrace\ztrace.bin` and `ztrace\metadata` into a
local `ztrace/` folder on the host (adjust the path if you saved to a custom
location with `trace_save <path>`).

If ADB is enabled, pull both files individually instead — this avoids the
QDL and 7-Zip steps above entirely:
```
adb pull /data:/ztrace/ztrace.bin
adb pull /data:/ztrace/metadata
```
Place both retrieved files into a local `ztrace/` folder on the host before
proceeding to decoding/visualisation below.

## Decode and visualise the trace (ztracer_viewer)

Download the prebuilt `ztracer_viewer` executable for your OS from
`\\hu-amanyada-hyd\workspace\amanyada\cacao_common_share\executable`
(contains both `linux/` and `windows/` folders):
- Linux: `executable/linux/ztracer_viewer`
- Windows: `executable/windows/ztracer_viewer.exe`

No clone, no Python, no virtual environment, and no `babeltrace2` is needed
to run it — decoding (CTF TSDL → events) is pure Python, built into the
executable, and works identically on Windows and Linux. Point it directly
at the `ztrace/` folder you retrieved above (containing `ztrace.bin` +
`metadata`); it decodes and opens the viewer in one step:

```bash
# Linux
./ztracer_viewer ztrace/
```

```powershell
# Windows
.\ztracer_viewer.exe ztrace/
```

Copy `zephyr.elf` into the same `ztrace/` folder (optional, for call-stack
symbolication) and it is picked up automatically — e.g. copy it from the
build output, `wasp_proc/zephyr/build/apss_img/armv8/<variant>/zephyr/zephyr.elf`.
Re-running `ztracer_viewer ztrace/` is fast on subsequent launches: the
decoded `trace.txt` is cached in `ztrace/` and only re-decoded if
`ztrace.bin` changes.

## Supported targets

| Board | Backend |
|---|---|
| balsam APSS 64-bit (`balsam_apss_board`) | CTF + RAM buffer |
| balsam APSS 32-bit (`balsam_apss32_board`) | CTF + RAM buffer |
| QEMU Cortex-A53 SMP (`qemu_cortex_a53`) | CTF + UART |
