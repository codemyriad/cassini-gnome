# Android and Apple use the same CPU objects. Keep the optional instruction
# set out of the loader, feature detection and baseline kernels.
set(zi_arm_root "${CMAKE_CURRENT_LIST_DIR}/..")
add_library(zi_dotprod OBJECT
  "${ZI_TRANSCRIBE_SOURCE}/ggml/src/ggml-cpu/arch/arm/quants.c"
  "${zi_arm_root}/cpu/arm64/qk-matmul.c")
target_include_directories(zi_dotprod PRIVATE "$<TARGET_PROPERTY:ggml-cpu,INCLUDE_DIRECTORIES>")
target_compile_options(zi_dotprod PRIVATE -march=armv8-a+dotprod -ffp-contract=on)
target_compile_definitions(zi_dotprod PRIVATE
  ZIRMETO_DOTPROD_ONLY
  ggml_vec_dot_q4_K_q8_K=zirmeto_q4_K_dotprod
  ggml_vec_dot_q5_K_q8_K=zirmeto_q5_K_dotprod)
target_include_directories(ggml-cpu PRIVATE "${zi_arm_root}/cpu/arm64")
target_sources(ggml-cpu PRIVATE $<TARGET_OBJECTS:zi_dotprod> "${zi_arm_root}/cpu/arm64/conv0.c")
target_compile_definitions(ggml-cpu PRIVATE ZIRMETO_ARM_DOTPROD ZI_CONV0)
if(ZI_KERNEL_TESTS)
  target_compile_definitions(ggml-cpu PRIVATE ZIRMETO_QK_PARITY)
  add_executable(check-cohere-kernels "${zi_arm_root}/tests/arm64.c")
  set_target_properties(check-cohere-kernels PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}")
  target_include_directories(check-cohere-kernels PRIVATE "${ZI_TRANSCRIBE_SOURCE}/ggml/src")
  target_link_libraries(check-cohere-kernels PRIVATE ggml-cpu ggml-base)
  if(ANDROID)
    target_link_options(check-cohere-kernels PRIVATE -static)
  endif()
endif()
