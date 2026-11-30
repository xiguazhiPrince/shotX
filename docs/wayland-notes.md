# Wayland / GNOME 50 实现笔记

这份文档记录"为什么代码长这样"，方便以后升级桌面环境时快速判断哪里会坏。

## 1. 截图：为什么用 ScreenCast 而不是 Screenshot portal

- `org.gnome.Shell.Screenshot` 对普通应用返回 `AccessDenied`，不能直接用。
- `org.freedesktop.portal.Screenshot` v2 只能给"整个桌面"的图，且非交互调用会弹它自己的确认框；
  无法指定监视器，也无法稳定拿到 125% 屏的原生像素。
- `org.freedesktop.portal.ScreenCast` v5 可以一次申请多块屏幕，每条流带 `position` / `size`，
  正好是"每屏原生分辨率"，混合 DPI 不需要猜。会话用 `restore_token` 记住选择，
  空闲 90 秒关闭，避免 GNOME 顶栏长期显示"正在共享"。

## 2. 应用身份：为什么必须在 import Gtk 之前注册

`org.freedesktop.host.portal.Registry.Register(app_id)` 必须在任何其他 portal 调用之前完成。
GTK 在 import 阶段就会访问 Settings portal，portal 会按 systemd scope 把连接关联成"启动它的终端"，
之后再注册会报 `Connection already associated with an application ID`。

因此 `launcher.py` 只 import Gio，先注册，再 import Gtk（见该文件顶部注释）。
GNOME 50 还要求 app id 是反向域名并且存在同名 `.desktop`，所以 `install.sh` 是功能的一部分。

## 3. 置顶：XWayland + EWMH

GNOME Wayland 没有给客户端的 always-on-top 协议。贴图与录制 HUD（虚线框、控制条）
都用 `GDK_BACKEND=x11` 起独立进程，通过 `_NET_WM_STATE_ABOVE` 让 mutter 放到最上层，
并用 `XGetWindowProperty` 回读 `_NET_WM_STATE` 确认；失败时窗口里显示"置顶受限"。

X11 连接需要 `XAUTHORITY`；从桌面启动时通常已有，直接命令行启动时可能没有，
所以 `x11_env()` 会去 `/run/user/<uid>/.mutter-Xwaylandauth.*` 找 cookie，并在 import Gtk 前设置。

## 4. 输入坐标与缩放

- 逻辑坐标：GTK 报告；125% 屏幕上逻辑 100px = 物理 125px。
- 流像素：portal 帧的像素，等于该屏幕物理分辨率。
- 不同屏幕的 `scale` 可能不同，所有换算都集中走 `MonitorFrame.pixel_scale` / `record_pipeline.compute_crop`。

## 5. 绘制：没有 python3-gi-cairo

本机没有 `gi._gi_cairo`，`Gtk.DrawingArea` 的 cairo 回调不可用。所以：

- 覆盖层用 GTK4 的 `Gsk` 快照（`Gtk.Snapshot` + `Gsk.PathBuilder`）画暗化、边框、手柄、十字线、预览；
- 标注的最终像素用 Pillow 渲染（`annotate.py`），预览用 Gsk，坐标系都是图片像素；
- 放大镜用 Pillow 生成 140×140 的圆形纹理，而不是现场画。

## 6. 录制：为什么是 MKV

本机 GStreamer 没有 `h264parse`，x264enc 输出的是 byte-stream，`mp4mux` 需要 avc 格式，
所以 MP4 封装不可用。`matroskamux` 接受 byte-stream H.264，配合 `avenc_aac` + `aacparse`
得到可播放的 `.mkv`。如果以后装上了 `gstreamer1.0-plugins-bad`，可以把
`record_pipeline.py` 里的 `matroskamux` 换成 `h264parse ! mp4mux`，并把扩展名改回 `.mp4`。

## 7. 焦点与激活令牌

GlobalShortcuts 的 `Activated` 信号可能带 `activation_token`；覆盖层把它传给
`Gtk.Window.set_startup_id()` 再 `present()`，否则 GNOME 可能拒绝把焦点给后台应用，
`Esc`/`Enter` 会收不到。拿不到令牌时，覆盖层需要用户先点一下。

## 8. 托盘

没有 `libayatana-appindicator` 的 GI 绑定，直接用 Gio D-Bus 实现 StatusNotifierItem + DBusMenu。
GNOME 需要 AppIndicators 扩展；watcher 不在线时应用照常运行，只是没有托盘图标。
