/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * ztracer_metadata.h — accessor for the embedded CTF TSDL metadata blob.
 *
 * The blob itself is generated at build time by gen_metadata_blob.py (see
 * src/CMakeLists.txt) from wasp_proc/zephyr/subsys/tracing/ctf/tsdl/metadata
 * into the generated header "ztracer_metadata_blob.h", which defines:
 *
 *     static const char         ztracer_metadata_blob[];
 *     static const unsigned int ztracer_metadata_blob_len;
 *
 * This header wraps that generated content behind a small, stable API so
 * callers (ztracer_shell_dump.c) do not need to know the generated symbol
 * names directly.
 */

#ifndef ZTRACER_METADATA_H
#define ZTRACER_METADATA_H

#include "ztracer_metadata_blob.h"   /* generated at build time */

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Get a pointer to the embedded CTF metadata blob.
 * @return Pointer to the first byte of the blob.
 */
static inline const char *ztracer_metadata_data(void)
{
	return ztracer_metadata_blob;
}

/**
 * @brief Get the size in bytes of the embedded CTF metadata blob.
 *
 * This is the exact size of the original TSDL metadata file (does not
 * include the C string literal's implicit NUL terminator).
 *
 * @return Size of the original TSDL metadata file, in bytes.
 */
static inline unsigned int ztracer_metadata_size(void)
{
	return ztracer_metadata_blob_len;
}

#ifdef __cplusplus
}
#endif

#endif /* ZTRACER_METADATA_H */