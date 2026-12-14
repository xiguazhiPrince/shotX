# 定格 ShotX

Linux（GNOME / Wayland 优先）上的截图、标注、贴图置顶与录屏工具。
界面按 `design.html` 的 7 个画面实现：控制中心、设置、截图选区、标注、录制、贴图、边界状态。

> 现状：功能代码已经完成，**自动化单元测试通过**；真机交互（系统授权对话框、快捷键、录制）
> 需要你在自己的桌面上手动点一次。验证步骤见 [docs/verification.md](docs/verification.md)。

## 功能

- **截图**：选区 / 整屏 / 窗口；多屏逐屏覆盖；放大镜、像素取色、尺寸读数、边缘吸附、延时。
  在 GNOME 下还可以**悬停识别窗口**：鼠标停在窗口上直接高亮整窗，单击选中（需要 ShotX 的 Shell 扩展）。
- **标注**：自由画线、箭头、矩形、椭圆、文字气泡、打码、**实心遮挡**、高亮；撤销 / 重做；颜色、线宽、透明度。
  标注默认进入「遮挡」模式（按压拖拽即涂实心块，默认黑色，可在颜色盘改色）；
  打码是不可逆随机块（每块颜色由随机盐值决定，不读取原图像素），敏感内容请用「遮挡」。
- **输出**：复制到剪贴板（Wayland `wl-copy`）、保存到自定义目录（PNG / JPG / WebP、文件名模板）、
  保存成功轻提示、最近保存列表。
- **贴图**：截图钉在屏幕最上层，可拖动、滚轮缩放、双击还原、右键菜单、Esc 关闭、多张并存、位置记忆。
- **录制**：选区 / 整屏 / 窗口；麦克风（可选系统声）；倒计时；暂停 / 继续；分段；计时 HUD。
- **主题**：设置 › 通用可切换「跟随系统 / 暗黑 / 明亮」；截图覆盖层、贴图、录制 HUD 始终深色。
- **集成**：全局快捷键、开机自启动、托盘图标、单实例、`--diagnose` 能力诊断。

## 环境要求

- Ubuntu 24.04+ / GNOME 45+（本机验证环境：Ubuntu 26.04、GNOME Shell 50.1、Wayland）
- Python 3.11+
- PyGObject + GTK 4（`python3-gi`、`gir1.2-gtk-4.0`）
- GStreamer 1.20+（`pipewiresrc`、`x264enc`、`avenc_aac`、`aacparse`、`matroskamux`、`pulsesrc`）
- Pillow（`python3-pil`）
- `wl-clipboard`（提供 `wl-copy`，没有时退回 GTK 剪贴板）

检查依赖：

```bash
python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Gst','1.0'); print('ok')"
```

## 安装

### 用 deb 包（推荐）

```bash
# 从 Releases 页面下载 shotx_<版本>_all.deb，然后：
sudo apt install ./shotx_0.9.1_all.deb
```

会自动补齐 GTK4 / PyGObject / GStreamer 等依赖，装完从应用菜单启动即可。
自己从源码打包：

```bash
./packaging/build_deb.py   # → dist/shotx_0.9.1_all.deb
./packaging/check_deb.py   # 校验清单、依赖、元数据与自检
```

其它渠道（Flatpak、Snap、PPA）的现状与卡点见
[docs/packaging.md](docs/packaging.md)。

### 从源码装到当前用户

```bash
./install.sh              # 安装到 ~/.local/share/shotx + ~/.local/bin/shotx
./install.sh --autostart  # 同时写入开机自启动
./install.sh --no-agent-skill  # 不装给 AI Agent 用的技能文件（见下）
```

安装脚本最后会自动跑一次 `--selftest`（纯逻辑，不弹窗）。它会写入：

- `~/.local/bin/shotx`
- `~/.local/share/shotx/`（代码）
- `~/.local/share/applications/io.github.shotx.ShotX.desktop`
- `~/.local/share/icons/hicolor/scalable/apps/io.github.shotx.ShotX.svg`
- `~/.agents/skills/shotx/SKILL.md`（给 AI Agent 的技能说明，`--no-agent-skill` 可跳过）

那个 skill 目录是 Claude Code / DeepSeek Harness 这类工具扫描的位置，
让 Agent 自己知道怎么调用 `shotx`、结果从哪读、命令丢了怎么装回来。
安装脚本只写 `SKILL.md` 这一个文件，不动同目录下的 `.skill-lock.json`
——那是 skill 管理器自己的台账。重复执行安装是幂等的。

窗口悬停识别的 GNOME Shell 扩展随应用一起安装；第一次启动 ShotX 时会
复制到 `~/.local/share/gnome-shell/extensions/`、写进 GNOME 的扩展启用
列表并尝试启用。Wayland 下新装扩展要**注销重登一次**才会被 Shell 扫描
到，重登后会自动加载；设置 › 截图里能看到当前状态。

GNOME 50 的 portal 要求 app id 与 desktop 条目一致，所以**请从应用菜单或 `~/.local/bin/shotx` 启动**；
直接从源码目录用 `python3 -m shotx` 运行时，portal 可能把你识别成终端，快捷键会记错应用。

卸载：

```bash
rm -rf ~/.local/share/shotx ~/.local/bin/shotx
rm -f ~/.local/share/applications/io.github.shotx.ShotX.desktop
rm -f ~/.config/autostart/io.github.shotx.ShotX.desktop
```

## 第一次使用

1. 打开「定格 ShotX」，主页会显示「完成系统集成」清单。
2. 点「授权屏幕」：系统会弹出共享选择器，勾选需要的屏幕并允许；之后本次登录内一般不再询问。
   （Wayland 不允许程序直接读屏，只能经 xdg-desktop-portal。）
3. 点「绑定快捷键」：在系统界面里确认 Ctrl+Alt+A 等键位；不满意可以点「修改」重绑。
4. 托盘需要 GNOME 的 AppIndicators 扩展；没有托盘时程序仍可通过快捷键和控制中心使用。

## 快捷键（默认）

| 动作 | 键位 |
|---|---|
| 选区截图 | `Ctrl+Alt+A` |
| 整屏截图 | `Print` |
| 录制 | `Ctrl+Alt+R` |
| 贴图（最近一张截图） | `Ctrl+Alt+P` |
| 重复上次区域 | `Ctrl+Alt+L` |
| 延时 3 秒截图 | `Ctrl+Alt+D` |

覆盖层内：

- `Enter` 进入标注 / 标注模式下保存；`Esc` 取消
- `Tab` 切换屏幕
- 方向键移动 1px，`Shift` + 方向键调整大小
- `Ctrl+Z` / `Ctrl+Shift+Z` 撤销 / 重做
- `Ctrl+C` 复制、`Ctrl+S` 保存、`Ctrl+P` 贴图
- 双击选区内部直接贴图

## 命令行

```bash
shotx                     # 打开控制中心
shotx --daemon            # 后台常驻（托盘 + 快捷键）
shotx --capture area      # 选区截图
shotx --capture screen    # 整屏截图
shotx --capture window    # 窗口截图（会打开系统窗口选择器）
shotx --capture last      # 重复上次区域
shotx --delay-capture     # 延时 3 秒截图
shotx --record            # 录制选区
shotx --settings          # 打开设置
shotx --pin-last          # 把最近一张截图贴到屏幕上
shotx --diagnose [--json] # 打印能力矩阵
shotx --selftest          # 无界面自检（不弹窗口、不触发授权）
shotx --quit              # 退出正在运行的实例
```

### 给脚本和 AI Agent 用

截图命令加 `--json` 就变成机器可读的：**标准输出只有一行 JSON**，
成功退出码 0，失败退出码非 0。

```console
$ shotx --capture screen --json
{"ok": true, "mode": "screen", "path": "/home/x/Pictures/ShotX/2026-12-14 11-20-01.png",
 "width": 1920, "height": 1080, "width_px": 1920, "height_px": 1080,
 "copied": false, "pinned": false}

$ shotx --capture window --json
{"ok": false, "mode": "window", "error": "窗口截图被取消"}
```

- `path` 是图真正存到哪，直接用这个字段，别假设目录（保存目录可配置）。
- 只支持 `screen` 和 `window`。`--capture area` 要人拖选区框，`--json` 会直接拒绝。
- `--diagnose --json` 也可以一起用；它不弹窗、不触发任何系统授权，适合做环境探测。
- 无图形会话、缺 XAUTHORITY 这类启动失败，同样会吐出 `{"ok": false, ...}`。

## 文件位置

- 配置：`~/.config/shotx/config.toml`（即时生效，原子写入）
- 日志：`~/.cache/shotx/shotx.log`（1 MB × 3 轮转）
- 默认保存目录：`~/Pictures/ShotX`
- 贴图位置记忆：`~/.cache/shotx/pins/*.json`
- 开机自启动：`~/.config/autostart/io.github.shotx.ShotX.desktop`

调试时设置 `SHOTX_DEBUG=1` 可以看 portal / GStreamer 的细节。

## Wayland 下的能力边界（不是 bug）

| 现象 | 原因 / 我们的处理 |
|---|---|
| 窗口悬停识别第一次没反应 | 扩展随应用安装，但 Wayland 下新装扩展通常要注销重登一次；设置 › 截图 里有状态 |
| 扩展没启用时，窗口截图仍弹系统选择器 | Wayland 不向普通应用暴露其他窗口的位置；扩展提供该能力，没启用时退回系统选择器 |
| 贴图窗口由 XWayland 子进程承载 | GNOME Wayland 没有客户端置顶协议；`_NET_WM_STATE_ABOVE` 会被 mutter 采纳 |
| 录制输出 `.mkv` 而不是 `.mp4` | 本机没有 `h264parse`，无法把 H.264 封装进 MP4；Matroska + H.264/AAC 是可直接播放的替代 |
| 跨屏不能一次拖选 | 一个 Wayland toplevel 不能跨输出；按屏切换（顶部「屏幕 1 / 2」或 `Tab`） |
| 窗口录制带黑边 / 画面被缩放 | 系统给窗口共享的是一块"开始共享那一刻大小的画布"，窗口只是画在左上角。录制开始时会抓一帧自动裁到窗口内容；如果录制过程中又改了窗口大小，画布不会跟着变，仍然会有偏差 |
| 第一次截图会弹系统授权 | portal 的安全模型；勾选「记住」后本次登录内一般不再问 |
| 托盘图标不出现 | 需要启用 GNOME 的 AppIndicators 扩展；设置页有一键启用按钮 |
| 系统声可能采不到 | portal 不保证提供扬声器监听；开关打开后会尝试 `@DEFAULT_MONITOR@`，失败会退回只录麦克风 |

## 验证状态

- `tests/` 下 106 个单元测试覆盖配置、命名、几何、标注渲染、录制管线、portal 参数、托盘图标、
  保存/最近/贴图状态等纯逻辑，全部通过。
- `shotx --selftest` 在本机 10/10 通过（配置、标注、录制管线、portal 参数、GStreamer 元素、
  剪贴板、portal 版本、X11 授权）。
- `./packaging/check_deb.py` 对 deb 产物全绿：60 个文件与源码逐字节一致、16 个运行时依赖
  在本机均已安装、50 个模块可 import、拆包后 `--version` 与 `--selftest` 正常。
- 真机交互（系统授权对话框、快捷键触发、实际录制播放、多屏 125% 观感）尚未由开发者验证，
  需要按 [docs/verification.md](docs/verification.md) 手动走一遍。
- 本仓库的开发过程中，曾因反复在自动化会话里拉起 GTK/X11 测试窗口导致一次桌面卡死；
  因此后续不再自动启动图形界面，并加入了 `SHOTX_SAFE_RENDER=1`、无 XAUTHORITY 直接拒绝启动等保护。

## 安全渲染 / 排障

如果桌面在使用过程中出现卡顿、黑屏、`libEGL`/`Zink` 报错，可以强制软件渲染：

```bash
SHOTX_SAFE_RENDER=1 shotx
```

它会设置 `GSK_RENDERER=cairo` 和 `GDK_DEBUG=gl-disable`，绕开 GL/EGL。
先看 `~/.cache/shotx/shotx.log`，再跑 `shotx --diagnose --json`，这两份信息足够定位大多数问题。

## 开发

```bash
./dev.sh                 # 从源码运行
PYTHONPATH=app python3 -m unittest discover -s tests -v
```

目录：

```
app/shotx/
  config.py paths.py geometry.py model.py imageio.py annotate.py
  portal/            # xdg-desktop-portal 封装（截图 / 录屏 / 快捷键 / 请求）
  capture.py         # 会话管理 + 取帧
  overlay/           # 选区覆盖层、标注编辑器、窗口标注、放大镜
  record.py record_pipeline.py hud_process.py
  pin_process.py x11.py gnome_shortcuts.py tray.py
  ui/                # 控制中心 / 设置 / 最近 / 关于 + 样式与图标
tests/               # 纯逻辑单测，不需要图形界面
tools/               # 开发辅助（覆盖层预览需要图形界面，默认不要自动跑）
data/                # 桌面条目 / AppStream / 图标 / man 页 / 启动器（打包用）
debian/              # 标准 debhelper 源包（PPA 用）
packaging/           # build_deb.py（免 root 构建）、check_deb.py（产物校验）
```

设计稿与预览图保留在 `design.html`、`.png/`，没有改动。

## 打码与隐私

- 打码现在是**不可逆随机块**：每块颜色由随机盐值决定，原图像素完全不参与输出，
  因此不存在“去像素化/AI 反推”的信号。代价是它看起来像灰阶噪声块，不再像原图。
- 想要干净、整洁的遮挡，请用工具条里的「遮挡」——100% 不透明实心色块。
- 遮挡/打码严格按标注顺序合成：后加的遮挡会盖住之前的文字、箭头等内容。

## 已知未完成 / 未验证

- 真机端到端：系统授权、快捷键实际触发、录制文件播放、贴图置顶在重启后的行为。
- 窗口截图和整屏录制的 HUD 位置在非主屏上的细节。
- 中文输入法在文字标注里的组合输入（GTK Entry 原生支持，但未实测）。
- 托盘菜单在 AppIndicators 扩展启用后的实际呈现。
