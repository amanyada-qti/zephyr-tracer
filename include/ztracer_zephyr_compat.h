// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_zephyr_compat.h
 * @brief Zephyr v4.4 Clang compatibility shim.
 *
 * Force-included into every zTracer translation unit when
 * CONFIG_TRACING_CTF=y. Zephyr's tracing_ctf.h references
 * `struct zvfs_pollfd` before it is declared, which Clang flags as an
 * error under -Werror. The forward declaration below resolves this with
 * no effect on the compiled code's ABI.
 */

#ifndef ZTRACER_ZEPHYR_COMPAT_H
#define ZTRACER_ZEPHYR_COMPAT_H

struct zvfs_pollfd;

#endif /* ZTRACER_ZEPHYR_COMPAT_H */