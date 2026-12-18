// SPDX-License-Identifier: GPL-3.0-or-later
// Exercise the private CPU plugin with generated tensors and no speech model.
#include "ggml-cpu.h"
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <vector>

static ggml_backend_t cpu;
static ggml_backend_reg_t reg;
static ggml_backend_set_n_threads_t threads;
static decltype(&ggml_backend_cpu_set_use_ref) reference;

static void check(bool result, const char *what) {
    if (!result) {
        std::fprintf(stderr, "transcribe CPU check failed at %s\n", what);
        std::exit(1);
    }
}

static void fill(float *p, size_t count) {
    static uint32_t state = 17;
    for (size_t i = 0; i < count; ++i) {
        state = state * 1664525u + 1013904223u;
        p[i] = float(state >> 8) * 0x1p-23f - 1.0f;
    }
}

static void matrix(ggml_type type, int k, int rows, int frames, int experts = 1) {
    auto ctx = ggml_init({16u << 20, nullptr, false});
    auto x = ggml_new_tensor_3d(ctx, type, k, rows, experts);
    auto y = experts == 1 ? ggml_new_tensor_2d(ctx, GGML_TYPE_F32, k, frames)
                          : ggml_new_tensor_3d(ctx, GGML_TYPE_F32, k, 1, frames);
    std::vector<float> weights(k * rows * experts);
    fill(weights.data(), weights.size());
    ggml_get_type_traits(type)->from_float_ref(weights.data(), x->data, weights.size());
    fill(static_cast<float *>(y->data), k * frames);
    std::memset(y->data, 0, k * sizeof(float));
    ggml_tensor *result;
    if (experts == 1) {
        result = ggml_mul_mat(ctx, x, y);
    } else {
        auto ids = ggml_new_tensor_2d(ctx, GGML_TYPE_I32, 1, frames);
        for (int i = 0; i < frames; ++i) static_cast<int32_t *>(ids->data)[i] = i % experts;
        result = ggml_mul_mat_id(ctx, x, y, ids);
    }
    auto data = static_cast<float *>(result->data);
    auto graph = ggml_new_graph(ctx);
    ggml_build_forward_expand(graph, result);
    reference(cpu, true);
    threads(cpu, 1);
    check(ggml_backend_graph_compute(cpu, graph) == GGML_STATUS_SUCCESS, "reference GEMM");
    const std::vector<float> ref(data, data + rows * frames);
    reference(cpu, false);
    std::vector<float> previous;
    for (int workers : {1, 4, 6}) {
        threads(cpu, workers);
        check(ggml_backend_graph_compute(cpu, graph) == GGML_STATUS_SUCCESS, "tiled GEMM");
        for (size_t i = 0; i < ref.size(); ++i) {
            // Different reduction orders in the upstream vector and tiled implementations.
            check(std::abs(data[i] - ref[i]) < 0.0001f * (1 + std::abs(ref[i])), ggml_type_name(type));
        }
        if (!previous.empty()) {
            check(std::memcmp(previous.data(), data, ggml_nbytes(result)) == 0, "thread-count parity");
        }
        previous.assign(data, data + ref.size());
    }
    ggml_free(ctx);
}

static void convolution(ggml_custom_op_t op, bool masked) {
    constexpr int width = 64, height = 37, channels = 256, n = width * height;
    auto ctx = ggml_init({16u << 20, nullptr, false});
    auto columns = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 9, n);
    auto weights = ggml_new_tensor_2d(ctx, GGML_TYPE_F32, 9, channels);
    auto bias = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, channels);
    for (auto t : {columns, weights, bias}) fill(static_cast<float *>(t->data), ggml_nelements(t));
    // Include a signed-zero column. The original GEMM starts at +0.
    for (int i = 0; i < 9; ++i) {
        static_cast<float *>(columns->data)[i] = -0.0f;
        static_cast<float *>(weights->data)[i] = 1.0f;
    }
    static_cast<float *>(bias->data)[0] = -0.0f;
    auto mask = ggml_new_tensor_1d(ctx, GGML_TYPE_F32, height);
    for (int t = 0; t < height; ++t) static_cast<float *>(mask->data)[t] = t < height - 3;
    auto ref = ggml_mul_mat(ctx, columns, weights);
    auto cols = ggml_cont(ctx, ggml_transpose(ctx, columns));
    ggml_tensor *args[] = {cols, weights, bias, mask};
    auto result = ggml_custom_4d(ctx, GGML_TYPE_F32, width, height, channels, 1, args,
                                 masked ? 4 : 3, op, GGML_N_TASKS_MAX, nullptr);
    auto graph = ggml_new_graph(ctx);
    ggml_build_forward_expand(graph, ref);
    ggml_build_forward_expand(graph, result);
    check(ggml_backend_graph_compute(cpu, graph) == GGML_STATUS_SUCCESS, "convolution");
    for (int i = 0; i < channels * n; ++i) {
        float expected = static_cast<float *>(ref->data)[i] + static_cast<float *>(bias->data)[i / n];
        if (masked) expected *= static_cast<float *>(mask->data)[i % n / width];
        check(std::memcmp(&expected, static_cast<float *>(result->data) + i, sizeof(float)) == 0, "conv0 parity");
    }
    ggml_free(ctx);
}

int main(int argc, char **argv) {
    check(argc == 2, "library path");
    void *lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    check(lib, "dlopen");
    auto init = reinterpret_cast<int (*)()>(dlsym(lib, "transcribe_init_backends_default"));
    check(init && init() == 0, "CPU discovery");
    reg = ggml_backend_reg_by_name("CPU");
    cpu = ggml_backend_init_by_type(GGML_BACKEND_DEVICE_TYPE_CPU, nullptr);
    check(reg && cpu, "CPU backend");
    auto proc = [](const char *name) { return ggml_backend_reg_get_proc_address(reg, name); };
    threads = reinterpret_cast<decltype(threads)>(proc("ggml_backend_set_n_threads"));
    reference = reinterpret_cast<decltype(reference)>(proc("ggml_backend_cpu_set_use_ref"));
    check(threads && reference, "CPU compute API");
    for (auto type : {GGML_TYPE_Q4_K, GGML_TYPE_Q5_K, GGML_TYPE_Q6_K}) {
        matrix(type, 256, 67, 9);
        matrix(type, 768, 384, 65);
        matrix(type, 3072, 256, 17);
        matrix(type, 256, 128, 259);
        if (type == GGML_TYPE_Q4_K || type == GGML_TYPE_Q5_K) {
            // Partial and full frame bands, then a short final K slab and
            // simultaneous tails in both matrix dimensions.
            matrix(type, 512, 15, 8);
            matrix(type, 4096, 63, 16);
            matrix(type, 4352, 73, 15);
            matrix(type, 512, 257, 257);
            // Both the narrow and wide routed paths share the same packer.
            matrix(type, 768, 67, 25, 2);
            matrix(type, 512, 75, 43, 2);
        }
    }
    auto conv0 = reinterpret_cast<ggml_custom_op_t>(proc("zirmeto_conv0"));
    if (conv0) {
        convolution(conv0, false);
        convolution(conv0, true);
    }
    ggml_backend_free(cpu);
    std::printf("CPU matrices and thread counts passed, conv0 %s\n", conv0 ? "exact" : "generic");
}
