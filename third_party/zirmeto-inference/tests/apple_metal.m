// Run on a Mac with Metal against the same embedded ggml libraries as the app.
#import <Foundation/Foundation.h>
#import <dispatch/dispatch.h>
#include "ggml-metal-device.h"
#include <stdio.h>

static ggml_metal_pipeline_t compile(ggml_metal_library_t library, const char *name) {
    return ggml_metal_library_compile_pipeline(library, name, name, NULL).pipeline;
}

int main(void) {
    ggml_metal_device_t device;
    ggml_metal_library_t library;
    ggml_metal_pipeline_t eager;
    @autoreleasepool {
        device = ggml_metal_device_init(0, 1);
        if (!device) return 1;
        library = ggml_metal_device_get_library(device);
        if (!library) return 2;
        eager = compile(library, "kernel_argmax_f32");
        if (!eager) return 3;
    }

    // The feature flags captured during startup must survive the first pool.
    // Two requests for the same deferred kernel must share a pipeline.
    @autoreleasepool {
        __block ggml_metal_pipeline_t first = NULL;
        __block ggml_metal_pipeline_t second = NULL;
        dispatch_apply(2, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) {
            @autoreleasepool {
                ggml_metal_pipeline_t p = compile(library, "kernel_tri_f32_0");
                if (i == 0) first = p;
                else second = p;
            }
        });
        if (!first || first != second) return 4;
        if (eager != compile(library, "kernel_argmax_f32")) return 5;
        if (!compile(library, "kernel_tri_f32_1")) return 6;
        ggml_metal_device_free(device);
    }
    puts("Eager and deferred Metal pipelines passed.");
    return 0;
}
