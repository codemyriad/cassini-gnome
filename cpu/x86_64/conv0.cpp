#include "../conv0.h"
#include <cmath>

// Cohere's single-channel 3x3 pre-encoder. Each row of cols is one tap for
// all output positions. Vectorize over positions, keeping tinyBLAS<8>'s
// tail FMA and horizontal reduction order within each dot product. Fuse the
// bias and the optional padding mask to avoid two large temporary tensors.
extern "C" void zi_conv0(ggml_tensor * dst, int ith, int nth, void *) {
    const auto * cols    = static_cast<const float *>(dst->src[0]->data);
    const auto * weights = static_cast<const float *>(dst->src[1]->data);
    const auto * bias    = static_cast<const float *>(dst->src[2]->data);
    const int64_t n      = dst->ne[0] * dst->ne[1];
    int64_t valid = dst->ne[1];
    if (dst->src[3]) {
        const auto * mask = static_cast<const float *>(dst->src[3]->data);
        while (valid && mask[valid - 1] == 0.0f) {
            --valid;
        }
    }
    for (int64_t ch = ith * dst->ne[2] / nth; ch < (ith + 1) * dst->ne[2] / nth; ++ch) {
        const float * w = weights + 9 * ch;
        const float b = bias[ch];
        float * GGML_RESTRICT out = static_cast<float *>(dst->data) + n * ch;
        for (int64_t j = 0; j < n; ++j) {
            // tinyBLAS initializes all eight lanes to +0 before the first
            // FMA. Plain multiplication can leave -0 in an all-zero column.
            const auto tap = [&](int k) { return std::fma(cols[k*n+j], w[k], 0.0f); };
            const float p0 = std::fma(cols[8*n+j], w[8], tap(0));
            const float a0 = tap(4) + p0;
            const float a1 = tap(5) + tap(1);
            const float a2 = tap(6) + tap(2);
            const float a3 = tap(7) + tap(3);
            out[j] = ((a0 + a2) + (a1 + a3)) + b;
        }
        // Preserve the sign of masked zeroes, just like ggml_mul.
        for (int64_t j = valid * dst->ne[0]; j < n; ++j) {
            out[j] *= 0.0f;
        }
    }
}
