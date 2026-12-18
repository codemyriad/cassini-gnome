# CPU-only, offline. The caller verifies and unpacks transcribe.cpp, applies
# its transcript grouping patch, the shared decoder and CPU patches and the ISA patch.
if(NOT EXISTS "${ZI_TRANSCRIBE_SOURCE}/include/transcribe.h")
  message(FATAL_ERROR "Missing transcribe.cpp headers under ${ZI_TRANSCRIBE_SOURCE}")
endif()
if(ANDROID AND ANDROID_ABI STREQUAL "arm64-v8a")
  set(zi_modules OFF)
elseif(CMAKE_SYSTEM_NAME STREQUAL "Linux" AND CMAKE_SYSTEM_PROCESSOR MATCHES "^(x86_64|amd64|AMD64)$")
  set(zi_modules ON)
else()
  message(FATAL_ERROR "Zirmeto CPU source builds support Linux x86-64 and Android arm64-v8a")
endif()
foreach(feature METAL VULKAN CUDA HIP BUILD_TESTS BUILD_EXAMPLES BUILD_TOOLS INSTALL USE_OPENMP)
  set(TRANSCRIBE_${feature} OFF CACHE BOOL "" FORCE)
endforeach()
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_LLAMAFILE ON CACHE BOOL "" FORCE)
set(TRANSCRIBE_BUILD_SHARED ${zi_modules} CACHE BOOL "" FORCE)
set(TRANSCRIBE_GGML_BACKEND_DL ${zi_modules} CACHE BOOL "" FORCE)
set(TRANSCRIBE_X86_CONSERVATIVE ${zi_modules} CACHE BOOL "" FORCE)
set(GGML_CPU_ALL_VARIANTS ${zi_modules} CACHE BOOL "" FORCE)
set(ZIRMETO_CPU_VARIANTS ${zi_modules} CACHE BOOL "" FORCE)
set(BUILD_SHARED_LIBS ${zi_modules})
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
add_subdirectory("${ZI_TRANSCRIBE_SOURCE}" transcribe-cpp EXCLUDE_FROM_ALL)
# At the pin the build interface uses CMAKE_SOURCE_DIR instead of the subproject.
target_include_directories(transcribe PUBLIC "${ZI_TRANSCRIBE_SOURCE}/include")

if(ZI_PORTABLE_REFERENCE)
  target_compile_definitions(transcribe PRIVATE ZI_PORTABLE_REFERENCE)
endif()

if(zi_modules)
  # Private bundle with a single unversioned libtranscribe.so. Keep its ELF
  # SONAME in sync with what apps install alongside libzirmeto_inference.so.
  set_property(TARGET transcribe PROPERTY SOVERSION)
  set_property(TARGET transcribe PROPERTY VERSION)
  foreach(variant haswell alderlake)
    target_sources(ggml-cpu-${variant} PRIVATE cpu/x86_64/conv0.cpp)
    target_compile_definitions(ggml-cpu-${variant} PRIVATE ZI_CONV0)
  endforeach()
  # tinyBLAS<8> only contracts the ninth product, done explicitly with std::fma.
  set_source_files_properties(cpu/x86_64/conv0.cpp TARGET_DIRECTORY ggml-cpu-haswell
    PROPERTIES COMPILE_OPTIONS -ffp-contract=off)
  add_dependencies(transcribe ggml-cpu-x64 ggml-cpu-sandybridge ggml-cpu-haswell
    ggml-cpu-alderlake ggml-cpu-cascadelake)
elseif(NOT ZI_PORTABLE_REFERENCE)
  # HWCAP_ASIMDDP gates *all* code in the optional instruction set. Keep
  # startup, feature detection and the baseline NEON kernels in separate TUs.
  add_library(zi_dotprod OBJECT
    "${ZI_TRANSCRIBE_SOURCE}/ggml/src/ggml-cpu/arch/arm/quants.c" cpu/arm64/qk-matmul.c)
  target_include_directories(zi_dotprod PRIVATE "$<TARGET_PROPERTY:ggml-cpu,INCLUDE_DIRECTORIES>")
  target_compile_options(zi_dotprod PRIVATE -march=armv8-a+dotprod)
  target_compile_definitions(zi_dotprod PRIVATE
    ZIRMETO_DOTPROD_ONLY
    ggml_vec_dot_q4_K_q8_K=zirmeto_q4_K_dotprod
    ggml_vec_dot_q5_K_q8_K=zirmeto_q5_K_dotprod)
  target_sources(ggml-cpu PRIVATE $<TARGET_OBJECTS:zi_dotprod> cpu/arm64/conv0.c)
  target_compile_definitions(ggml-cpu PRIVATE ZIRMETO_ARM_DOTPROD ZI_CONV0)
  if(ZI_KERNEL_TESTS)
    add_executable(check-cohere-kernels tests/arm64.c)
    set_target_properties(check-cohere-kernels PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")
    target_include_directories(check-cohere-kernels PRIVATE "${ZI_TRANSCRIBE_SOURCE}/ggml/src")
    target_link_libraries(check-cohere-kernels PRIVATE ggml-cpu ggml-base)
    target_link_options(check-cohere-kernels PRIVATE -static)
  endif()
endif()
