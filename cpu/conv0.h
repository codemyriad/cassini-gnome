#ifndef ZI_CONV0_H
#define ZI_CONV0_H

#include "ggml.h"
#ifdef __cplusplus
extern "C" {
#endif

// 3x3 pre-encoder, stride 2, pad 1, 128 input mel bands, F32.
// dst has shape [64, time, channels, 1], channels is divisible by four.
// src[0] consists of nine contiguous im2col planes, then weights, bias
// and an optional one-dimensional, binary prefix mask in src[1..3].
void zi_conv0(struct ggml_tensor *dst, int ith, int nth, void *userdata);

#ifdef __cplusplus
}
#endif
#endif
