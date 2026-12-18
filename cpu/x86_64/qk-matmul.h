// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

// Included by ggml's tiled driver in the AVX2 + FMA modules.
// Q4_K and Q5_K share an unsigned weight code and a scale/minimum per 32 values.
#include "tiled/tiled-kernel.h"
#include <immintrin.h>

namespace zirmeto {

static_assert(TILED_MICRO == 16 && TILED_TILE_K == 256, "unsupported ggml tile");
static_assert(alignof(tiled_tile_src1) >= 32, "unaligned activation tile");

// A 16-frame band contains num_k consecutive slabs. Within one slab transpose
// each set of 32 values into four slices of eight bytes. The four vectors per
// slice hold frames (0,1,4,5), (2,3,6,7), (8,9,12,13), (10,11,14,15).
// This lets a single lane-local horizontal add restore the frame order.
static inline void pack_q8(const block_q8_K * const * rows, int n_rows, tiled_tile_src1 * tile,
                           int kblk, int num_k) {
    alignas(32) static const block_q8_K zero = {};
    const int stride = num_k == 1 ? TILED_TILE_ROWS : TILED_MICRO;
    for (int slab = 0; slab < num_k; ++slab) {
        for (int r = 0; r < n_rows; r += 16) {
            const int8_t * codes[16];
            for (int t = 0; t < 16; ++t) {
                const auto & x = r + t < n_rows ? rows[r + t][kblk + slab] : zero;
                codes[t] = x.qs;
                tile->d[slab * 16 + r + t] = x.d;
                // Combine adjacent 16-value sums once per frame. Each lane
                // holds two signed 16-bit sums for the minimum correction.
                for (int s = 0; s < 16; s += 4) {
                    const uint16_t lo = x.bsums[s] + x.bsums[s + 1];
                    const int32_t hi = x.bsums[s + 2] + x.bsums[s + 3];
                    tile->bsums[(slab * 16 + s / 4) * stride + r + t] = hi * 65536 + lo;
                }
            }

            auto * dst = reinterpret_cast<__m256i *>(tile->q + (r * num_k + slab * 16) * 256);
            for (int group = 0; group < 4; ++group) {
                const int base = 2 * (group % 2) + 8 * (group / 2);
                for (int s = 0; s < 8; ++s) {
                    auto load = [&](int t) {
                        return _mm256_loadu_si256(reinterpret_cast<const __m256i *>(codes[base + t] + 32 * s));
                    };
                    const auto a = load(0), b = load(1), c = load(4), d = load(5);
                    const auto ab0 = _mm256_unpacklo_epi64(a, b), ab1 = _mm256_unpackhi_epi64(a, b);
                    const auto cd0 = _mm256_unpacklo_epi64(c, d), cd1 = _mm256_unpackhi_epi64(c, d);
                    auto * out = dst + s * 16 + group;
                    out[0]  = _mm256_permute2x128_si256(ab0, cd0, 0x20);
                    out[4]  = _mm256_permute2x128_si256(ab1, cd1, 0x20);
                    out[8]  = _mm256_permute2x128_si256(ab0, cd0, 0x31);
                    out[12] = _mm256_permute2x128_si256(ab1, cd1, 0x31);
                }
            }
        }
    }
}

static inline void mul_qk(const tiled_tile_src0 & weights, const tiled_tile_src1 & frames,
                          int i0, int j0, int num_k, int slab, float * buf, int buf_stride, int n_rows) {
    const auto * a = reinterpret_cast<const __m256i *>(frames.q + (j0 * num_k + slab * 16) * 256);
    const int stride = num_k == 1 ? TILED_TILE_ROWS : TILED_MICRO;
    // The weight unpacker only initializes real rows, including at a ragged edge.
    const int end = i0 + 16 < n_rows ? i0 + 16 : n_rows;
    for (int i = i0; i < end; ++i) {
        const int block = i * num_k + slab;
        const auto * scales = weights.scales + block * 8;
        const auto * mins = weights.mins + block * 8;
        __m256i dots[4] = {};
#pragma GCC unroll 2
        for (int s = 0; s < 8; ++s) {
            const auto scale = _mm256_set1_epi16(scales[s]);
            const auto * w = weights.q + block * 256 + s * 32;
            const auto w0 = _mm256_broadcastq_epi64(_mm_loadu_si64(w));
            const auto w1 = _mm256_broadcastq_epi64(_mm_loadu_si64(w + 8));
            const auto w2 = _mm256_broadcastq_epi64(_mm_loadu_si64(w + 16));
            const auto w3 = _mm256_broadcastq_epi64(_mm_loadu_si64(w + 24));
            // Each signed 16-bit lane sums eight products at most.
            // Even the Q5_K extreme fits, since 8 * 31 * 128 = 31744.
            for (int t = 0; t < 4; ++t) {
                const auto * x = a + s * 16 + t;
                const auto lo = _mm256_add_epi16(_mm256_maddubs_epi16(w0, x[0]), _mm256_maddubs_epi16(w1, x[4]));
                const auto hi = _mm256_add_epi16(_mm256_maddubs_epi16(w2, x[8]), _mm256_maddubs_epi16(w3, x[12]));
                dots[t] = _mm256_add_epi32(dots[t], _mm256_madd_epi16(_mm256_add_epi16(lo, hi), scale));
            }
        }

        for (int g = 0; g < 16; g += 8) {
            const auto dot = _mm256_hadd_epi32(dots[g / 4], dots[g / 4 + 1]);
            auto correction = _mm256_setzero_si256();
            for (int s = 0; s < 8; s += 2) {
                const auto * sums = frames.bsums + (slab * 16 + s / 2) * stride + j0 + g;
                const auto pair = _mm256_set1_epi32(mins[s] | (uint32_t(mins[s + 1]) << 16));
                correction = _mm256_add_epi32(correction,
                        _mm256_madd_epi16(_mm256_load_si256(reinterpret_cast<const __m256i *>(sums)), pair));
            }
            // Keep ggml's AVX2 floating-point operation order, including both FMAs.
            const auto d = _mm256_set1_ps(weights.d[slab * 16 + i]);
            const auto dmin = _mm256_set1_ps(weights.dmin[slab * 16 + i]);
            const auto value = _mm256_fnmadd_ps(dmin, _mm256_cvtepi32_ps(correction),
                                                  _mm256_mul_ps(d, _mm256_cvtepi32_ps(dot)));
            const auto gain = _mm256_load_ps(frames.d + slab * 16 + j0 + g);
            auto * out = buf + i * buf_stride + j0 + g;
            _mm256_storeu_ps(out, _mm256_fmadd_ps(value, gain, _mm256_loadu_ps(out)));
        }
    }
}

} // namespace zirmeto
