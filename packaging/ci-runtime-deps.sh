#!/usr/bin/env bash
# 装打包校验用的运行时依赖（CI 里用；本机请直接装对应发行版的包）。
#
# 这份清单就是 deb 的 Depends 在现实中的来源：单测、模块 import、selftest
# 都要能真的跑起来，所以 CI 不能只装一个 python3。
set -euo pipefail

sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  python3-gi python3-pil \
  gir1.2-gtk-4.0 gir1.2-gdkpixbuf-2.0 gir1.2-pango-1.0 \
  gir1.2-graphene-1.0 gir1.2-gstreamer-1.0 \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-plugins-ugly gstreamer1.0-libav \
  gstreamer1.0-pipewire \
  libx11-6 libxext6 wl-clipboard \
  desktop-file-utils appstream
