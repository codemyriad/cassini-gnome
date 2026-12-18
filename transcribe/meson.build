# SPDX-License-Identifier: GPL-3.0-or-later
if not get_option('whistle').enabled()
  error('-Dtranscribe=enabled needs -Dwhistle=enabled for Silero and the private ONNX Runtime')
endif
find_program('cmake')
find_program('ninja')
find_program('patch')
add_languages('cpp', native: false, required: true)
cache = get_option('transcribe_cache')
if not cache.startswith('/')
  cache = meson.project_source_root() / cache
endif
archive = cache / 'transcribe.cpp.tar.gz'
if not fs.is_file(archive)
  error('Missing ' + archive + '. Run build-aux/transcribe-cache.sh before configuring.')
endif
transcribe_bundle = custom_target('transcribe-cpu',
  input: archive,
  output: [
    'libzirmeto_inference.so', 'libtranscribe.so', 'libggml.so.1', 'libggml-base.so.1',
    'libggml-cpu-x64.so', 'libggml-cpu-sandybridge.so', 'libggml-cpu-haswell.so',
    'libggml-cpu-alderlake.so', 'libggml-cpu-cascadelake.so',
    'LICENSE.transcribe.cpp', 'LICENSE.ggml',
  ],
  command: [find_program('../build-aux/build-transcribe-cpp.sh'), '@OUTDIR@', '@INPUT@'],
  depend_files: files(
    '../build-aux/build-transcribe-cpp.sh', '../build-aux/transcribe-cache.sh', '../build-aux/transcribe-auto-cjk.patch',
    '../third_party/zirmeto-inference/CMakeLists.txt', '../third_party/zirmeto-inference/cmake/Backend.cmake',
    '../third_party/zirmeto-inference/inference.c', '../third_party/zirmeto-inference/inference.h',
    '../third_party/zirmeto-inference/cpu/conv0.h', '../third_party/zirmeto-inference/cpu/x86_64/conv0.cpp',
    '../third_party/zirmeto-inference/cpu/x86_64/qk-matmul.h',
    '../third_party/zirmeto-inference/patches/transcribe-cpu-pool.patch',
    '../third_party/zirmeto-inference/patches/cpu-encoder-cancel.patch',
    '../third_party/zirmeto-inference/patches/cpu.patch', '../third_party/zirmeto-inference/patches/x86_64.patch',
  ),
  install: true,
  install_dir: transcribe_dir,
)
test('transcribe-cpu', find_program('bash'),
  args: files('check.sh') + [archive, meson.current_build_dir()],
  depends: transcribe_bundle,
  timeout: 90,
)
