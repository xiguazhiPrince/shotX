#!/usr/bin/env bash
# 安装「定格 ShotX」到当前用户目录。
# 用法：./install.sh [--autostart] [--force]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${HOME}/.local"
APP_DIR="${PREFIX}/share/shotx"
APP_ID="io.github.shotx.ShotX"
BIN="${PREFIX}/bin/shotx"
DESKTOP="${PREFIX}/share/applications/${APP_ID}.desktop"
ICON_DIR="${PREFIX}/share/icons/hicolor/scalable/apps"

AUTOSTART=0
for arg in "$@"; do
  case "$arg" in
    --autostart) AUTOSTART=1 ;;
    --force) ;;
    *) echo "未知参数：$arg"; exit 1 ;;
  esac
done

python3 - <<'PY'
import sys
try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gst", "1.0")
except Exception as exc:
    print("缺少 PyGObject / GTK4 / GStreamer：", exc)
    sys.exit(1)
PY

echo "→ 安装到 ${APP_DIR}"
mkdir -p "${APP_DIR}/app"
rm -rf "${APP_DIR}/app/shotx"
cp -a "${ROOT}/app/shotx" "${APP_DIR}/app/shotx"

mkdir -p "${PREFIX}/bin"
cat > "${BIN}" <<LAUNCHER
#!/usr/bin/env python3
import sys
sys.path.insert(0, "${APP_DIR}/app")
from shotx.launcher import main
raise SystemExit(main(sys.argv))
LAUNCHER
chmod +x "${BIN}"

mkdir -p "${ICON_DIR}"
python3 - "${ROOT}" "${ICON_DIR}/${APP_ID}.svg" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/app")
from shotx.ui.icons import app_icon_svg
open(sys.argv[2], "w", encoding="utf-8").write(app_icon_svg())
PY

mkdir -p "$(dirname "${DESKTOP}")"
cat > "${DESKTOP}" <<DESKTOP
[Desktop Entry]
Type=Application
Name=定格 ShotX
Name[zh_CN]=定格 ShotX
GenericName=截图与录制
Comment=截图、标注、贴图置顶与录屏
Exec="${BIN}"
Icon=${APP_ID}
Terminal=false
Categories=Utility;Graphics;
Keywords=screenshot;capture;record;截图;录屏;
StartupNotify=false
StartupWMClass=${APP_ID}
X-GNOME-UsesNotifications=true
DESKTOP
chmod 644 "${DESKTOP}"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${PREFIX}/share/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q "${PREFIX}/share/icons/hicolor" >/dev/null 2>&1 || true
fi

if [ "${AUTOSTART}" = "1" ]; then
  mkdir -p "${HOME}/.config/autostart"
  cat > "${HOME}/.config/autostart/${APP_ID}.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=定格 ShotX
Comment=登录后自动在后台待命，随时截图
Exec="${BIN}" --daemon
Icon=${APP_ID}
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=2
Hidden=false
DESKTOP
  echo "→ 已开启开机自启动"
fi

if [ "${SKIP_SELFTEST:-0}" != "1" ]; then
  echo "→ 无界面自检"
  "${BIN}" --selftest || true
fi

cat <<MSG

安装完成。

窗口悬停识别的 GNOME Shell 扩展会在第一次启动 ShotX 时自动装到
~/.local/share/gnome-shell/extensions/ 并写进 GNOME 的扩展启用列表；
Wayland 下新装扩展要注销重登一次才会加载，重登后自动生效，
设置 › 截图里能看到状态。

  启动：${BIN}           （或从应用菜单打开「定格 ShotX」）
  后台：${BIN} --daemon
  诊断：${BIN} --diagnose

第一次使用：
  1. 打开控制中心，点「授权屏幕」——在系统对话框里选择要共享的屏幕并允许；
  2. 点「绑定快捷键」，在系统界面里确认 Ctrl+Alt+A 等快捷键；
  3. 如果托盘点不出来，请在「设置 › 通用」里启用 AppIndicators 扩展。

GNOME 50 的 portal 要求 app id 与 desktop 条目一致；本脚本已经写好
~/.local/share/applications/${APP_ID}.desktop，请从菜单或上面的命令启动。
MSG
