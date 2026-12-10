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

## 9. 多屏截图：为什么「一次请求」拿不全

GNOME 50 的屏幕共享是「一个来源一个来源地给」的：

- 系统对话框里用户只勾了一块屏时，`SelectSources(multiple=true)` 也只会回来一块流；
- `org.freedesktop.portal.ScreenCast` 允许同一个 session 再调一次 `SelectSources` 换一个
  `persist_mode`，GNOME 把不同 `persist_mode` 当作不同的「记忆栏」，只要有一栏记得就直接认领，
  不会再弹对话框。**但 GNOME 50 只接受 `persist_mode=2`**，传 3 及以上会报
  `InvalidArgument: Invalid persist mode 3`，这条路在本机走不通；
- `restore_token` 记得是「对话框里那一次的选择」。实测：只点一块屏时，存下来的是那一块；
  之后系统甚至会直接按这个 token 恢复，用户根本看不到对话框，也就没机会勾外接屏。

所以 `ScreenCastSequence` 的做法是：先拿一块（带 token 恢复尽量不打扰），再换一个
`persist_mode` 试着把剩下的屏自动补上；桌面不支持就收工，绝不让已拿到的流白丢。

**实测结论（2026-12-10，GNOME 50 / mutter）**：这个「共享屏幕」对话框在这台机器上
**一次只能勾一块屏**，勾完返回的流永远只有 1 条；而且它还会记住上次的选择、直接恢复，
用户看不到框。所以共享屏幕这条路**无法用于多屏截图**。

正式策略因此改成以**系统截图接口**（`org.freedesktop.portal.Screenshot`）为主：
一次给整张桌面，0.6 秒返回，按屏幕坐标切开就是每屏一块，不需要用户点任何东西。
代价是缩放屏（本例 133%）会按物理像素放大一些。配置项
`capture.use_screenshot_api`（默认开）可以切回共享屏幕那条路。

若仍要尝试共享屏幕，剩下那块屏只能靠用户当面勾：

1. 系统开着「自动恢复屏幕共享」（GNOME ≥ 49 的
   `org.gnome.desktop.interface enable-screencast-auto-restore`）时它不会弹框。
   ShotX 在发现「授权里少了屏」时会把这一栏关掉，并提示用户；
2. 关掉之后下一次截图会弹对话框，把两块屏都勾上，再点「共享」；
3. 勾完之后 `restore_token` 记住的就是「两块屏」，以后就都对了。

睡眠唤醒后还要特别注意：mutter 可能把监视器的编号顺序换掉（本机实测 eDP-1 跑到 x=2560、
DP-1 跑到 x=0），缓存里的旧流会错配到另一块屏。所以每次截图前都用
`CaptureService.session_covers()` 核对「覆盖到的屏幕」和「流坐标 vs 屏幕坐标」，
对不上就重建，绝不拿旧布局的流去套新布局的屏幕。

## 10. 全局快捷键「按下去没反应」的那个坑

现象：前一天还好好的，第二天开机后按 `Ctrl+Alt+A` 什么都不发生，日志里也没有报错——
因为**连绑定的尝试都没有**。

链路是这样的：

1. GNOME 的 GlobalShortcuts 是按「登录会话」绑的，所以每次启动都要重新
   `CreateSession` + `BindShortcuts`；
2. 早期版本在启动时用配置里的 `hotkeys.portal_session_ok` 当开关，
   只有它为 `true` 才去绑定；
3. 而 `hotkeys.portal_session_ok` 会被"绑定失败"回调写成 `false` 并落盘；
4. 关键在这里：退出程序时 `ShortcutPortal.close()` 会取消在途请求，
   `PortalRequest.cancel()` 以 `status=1 / 已取消` 回调回来，被上层当成了**用户拒绝授权**。
   于是一次"退出时恰好有绑定在途"，就把这台机器上的快捷键永久的关掉了。

修法（2026-12-10）：

- `ShortcutPortal` 增加 `_closing` 旗子，自己关掉时不再向上报告失败；
- `portal_session_ok` 只当"上次结果"用来显示状态，不再决定要不要尝试；
  新增 `hotkeys.auto_bind` 记"用户的意愿"，只有在用户于系统对话框里**明确点取消**时才关掉它；
- 用户取消和环境失败分开处理（`declined` 参数），环境问题下次启动照旧重试。

顺带修的另一处：portal 给的触发描述是**界面文案**，中文界面下是「按 <Control><Alt>a」。
早期只剥英文的 `Press `，「按」被当成键名一起写进配置，得到 `按CTRL+ALT+a`——
`Gtk.accelerator_parse` 解析不了，再当 `preferred_trigger` 喂回去桌面就忽略它，
绑上去也是空的。现在 `from_portal_trigger()` 按"第一个尖括号/第一个修饰键"定位加速器本体，
`to_portal_trigger()` 反向输出 `<Control><Alt>a`，并且两头都校验键名必须是 ASCII；
配置里已经写坏的值会在加载时自动治好（`config_from_dict()`）。

排查这类问题的固定动作：

```bash
grep 快捷键 ~/.cache/shotx/shotx.log | tail          # 有没有"已绑定"、"绑定完成"
gdbus call --session --dest org.freedesktop.DBus \
  --object-path /org/freedesktop/DBus \
  --method org.freedesktop.DBus.NameHasOwner io.github.shotx.ShotX   # 程序活着吗
gsettings get org.gnome.settings-daemon.plugins.media-keys custom-keybindings  # 有没有走 GNOME 那条路
```

只有「快捷键已绑定」之后按下去才可能有用；如果没有这一行，先看 `hotkeys.auto_bind`
是不是被关掉了。界面上「设置 › 快捷键」会把最后一次失败原因写出来。
