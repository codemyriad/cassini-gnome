// Match a separate -march=armv8-a+dotprod object to the running CPU.
// Never infer support from the build host or from the model of the device.
#ifndef ZIRMETO_DOTPROD_H
#define ZIRMETO_DOTPROD_H

#include <stdbool.h>
#include <stddef.h>
#ifdef __APPLE__
#include <sys/types.h>
#include <sys/sysctl.h>
#else
#include <asm/hwcap.h>
#include <sys/auxv.h>
#endif

static inline bool zirmeto_has_dotprod(void) {
#ifdef __APPLE__
    int value = 0;
    size_t size = sizeof(value);
    return sysctlbyname("hw.optional.arm.FEAT_DotProd", &value, &size, NULL, 0) == 0 &&
           size == sizeof(value) && value == 1;
#else
    return (getauxval(AT_HWCAP) & HWCAP_ASIMDDP) != 0;
#endif
}
#endif
