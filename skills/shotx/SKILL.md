---
name: shotx
description: Take screenshots and screen recordings on Linux (GNOME / Wayland) with the shotx CLI. Use when you need a picture of the user's screen, want to capture a window, check whether screenshot capture works on this machine, or reinstall shotx after the command went missing. Covers unattended capture via `shotx --capture ... --json`, which returns the saved file path so you can use the image directly.
---

# shotx —— 截图 / 录屏

`shotx`（全名「定格 ShotX」）是装在 `/usr/bin/shotx` 或 `~/.local/bin/shotx` 的
Linux 截图工具。它依赖正在运行的图形会话（Wayland 或 X11），**在纯服务器上跑不了**。

本文档只讲命令行怎么被脚本和 AI Agent 使用。界面操作、快捷键、标注功能是给人用的，
不在这里展开。

## 先做一次环境探测

```bash
command -v shotx || echo "没装"
shotx --diagnose --json
```

`--diagnose --json` **完全不弹窗、不触发任何系统授权**，可以放心调用。
它会返回本机的能力矩阵（portal 版本、GStreamer 元素、快捷键后端等），
用来看清这台机器到底支不支持截图，再决定要不要往下走。

## 无人值守截图（推荐用法）

```bash
shotx --capture screen --json   # 截整屏
shotx --capture window --json   # 截某个窗口
```

成功时 **标准输出只有一行 JSON**，退出码 0：

```json
{"ok": true, "mode": "screen", "path": "/home/x/Pictures/ShotX/2026-12-14 11-20-01.png",
 "width": 1920, "height": 1080, "width_px": 1920, "height_px": 1080,
 "copied": false, "pinned": false}
```

- `path` 就是刚存的图片文件，直接拿去用（发消息、读像素、贴进文档都行）。
- `width` / `height` 是图片的实际像素尺寸。
- `copy` / `pin` 默认关闭，除非用户在配置里改过。

失败时同样是一行 JSON，**但退出码非 0**：

```json
{"ok": false, "mode": "screen", "error": "没有拿到画面"}
```

解析要点：先看退出码，再用 `json.loads` 读 `ok` 字段。别只信 stdout 有没有内容。

### `--capture area` 不要用

```bash
shotx --capture screen --json   # ✅ 无人值守
shotx --capture area   --json   # ❌ 会立刻报错退出
```

`area`（选区截图）需要人在屏幕上拖一个框，Agent 调它只会卡住。
`--json` 会直接拒绝它并在 `error` 里说明原因。要选区就让用户自己按快捷键
`Ctrl+Alt+A`，或者用 `--capture last` 重复上一次的区域（那个不需要拖框，
但前提是用户之前手动框选过一次）。

### 第一次调用可能要人点一下

Wayland 的安全模型规定屏幕内容不能随便读。第一次 `--capture` 时，
系统可能弹出一个「允许共享屏幕 / 允许截图」的对话框。

- 如果是系统截图接口（默认 `use_screenshot_api = true`），通常**不需要人点**。
- 如果弹出了对话框，**调用会挂在这里等人操作**。不要无限等待，先告诉用户：
  「屏幕上弹了一个授权框，请点允许」。

## 其他常用命令

```bash
shotx --version              # 打印版本
shotx --selftest             # 无界面自检，不弹窗、不触发授权
shotx --diagnose             # 能力矩阵（人读版）
shotx --diagnose --json      # 能力矩阵（机器读版）
shotx --recent               # 打开「最近保存」窗口（会弹 GUI，给人用）
shotx --quit                 # 退出正在运行的实例
```

以下命令**都会弹出 GUI**，给用户用，Agent 不要调用：

| 命令 | 会做什么 |
|---|---|
| `shotx` | 打开控制中心窗口 |
| `shotx --settings` | 打开设置页 |
| `shotx --recent` | 打开最近保存列表 |
| `shotx --pin-file FILE` | 把图片钉在屏幕最上层 |
| `shotx --pin-last` | 把最近一张截图钉在屏幕上 |
| `shotx --record` | 开始录屏（会停下等人框选） |
| `shotx --delay-capture` | 延时 3 秒截图 |

## 图存在哪里

默认是 `~/Pictures/ShotX/`，但**可以在配置里改**，所以不要硬编码这个路径——
请以 `--json` 返回的 `path` 为准。

想知道当前配置，直接读配置文件：

```bash
cat ~/.config/shotx/config.toml
```

## 出错了怎么看

```bash
tail -50 ~/.cache/shotx/shotx.log      # 日志，1 MB × 3 轮转
shotx --diagnose --json                # 能力矩阵
```

常见失败原因：

| `error` 里出现 | 含义 | 怎么办 |
|---|---|---|
| `没有可用的图形会话` | 不是在桌面会话里跑的 | 需要在用户登录的桌面终端里跑 |
| `XAUTHORITY` | X11 下缺授权文件 | 在桌面终端里跑，别从 SSH 里调 |
| `授权被取消` / `授权` | 用户没点允许，或点了拒绝 | 让用户重新触发一次 |
| `目录没有写入权限` | 保存目录不可写 | 换个保存目录，或看日志确认具体路径 |
| `上一次截图还没完成` | 有另一路截图正卡在授权框上 | 等它结束，或 `shotx --quit` 后重试 |
| `还没有记录上次区域` | `--capture last` 没有前置数据 | 让用户先手动框选一次 |

## 命令没了怎么重装

`shotx` 不在 `$PATH` 里时，按下面顺序来。**先确认用户是不是真的要装**
——重装会覆盖 `~/.local/share/shotx` 下的代码。

### 1. 先试 deb 包（Ubuntu / Debian，推荐）

从 GitHub Releases 拿最新版：

<https://github.com/xiguazhiPrince/shotX/releases>

```bash
# 下载对应版本的包（把 0.9.1 换成 Release 页面上最新的版本号）
wget https://github.com/xiguazhiPrince/shotX/releases/download/v0.9.1/shotx_0.9.1_all.deb
sudo apt install ./shotx_0.9.1_all.deb
```

如果那个确切版本号已经不在了，先看一眼有哪些版本再决定下哪个：

```bash
curl -sSL https://github.com/xiguazhiPrince/shotX/releases | grep -o 'releases/tag/[^"]*' | sort -u
```

`apt` 会自动补齐 GTK4 / PyGObject / GStreamer 依赖。装完验证：

```bash
shotx --version && shotx --selftest
```

### 2. 从源码装到当前用户（没有 sudo 权限时）

```bash
git clone https://github.com/xiguazhiPrince/shotX.git
cd shotX
./install.sh              # 装到 ~/.local/share/shotx + ~/.local/bin/shotx
./install.sh --autostart  # 顺带写入开机自启动
```

前提：`python3 -c "import gi; gi.require_version('Gtk','4.0')"` 能过。

如果从这台机器访问 GitHub 很慢或直接超时（很常见），**别在这里耗时间**：
直接从 Releases 下载 deb 更快，或者走第 3 条。

### 3. 网络不通的时候

如果拿不到 GitHub，问用户要现成的安装包，拿到后：

```bash
sudo apt install ./shotx_*_all.deb
```

### 重装之后

`install.sh` 会重新写入 `~/.agents/skills/shotx/SKILL.md`，本文件会自动更新。

第一次从应用菜单启动 ShotX 时，它会自动装一个 GNOME Shell 扩展（用于悬停识别窗口）。
Wayland 下新装的扩展**要注销重登一次**才会加载，这期间窗口截图会退回系统选择器，
功能不受影响。

## 别做的事

- 不要在没有图形会话的环境（CI、SSH、Docker）里调用 `--capture`，只会得到
  `没有可用的图形会话`。
- 不要用 `--capture area`：它必然卡住等人。
- 不要假设图存在 `~/Pictures/ShotX`：以 `path` 字段为准。
- 不要反复轮询 `--capture` 来「刷新画面」：每次都是一次完整的系统授权请求。
