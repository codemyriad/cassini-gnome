# SPDX-License-Identifier: GPL-3.0-or-later
project('zirmeto', 'c',
          version: '0.4.4',
    meson_version: '>= 1.3.0',
  default_options: [ 'warning_level=2', 'werror=false', ],
)

fs = import('fs')
i18n = import('i18n')
gnome = import('gnome')
python = import('python')

application_name = run_command(find_program('python3'), files('build-aux/product-name.py'), files('src/zirmeto/strings.json'), check: true).stdout().strip()

base_id = 'io.codemyriad.Zirmeto'
if get_option('profile') == 'development'
  application_id = base_id + '.Devel'
else
  application_id = base_id
endif

pkgdatadir = get_option('prefix') / get_option('datadir') / 'zirmeto'
moduledir = pkgdatadir / 'zirmeto'
# The pinned ONNX Runtime wheel, unpacked (-Dwhistle=enabled): native code,
# private to the app, and loaded only by the recognition child.
if get_option('whistle').enabled()
  onnxruntime_dir = get_option('prefix') / get_option('libdir') / 'zirmeto' / 'python'
else
  onnxruntime_dir = ''
endif

sherpa_dir = ''
if get_option('sherpa').enabled()
  sherpa_dir = get_option('prefix') / get_option('libdir') / 'zirmeto' / 'sherpa'
endif

transcribe_dir = ''
if get_option('transcribe').enabled()
  transcribe_dir = get_option('prefix') / get_option('libdir') / 'zirmeto' / 'transcribe'
endif

# Runtime requirements, checked by gi.require_version() at startup:
# GTK >= 4.14, libadwaita >= 1.5, GStreamer >= 1.20 with the Opus plugin
# (Ubuntu 24.04 LTS; src/zirmeto/css_compat.py and adw_compat.py).

subdir('data')
subdir('po')
if get_option('transcribe').enabled()
  subdir('transcribe')
endif
subdir('src')
if get_option('whistle').enabled()
  subdir('whistle')
endif
if get_option('sherpa').enabled()
  subdir('sherpa')
endif
# Distribution packages refresh these caches with triggers, so the tools are
# often absent from build environments; skip a cache whose tool is missing
# instead of failing a plain "meson install".
gnome.post_install(
     glib_compile_schemas: true,
    gtk_update_icon_cache: find_program('gtk4-update-icon-cache', 'gtk-update-icon-cache', required: false).found(),
  update_desktop_database: find_program('update-desktop-database', required: false).found(),
)
