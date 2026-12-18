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
    target_include_directories(ggml-cpu-${variant} PRIVATE cpu/x86_64)
    target_compile_definitions(ggml-cpu-${variant} PRIVATE ZI_CONV0 ZI_AVX2_QK)
  endforeach()
  # tinyBLAS<8> only contracts the ninth product, done explicitly with std::fma.
  set_source_files_properties(cpu/x86_64/conv0.cpp TARGET_DIRECTORY ggml-cpu-haswell
    PROPERTIES COMPILE_OPTIONS -ffp-contract=off)
  add_dependencies(transcribe ggml-cpu-x64 ggml-cpu-sandybridge ggml-cpu-haswell
    ggml-cpu-alderlake ggml-cpu-cascadelake)
elseif(NOT ZI_PORTABLE_REFERENCE)
  include("${CMAKE_CURRENT_LIST_DIR}/Arm64.cmake")
endif()
