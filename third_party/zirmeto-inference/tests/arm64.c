// Compare the actual ggml dispatch table and the portable NEON kernels, without model weights.
#include "../cpu/conv0.h"
#include "ggml-cpu.h"
#include "ggml-cpu/quants.h"
#include <asm/hwcap.h>
#include <stdio.h>
#include <string.h>
#include <sys/auxv.h>

extern __typeof__(ggml_vec_dot_q4_K_q8_K) zirmeto_q4_K_dotprod;
extern __typeof__(ggml_vec_dot_q5_K_q8_K) zirmeto_q5_K_dotprod;

static uint32_t state = 0x13579bdf;
static float sample(void) {
    state = state * 1664525u + 1013904223u;
    return (float)(state >> 8) * 0x1p-23f - 1.0f;
}

static int check(enum ggml_type type, ggml_vec_dot_t baseline, ggml_vec_dot_t accelerated, int dotprod) {
    const ggml_vec_dot_t selected = ggml_get_type_traits_cpu(type)->vec_dot;
    if (selected != (dotprod ? accelerated : baseline)) {
        fprintf(stderr, "Incorrect dispatch for %s\n", ggml_type_name(type));
        return 1;
    }
    const int widths[] = {256, 768, 1024, 2304, 3072};
    float x[3072], y[3072];
    block_q8_K activations[12];
    union {
        block_q4_K q4[12];
        block_q5_K q5[12];
    } weights;
    for (int round = 0; round < 100; ++round) {
        const int n = widths[round % 5];
        for (int i = 0; i < n; ++i) {
            x[i] = round < 5 ? 0.0f : sample();
            y[i] = round < 10 ? (i & 1 ? -1.0f : 1.0f) : sample();
        }
        ggml_get_type_traits(type)->from_float_ref(x, &weights, n);
        ggml_get_type_traits_cpu(GGML_TYPE_Q8_K)->from_float(y, activations, n);
        float reference, actual;
        baseline(n, &reference, 0, &weights, 0, activations, 0, 1);
        selected(n, &actual, 0, &weights, 0, activations, 0, 1);
        if (memcmp(&reference, &actual, sizeof(float))) {
            fprintf(stderr, "%s width %d case %d: %a != %a\n", ggml_type_name(type), n, round, reference, actual);
            return 1;
        }
    }
    return 0;
}

// Exercise the real graph scheduler, scratch allocation, packed frames, and
// 1-3 leftover frames. The oracle uses the original portable vector dot.
static int matrix(enum ggml_type type, ggml_vec_dot_t baseline, int k, int rows, int frames, int threads) {
    struct ggml_context * ctx = ggml_init((struct ggml_init_params) {.mem_size = 8 * 1024 * 1024});
    struct ggml_tensor * x = ggml_new_tensor_2d(ctx, type, k, rows);
    struct ggml_tensor * storage = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, k + (frames % 2) * 8, frames);
    struct ggml_tensor * y = ggml_view_2d(ctx, storage, k, frames, storage->nb[1], 0);
    struct ggml_tensor * product = ggml_mul_mat(ctx, x, y);
    struct ggml_cgraph * graph = ggml_new_graph(ctx);
    ggml_build_forward_expand(graph, product);
    float data[3072];
    for (int r = 0; r < rows; ++r) {
        for (int i = 0; i < k; ++i) data[i] = r == 0 ? 0.0f : sample();
        ggml_get_type_traits(type)->from_float_ref(data, (char *) x->data + r * x->nb[1], k);
    }
    for (int f = 0; f < frames; ++f) {
        float * frame = (float *) ((char *) y->data + f * y->nb[1]);
        for (int i = 0; i < k; ++i) frame[i] = f == 0 ? 0.0f : f == 1 ? -1.0f : sample();
    }
    if (ggml_graph_compute_with_ctx(ctx, graph, threads) != GGML_STATUS_SUCCESS) return 1;
    for (int f = 0; f < frames; ++f) {
        block_q8_K q8[12];
        const float * frame = (const float *) ((const char *) y->data + f * y->nb[1]);
        ggml_get_type_traits_cpu(GGML_TYPE_Q8_K)->from_float(frame, q8, k);
        for (int r = 0; r < rows; ++r) {
            float expected;
            baseline(k, &expected, 0, (char *) x->data + r * x->nb[1], 0, q8, 0, 1);
            const float actual = ((float *) product->data)[f * rows + r];
            if (memcmp(&actual, &expected, sizeof(float))) {
                fprintf(stderr, "%s %dx%dx%d [%d,%d] got %a, expected %a\n",
                        ggml_type_name(type), rows, k, frames, r, f, actual, expected);
                return 1;
            }
        }
    }
    ggml_free(ctx);
    return 0;
}



static int convolution(void) {
    enum { width = 64, height = 37, channels = 256, n = width * height };
    struct ggml_context *ctx = ggml_init((struct ggml_init_params){.mem_size = 16 * 1024 * 1024});
    struct ggml_tensor *cols = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 9, n);
    struct ggml_tensor *weights = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 9, channels);
    struct ggml_tensor *bias = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, channels);
    struct ggml_tensor *mask = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, height);
    for (int i = 0; i < 9 * n; ++i) ((float *)cols->data)[i] = sample();
    for (int i = 0; i < 9 * channels; ++i) ((float *)weights->data)[i] = sample();
    for (int i = 0; i < channels; ++i) ((float *)bias->data)[i] = sample();
    // Signed zero in every product of one column checks the +0 accumulator.
    for (int i = 0; i < 9; ++i) {
        ((float *)cols->data)[i] = -0.0f;
        ((float *)weights->data)[i] = 1.0f;
    }
    ((float *)bias->data)[0] = -0.0f;
    for (int i = 0; i < height; ++i) ((float *)mask->data)[i] = i < height - 3;
    struct ggml_tensor *ref = ggml_mul_mat(ctx, cols, weights);
    struct ggml_tensor *args[] = { ggml_cont(ctx, ggml_transpose(ctx, cols)), weights, bias, mask };
    for (int masked = 0; masked <= 1; ++masked) {
        struct ggml_tensor *result = ggml_custom_4d(ctx, GGML_TYPE_F32, width, height, channels, 1, args,
                                                    3 + masked, zi_conv0, GGML_N_TASKS_MAX, NULL);
        struct ggml_cgraph *graph = ggml_new_graph(ctx);
        ggml_build_forward_expand(graph, ref);
        ggml_build_forward_expand(graph, result);
        if (ggml_graph_compute_with_ctx(ctx, graph, masked ? 3 : 1) != GGML_STATUS_SUCCESS) return 1;
        for (int i = 0; i < n * channels; ++i) {
            float expected = ((float *)ref->data)[i] + ((float *)bias->data)[i / n];
            if (masked) expected *= ((float *)mask->data)[i % n / width];
            const float actual = ((float *)result->data)[i];
            if (memcmp(&actual, &expected, sizeof(float))) {
                fprintf(stderr, "conv0 mask=%d at %d got %a, expected %a\n", masked, i, actual, expected);
                return 1;
            }
        }
    }
    ggml_free(ctx);
    return 0;
}

int main(void) {
    ggml_cpu_init();
    const int dotprod = (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) != 0;
    if (check(GGML_TYPE_Q4_K, ggml_vec_dot_q4_K_q8_K, zirmeto_q4_K_dotprod, dotprod) ||
        check(GGML_TYPE_Q5_K, ggml_vec_dot_q5_K_q8_K, zirmeto_q5_K_dotprod, dotprod) ||
        ggml_get_type_traits_cpu(GGML_TYPE_Q8_0)->vec_dot != ggml_vec_dot_q8_0_q8_0) {
        return 1;
    }
    const int widths[] = {256, 768, 1024, 2304, 3072};
    const int frames[] = {1, 3, 4, 5, 6, 7, 8, 11, 16, 29, 48, 73};
    for (int i = 0; i < 12; ++i) {
        const int rows = i == 1 ? 17 : 32 * (1 + i % 3);
        if (matrix(GGML_TYPE_Q4_K, ggml_vec_dot_q4_K_q8_K, widths[i % 5], rows, frames[i], 1 + i % 4) ||
            matrix(GGML_TYPE_Q5_K, ggml_vec_dot_q5_K_q8_K, widths[i % 5], rows, frames[i], 1 + i % 4)) return 1;
    }
    if (convolution()) return 1;
    printf("Exact conv0, 200 exact dot products and 24 matrices with %s dispatch\n", dotprod ? "ASIMDDP" : "baseline");
    return 0;
}
