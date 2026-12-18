// Compare the actual ggml dispatch table and the portable NEON kernels, without model weights.
#include "ggml-cpu.h"
#include "ggml-cpu/quants.h"
#include <stdio.h>
#include <string.h>
#ifdef __APPLE__
#include <sys/types.h>
#include <sys/sysctl.h>
#else
#include <asm/hwcap.h>
#include <sys/auxv.h>
#endif

extern int zi_qk_calls;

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



static int convolution(int t, int channels, int masked, int threads) {
    ggml_backend_reg_t reg = ggml_backend_cpu_reg();
    ggml_custom_op_t kernel = (ggml_custom_op_t)ggml_backend_reg_get_proc_address(reg, "zirmeto_conv0");
    if (!kernel) {
        fprintf(stderr, "CPU convolution not registered\n");
        return 1;
    }
    const int width = 64, height = (t + 1) / 2, n = width * height;
    struct ggml_context *ctx = ggml_init((struct ggml_init_params){.mem_size = 24 * 1024 * 1024});
    struct ggml_tensor *mel = ggml_new_tensor_4d(ctx, GGML_TYPE_F32, 128, t, 1, 1);
    struct ggml_tensor *weights = ggml_new_tensor_4d(ctx, GGML_TYPE_F32, 3, 3, 1, channels);
    struct ggml_tensor *bias = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, channels);
    struct ggml_tensor *mask = ggml_new_tensor_4d(ctx, GGML_TYPE_F32, 1, height, 1, 1);
    for (int i = 0; i < 128 * t; ++i) ((float *)mel->data)[i] = sample();
    for (int i = 0; i < 9 * channels; ++i) ((float *)weights->data)[i] = sample();
    for (int i = 0; i < channels; ++i) ((float *)bias->data)[i] = sample();
    // An interior 3x3 patch of negative zero checks the sign of the initial accumulator.
    for (int y = 1; y <= 3; ++y) {
        for (int x = 1; x <= 3; ++x) ((float *)mel->data)[128 * y + x] = -0.0f;
    }
    for (int i = 0; i < 9; ++i) ((float *)weights->data)[i] = 1.0f;
    ((float *)bias->data)[0] = -0.0f;
    for (int i = 0; i < height; ++i) ((float *)mask->data)[i] = i < height - masked;

    // Mirror conv2d_n1, add_conv_bias and time_mask with the actual ggml graph.
    struct ggml_tensor *im = ggml_im2col(ctx, weights, mel, 2, 2, 1, 1, 1, 1, true, GGML_TYPE_F32);
    struct ggml_tensor *cols = ggml_reshape_2d(ctx, im, 9, n);
    struct ggml_tensor *dot = ggml_mul_mat(ctx, cols, ggml_reshape_2d(ctx, weights, 9, channels));
    struct ggml_tensor *ref = ggml_reshape_4d(ctx, dot, width, height, channels, 1);
    ref = ggml_add(ctx, ref, ggml_reshape_4d(ctx, bias, 1, 1, channels, 1));
    if (masked) ref = ggml_mul(ctx, ref, mask);
    struct ggml_tensor *args[] = { ggml_cont(ctx, ggml_transpose(ctx, cols)), weights, bias, mask };
    struct ggml_tensor *out = ggml_custom_4d(ctx, GGML_TYPE_F32, width, height, channels, 1, args,
                                             masked ? 4 : 3, kernel, GGML_N_TASKS_MAX, NULL);
    struct ggml_cgraph *graph = ggml_new_graph(ctx);
    ggml_build_forward_expand(graph, ref);
    ggml_build_forward_expand(graph, out);
    if (ggml_graph_compute_with_ctx(ctx, graph, threads) != GGML_STATUS_SUCCESS) return 1;
    for (int i = 0; i < n * channels; ++i) {
        const float expected = ((float *)ref->data)[i], actual = ((float *)out->data)[i];
        if (memcmp(&actual, &expected, sizeof(float))) {
            fprintf(stderr, "conv0 t=%d channels=%d mask=%d threads=%d at %d got %a expected %a\n",
                    t, channels, masked, threads, i, actual, expected);
            ggml_free(ctx);
            return 1;
        }
    }
    ggml_free(ctx);
    return 0;
}

int main(void) {
    ggml_cpu_init();
#ifdef __APPLE__
    int value = 0;
    size_t size = sizeof(value);
    const int available = sysctlbyname("hw.optional.arm.FEAT_DotProd", &value, &size, NULL, 0) == 0 &&
                          size == sizeof(value) && value == 1;
#else
    const int available = (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) != 0;
#endif
    const int dotprod = available && ggml_get_type_traits_cpu(GGML_TYPE_Q4_K)->nrows == 1 &&
                        ggml_get_type_traits_cpu(GGML_TYPE_Q5_K)->nrows == 1;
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
    // Two types, ten frame counts eligible for the four-frame kernel.
    const int calls = __atomic_load_n(&zi_qk_calls, __ATOMIC_RELAXED);
    if (calls != (dotprod ? 20 : 0)) {
        fprintf(stderr, "Unexpected number of packed matrix dispatches: %d\n", calls);
        return 1;
    }
    const char * kernel = dotprod ? "ASIMDDP" : "baseline";
#ifdef ZIRMETO_ARM_I8MM
    extern int zi_i8mm_calls;
    const int i8mm = dotprod && (getauxval(AT_HWCAP2) & HWCAP2_I8MM);
    const int matrix_calls = __atomic_load_n(&zi_i8mm_calls, __ATOMIC_RELAXED);
    if (matrix_calls != (i8mm ? 20 : 0)) {
        fprintf(stderr, "Unexpected number of I8MM dispatches: %d\n", matrix_calls);
        return 1;
    }
    if (i8mm) kernel = "I8MM";
#endif
    if (convolution(74, 256, 0, 1) || convolution(73, 256, 1, 3) ||
        convolution(16, 8, 0, 4) || convolution(17, 12, 3, 4)) return 1;
    printf("Exact conv0, 200 exact dot products and 24 matrices with %s dispatch\n", kernel);
    return 0;
}
