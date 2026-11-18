/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * ztracer_zephyr_compat.h — Zephyr version-compatibility shim
 *
 * Force-included into every C/C++ TU via -include in CMakeLists.txt
 * when CONFIG_TRACING_CTF=y.
 *
 * Zephyr v4.4: tracing_ctf.h uses 'struct zvfs_pollfd' in two prototypes
 * without a prior declaration. Clang reports -Wvisibility; WASP adds -Werror,
 * making it fatal. The forward declaration below fixes this with no ABI effect.
 *
 * Remove once core-zephyr fixes tracing_ctf.h.
 */

#ifndef ZTRACER_ZEPHYR_COMPAT_H
#define ZTRACER_ZEPHYR_COMPAT_H

struct zvfs_pollfd;

#endif /* ZTRACER_ZEPHYR_COMPAT_H */