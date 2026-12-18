// Cohere v2's first 3x3 convolution. The encoder provides nine transposed
// im2col planes, 64 positions per time step and a multiple of four channels.
#include "../conv0.h"
#include <arm_neon.h>

void zi_conv0(struct ggml_tensor *dst, int ith, int nth, void *userdata) {
#pragma clang fp contract(off)
    (void)userdata;
    const float *cols = dst->src[0]->data;
    const float *weights = dst->src[1]->data;
    const float *bias = dst->src[2]->data;
    const int64_t n = dst->ne[0] * dst->ne[1];
    const int64_t groups = dst->ne[2] / 4;
    int64_t valid = dst->ne[1];
    if (dst->src[3]) {
        const float *mask = dst->src[3]->data;
        while (valid && mask[valid - 1] == 0.0f) --valid;
    }
    const int64_t pad = valid * dst->ne[0];
    // Reuse a window of 18 KiB of input planes across the channels.
    for (int64_t start = 0; start < n; start += 512) {
        const int64_t end = start + 512 < n ? start + 512 : n;
        for (int64_t g = ith * groups / nth; g < (ith + 1) * groups / nth; ++g) {
            const float *w = weights + 9 * (4 * g);
            float *restrict out = (float *)dst->data + n * (4 * g);
            float32x4_t taps[4][2];
            for (int c = 0; c < 4; ++c) {
                taps[c][0] = vld1q_f32(w + 9 * c);
                taps[c][1] = vld1q_f32(w + 9 * c + 4);
            }
            for (int64_t j = start; j < end; j += 8) {
                // NDK r28's ggml_vec_dot_f32(k=9) sums eight rounded products
                // in order, then uses a fused multiply-add for the scalar tail.
                float32x4_t acc[4][2] = {0};
#pragma clang loop unroll(full)
                for (int k = 0; k < 9; ++k) {
                    for (int half = 0; half < 2; ++half) {
                        const float32x4_t x = vld1q_f32(cols + k * n + j + half * 4);
                        for (int c = 0; c < 4; ++c) {
                            if (k == 8) {
                                acc[c][half] = vfmaq_n_f32(acc[c][half], x, w[c * 9 + k]);
                            } else {
                                const float a = taps[c][k / 4][k % 4];
                                acc[c][half] = vaddq_f32(acc[c][half], vmulq_n_f32(x, a));
                            }
                        }
                    }
                }
                for (int c = 0; c < 4; ++c) {
                    const float32x4_t b = vdupq_n_f32(bias[4 * g + c]);
                    for (int half = 0; half < 2; ++half) {
                        vst1q_f32(out + c * n + j + half * 4, vaddq_f32(acc[c][half], b));
                    }
                }
            }
            // Keep the sign of masked zeroes, exactly as ggml_mul does.
            for (int c = 0; c < 4; ++c) {
                for (int64_t j = pad < start ? start : pad; j < end; j += 4) {
                    float *p = out + c * n + j;
                    vst1q_f32(p, vmulq_n_f32(vld1q_f32(p), 0.0f));
                }
            }
        }
    }
}
