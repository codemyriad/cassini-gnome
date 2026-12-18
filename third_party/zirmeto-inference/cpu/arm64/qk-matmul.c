// Cohere Nano encoder on arm64 with ASIMDDP. Only the Q4_K and Q5_K matrix-matrix
// case is special. Single-token decode uses ggml's normal vector dot product.
#include "ggml-cpu.h"
#include "ggml-cpu/quants.h"
#include "ggml-cpu/simd-mappings.h"

// Pack four adjacent frames into ggml's existing Q8_K scratch.
// SDOT consumes four bytes from each frame. SMMLA consumes eight bytes
// from each of two frames, with two vectors covering all four frames.
typedef struct {
#ifdef ZIRMETO_I8MM_ONLY
    int64_t qs[QK_K / 2];
#else
    int32_t qs[QK_K];
#endif
    int16_t sums[32];
    float d[4];
} frames4;

_Static_assert(sizeof(frames4) <= 4 * sizeof(block_q8_K), "Q8_K scratch exceeded");

static void pack(frames4 * out, const block_q8_K in[4]) {
    int16x8x4_t sums;
    for (int f = 0; f < 4; ++f) {
        out->d[f] = in[f].d;
        sums.val[f] = vpaddq_s16(vld1q_s16(in[f].bsums), vld1q_s16(in[f].bsums + 8));
    }
    vst4q_s16(out->sums, sums);
    for (int k = 0; k < QK_K; k += 16) {
#ifdef ZIRMETO_I8MM_ONLY
        int64x2x4_t q;
        for (int f = 0; f < 4; ++f) {
            q.val[f] = vreinterpretq_s64_s8(vld1q_s8(in[f].qs + k));
        }
        vst4q_s64(out->qs + k / 2, q);
#else
        int32x4x4_t q;
        for (int f = 0; f < 4; ++f) {
            q.val[f] = vreinterpretq_s32_s8(vld1q_s8(in[f].qs + k));
        }
        vst4q_s32(out->qs + k, q);
#endif
    }
}

static inline int8x16_t weight_codes(bool q5, const void * weights, int idx, int g, int h) {
    const uint8_t * qs = q5 ? ((const block_q5_K *) weights)[idx].qs
                            : ((const block_q4_K *) weights)[idx].qs;
    const uint8x16_t packed = vld1q_u8(qs + 32 * (g / 2) + h);
    uint8x16_t w = g & 1 ? vshrq_n_u8(packed, 4) : vandq_u8(packed, vdupq_n_u8(15));
    if (q5) {
        const uint8x16_t hi = vld1q_u8(((const block_q5_K *) weights)[idx].qh + h);
        w = vorrq_u8(w, vandq_u8(vshlq_u8(hi, vdupq_n_s8(4 - g)), vdupq_n_u8(16)));
    }
    return vreinterpretq_s8_u8(w);
}

#ifndef ZIRMETO_I8MM_ONLY
static inline int32x4_t dot16(int32x4_t acc, const int8_t * frames, int8x16_t w) {
    acc = vdotq_laneq_s32(acc, vld1q_s8(frames), w, 0);
    acc = vdotq_laneq_s32(acc, vld1q_s8(frames + 16), w, 1);
    acc = vdotq_laneq_s32(acc, vld1q_s8(frames + 32), w, 2);
    return vdotq_laneq_s32(acc, vld1q_s8(frames + 48), w, 3);
}
#endif

// Decode all eight 6-bit scales and minima in parallel. The lower groups
// store the high two bits of the upper groups in the top of each byte.
typedef struct {
    uint8_t scales[8];
    uint8_t mins[8];
} group_params;

static inline group_params unpack(const uint8_t * src) {
    uint32_t raw[3];
    memcpy(raw, src, sizeof(raw));
    const uint32_t decoded[] = {
        raw[0] & 0x3f3f3f3f,
        (raw[2] & 0x0f0f0f0f) | ((raw[0] >> 2) & 0x30303030),
        raw[1] & 0x3f3f3f3f,
        ((raw[2] >> 4) & 0x0f0f0f0f) | ((raw[1] >> 2) & 0x30303030),
    };
    group_params result;
    memcpy(&result, decoded, sizeof(result));
    return result;
}

// Four weight rows by four frames. Reuse the activation loads across rows,
// and unpack each 32-weight scale, minimum and set of codes once per tile.
// The integer sums fit int32 even for Q5_K (256 * 31 * 128 * 63).
static inline __attribute__((always_inline)) void tile(
        bool q5, const void * restrict weights, const frames4 * restrict frames,
        int blocks, float * restrict dst, size_t stride) {
    float32x4_t acc[4] = {0};
    for (int b = 0; b < blocks; ++b) {
        int32x4_t dots[4] = {0};
        int32x4_t mins[4] = {0};
        const frames4 * y = frames + b;
        group_params params[4];
        for (int r = 0; r < 4; ++r) {
            const int idx = r * blocks + b;
            params[r] = unpack(q5 ? ((const block_q5_K *) weights)[idx].scales
                                  : ((const block_q4_K *) weights)[idx].scales);
        }
#pragma clang loop unroll_count(2)
        for (int g = 0; g < 8; ++g) {
            const int8_t * codes = (const int8_t *) y->qs + 128 * g;
            const int16x4_t sums = vld1_s16(y->sums + 4 * g);
#ifdef ZIRMETO_I8MM_ONLY
            // SMMLA multiplies two weight rows by a pair of frame columns.
            // Combine the low and high halves separately to recover one
            // accumulator per row in the same frame order as SDOT.
#pragma clang loop unroll(full)
            for (int r = 0; r < 4; r += 2) {
                int32x4_t p01 = vdupq_n_s32(0), p23 = vdupq_n_s32(0);
                for (int h = 0; h < 32; h += 16) {
                    int64x2_t pair[2];
                    for (int z = 0; z < 2; ++z) {
                        const int idx = (r + z) * blocks + b;
                        pair[z] = vreinterpretq_s64_s8(weight_codes(q5, weights, idx, g, h));
                    }
                    const int8x16_t lo = vreinterpretq_s8_s64(vzip1q_s64(pair[0], pair[1]));
                    const int8x16_t hi = vreinterpretq_s8_s64(vzip2q_s64(pair[0], pair[1]));
                    p01 = vmmlaq_s32(p01, lo, vld1q_s8(codes + 4 * h));
                    p23 = vmmlaq_s32(p23, lo, vld1q_s8(codes + 4 * h + 16));
                    p01 = vmmlaq_s32(p01, hi, vld1q_s8(codes + 4 * h + 32));
                    p23 = vmmlaq_s32(p23, hi, vld1q_s8(codes + 4 * h + 48));
                }
                const int32x4_t d0 = vcombine_s32(vget_low_s32(p01), vget_low_s32(p23));
                const int32x4_t d1 = vcombine_s32(vget_high_s32(p01), vget_high_s32(p23));
                mins[r] = vmlal_n_s16(mins[r], sums, params[r].mins[g]);
                mins[r + 1] = vmlal_n_s16(mins[r + 1], sums, params[r + 1].mins[g]);
                dots[r] = vmlaq_n_s32(dots[r], d0, params[r].scales[g]);
                dots[r + 1] = vmlaq_n_s32(dots[r + 1], d1, params[r + 1].scales[g]);
            }
#else
#pragma clang loop unroll(full)
            for (int r = 0; r < 4; ++r) {
                const int idx = r * blocks + b;
                mins[r] = vmlal_n_s16(mins[r], sums, params[r].mins[g]);
                int32x4_t dot = vdupq_n_s32(0);
                for (int h = 0; h < 32; h += 16) {
                    dot = dot16(dot, codes + 4 * h, weight_codes(q5, weights, idx, g, h));
                }
                dots[r] = vmlaq_n_s32(dots[r], dot, params[r].scales[g]);
            }
#endif
        }
        const float32x4_t dy = vld1q_f32(y->d);
        for (int r = 0; r < 4; ++r) {
            const int idx = r * blocks + b;
            const ggml_half d = q5 ? ((const block_q5_K *) weights)[idx].d : ((const block_q4_K *) weights)[idx].d;
            const ggml_half m = q5 ? ((const block_q5_K *) weights)[idx].dmin : ((const block_q4_K *) weights)[idx].dmin;
            const float32x4_t scale = vmulq_n_f32(dy, GGML_CPU_FP16_TO_FP32(d));
            const float32x4_t min = vmulq_n_f32(dy, -GGML_CPU_FP16_TO_FP32(m));
            // Preserve the two different accumulation orders in ggml's ARM kernels.
            if (q5) {
                const float32x4_t offset = vmulq_f32(min, vcvtq_f32_s32(mins[r]));
                acc[r] = vaddq_f32(acc[r], vfmaq_f32(offset, scale, vcvtq_f32_s32(dots[r])));
            } else {
                acc[r] = vfmaq_f32(acc[r], min, vcvtq_f32_s32(mins[r]));
                acc[r] = vfmaq_f32(acc[r], scale, vcvtq_f32_s32(dots[r]));
            }
        }
    }
    const float32x4x2_t a = vtrnq_f32(acc[0], acc[1]);
    const float32x4x2_t b = vtrnq_f32(acc[2], acc[3]);
    vst1q_f32(dst,              vcombine_f32(vget_low_f32(a.val[0]),  vget_low_f32(b.val[0])));
    vst1q_f32(dst + stride,     vcombine_f32(vget_low_f32(a.val[1]),  vget_low_f32(b.val[1])));
    vst1q_f32(dst + 2 * stride, vcombine_f32(vget_high_f32(a.val[0]), vget_high_f32(b.val[0])));
    vst1q_f32(dst + 3 * stride, vcombine_f32(vget_high_f32(a.val[1]), vget_high_f32(b.val[1])));
}

bool zirmeto_qk_matmul(const struct ggml_compute_params * params, struct ggml_tensor * dst) {
    const struct ggml_tensor * x = dst->src[0];
    const struct ggml_tensor * y = dst->src[1];
    const int64_t k = x->ne[0], rows = x->ne[1], frames = y->ne[1];
    if (params->use_ref || (x->type != GGML_TYPE_Q4_K && x->type != GGML_TYPE_Q5_K) ||
        y->type != GGML_TYPE_F32 || dst->type != GGML_TYPE_F32 ||
        !ggml_is_matrix(x) || !ggml_is_matrix(y) || !ggml_is_matrix(dst) ||
        !ggml_is_contiguous(x) || !ggml_is_contiguous(dst) || y->nb[0] != sizeof(float) ||
        k != y->ne[0] || rows != dst->ne[0] || frames != dst->ne[1] ||
        k <= 0 || k > 8192 || k % QK_K || rows < 32 || rows > 65536 || rows % 32 ||
        frames < 4 || frames > 4096 || !params->wdata ||
        (uintptr_t) params->wdata % _Alignof(frames4) ||
        params->wsize < (size_t) (k / QK_K * frames) * sizeof(block_q8_K)) {
        return false;
    }

    const int blocks = k / QK_K;
    const int groups = frames / 4;
    const int tail = frames % 4;
    frames4 * packed = params->wdata;
    block_q8_K * extra = (block_q8_K *) (packed + blocks * groups);
    const ggml_from_float_t quantize = ggml_get_type_traits_cpu(GGML_TYPE_Q8_K)->from_float;
    for (int i = params->ith; i < groups * blocks; i += params->nth) {
        block_q8_K buffer[4];
        for (int f = 0; f < 4; ++f) {
            const char * frame = (const char *) y->data + (4 * (i / blocks) + f) * y->nb[1];
            quantize((const float *) frame + (i % blocks) * QK_K, buffer + f, QK_K);
        }
        pack(packed + i, buffer);
    }
    for (int f = params->ith; f < tail; f += params->nth) {
        const char * frame = (const char *) y->data + (4 * groups + f) * y->nb[1];
        quantize((const float *) frame, extra + blocks * f, k);
    }
    if (params->ith == 0) ggml_threadpool_chunk_set(params->threadpool, params->nth);
    ggml_barrier(params->threadpool);

    const ggml_vec_dot_t single = ggml_get_type_traits_cpu(x->type)->vec_dot;
    // Keep four rows of weights hot while walking up to sixteen frames.
    // A group of trailing 1-3 frames is an independent job for the vector kernel.
    const int stripes = (groups + 3) / 4;
    const int chunks = (rows / 32) * (stripes + (tail != 0));
    for (int i = params->ith; i < chunks; i = ggml_threadpool_chunk_add(params->threadpool, 1)) {
        const int stripe = i / (rows / 32);
        const int begin = stripe == stripes ? groups : 4 * stripe;
        const int end = begin + 4 < groups ? begin + 4 : groups;
        const int row = i % (rows / 32) * 32;
        float * out = (float *) dst->data + row;
        const char * w = (const char *) x->data + row * x->nb[1];
        if (stripe == stripes) {
            for (int f = 0; f < tail; ++f) {
                for (int r = 0; r < 32; ++r) {
                    single(k, out + rows * (4 * groups + f) + r, 0, w + r * x->nb[1], 0, extra + blocks * f, 0, 1);
                }
            }
        } else {
            for (int r = 0; r < 32; r += 4) {
                const void * input = w + r * x->nb[1];
                for (int group = begin; group < end; ++group) {
                    const frames4 * data = packed + group * blocks;
                    float * result = out + group * 4 * rows + r;
                    if (x->type == GGML_TYPE_Q4_K) tile(false, input, data, blocks, result, rows);
                    else tile(true, input, data, blocks, result, rows);
                }
            }
        }
    }
    return true;
}
