// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_metadata.h
 * @brief Accessor API for the embedded CTF TSDL metadata blob.
 *
 * The blob is generated at build time by gen_metadata_blob.py into the
 * generated header "ztracer_metadata_blob.h", which defines:
 *
 *     static const char         ztracer_metadata_blob[];
 *     static const unsigned int ztracer_metadata_blob_len;
 *
 * This header wraps that generated content behind a stable API so callers
 * do not need to know the generated symbol names directly.
 */

#ifndef ZTRACER_METADATA_H
#define ZTRACER_METADATA_H

#include "ztracer_metadata_blob.h"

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
 * @brief Get the size of the embedded CTF metadata blob.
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