// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file test_ztracer_metadata.c
 * @brief Ztest suite for the embedded CTF TSDL metadata blob accessors.
 *
 * The blob is generated at build time from the Zephyr tree's TSDL
 * metadata file, so these tests validate the accessor contract and
 * basic TSDL framing rather than any specific byte-for-byte content.
 */

#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/ztest.h>

#include "ztracer_metadata.h"

ZTEST(ztracer_metadata_suite, test_metadata_pointer_is_not_null)
{
	const char *data = ztracer_metadata_data();

	zassert_not_null(data, "ztracer_metadata_data() must not return NULL");
}

ZTEST(ztracer_metadata_suite, test_metadata_size_is_nonzero)
{
	unsigned int size = ztracer_metadata_size();

	zassert_true(size > 0U,
		     "ztracer_metadata_size() must be > 0, got %u", size);
}

ZTEST(ztracer_metadata_suite, test_metadata_is_readable_text)
{
	const char *data = ztracer_metadata_data();
	unsigned int size = ztracer_metadata_size();

	/* The TSDL metadata is a text format (trace stream description
	 * language); sanity-check that the first bytes are printable
	 * ASCII/whitespace rather than binary garbage, without hard-coding
	 * the exact TSDL header string (which can change across Zephyr
	 * versions).
	 */
	zassert_true(size >= 4U,
		     "metadata blob unexpectedly small (%u bytes)", size);

	bool looks_textual = true;

	for (unsigned int i = 0U; i < MIN(size, 64U); i++) {
		unsigned char c = (unsigned char)data[i];

		if (c != '\n' && c != '\r' && c != '\t' &&
		    (c < 0x20 || c > 0x7E)) {
			looks_textual = false;
			break;
		}
	}

	zassert_true(looks_textual,
		     "metadata blob does not look like printable TSDL text");
}

ZTEST(ztracer_metadata_suite, test_metadata_accessors_are_stable)
{
	/* Calling the accessors multiple times must yield identical
	 * pointer/size, since the blob is a static const array. */
	const char *d1 = ztracer_metadata_data();
	const char *d2 = ztracer_metadata_data();
	unsigned int s1 = ztracer_metadata_size();
	unsigned int s2 = ztracer_metadata_size();

	zassert_equal_ptr(d1, d2,
			   "ztracer_metadata_data() must be stable across calls");
	zassert_equal(s1, s2,
		      "ztracer_metadata_size() must be stable across calls");
}

ZTEST_SUITE(ztracer_metadata_suite, NULL, NULL, NULL, NULL, NULL);