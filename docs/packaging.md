# 打包与分发

这份文档说明「定格 ShotX」怎么变成用户能直接装的东西，以及每条渠道的
现实代价。结论先说：

> 当前决定：**这一版只发 deb**。Flatpak / Snap / PPA 的可行性与卡点写在下面备查，
> 需要时再动手，代码里没有为它们留半成品。

| 渠道 | 状态 | 适合谁 |
|---|---|---|
| **deb 二进制包** | ✅ 已可构建、已校验 | Ubuntu / Debian 用户，一条 `apt install ./shotx_*.deb` |
| **apt 源（PPA 或自建仓库）** | 🟡 `debian/` 已备好，需要你的账号 | 想做成"装一次、以后自动升级" |
| **Flatpak / Flathub** | 🟡 manifest 待写，卡在 app id | 已经在用 Flatpak 的用户，跨发行版 |
| **Snap** | 🔴 有硬卡点，见下文 | 见下文 |
| AppImage | ⚪ 不推荐 | — |

为什么 deb 是主渠道，不是"顺手做一个"：这个程序是纯 Python + 系统
GTK4 / GStreamer / PyGObject，一个字都不用编。deb 直接复用发行版里
那套库，包体 92 KB；换成 Flatpak 或 Snap，得把 GNOME runtime、Python
gi、整套 GStreamer 插件一起塞进沙箱，包体直接上到两三百 MB。

---

## 一、deb（已完成）

### 产物

```
dist/shotx_0.9.1_all.deb     # 92 KB，Architecture: all，装一次全平台通用
dist/SHA256SUMS
```

包内布局：

| 路径 | 内容 |
|---|---|
| `/usr/bin/shotx` | 启动器（`#!/usr/bin/python3`） |
| `/usr/lib/python3/dist-packages/shotx/` | Python 模块本体 |
| `/usr/share/applications/io.github.shotx.ShotX.desktop` | 桌面条目 |
| `/usr/share/icons/hicolor/scalable/apps/io.github.shotx.ShotX.svg` | 图标 |
| `/usr/share/metainfo/io.github.shotx.ShotX.metainfo.xml` | AppStream 元数据 |
| `/usr/share/man/man1/shotx.1.gz` | man 页 |
| `/usr/share/doc/shotx/{copyright,changelog.Debian.gz}` | 版权与变更 |

几个不显眼但必须这么做的决定：

1. **模块装到 `dist-packages`，不是自建目录。** 贴图窗口和录制计时条是
   用 `sys.executable -m shotx` 拉起来的子进程；装到别处就得给每个子进程
   补 `PYTHONPATH`，等于给打包埋一个只在录屏时才炸的坑。
2. **`Architecture: all`。** 没有二进制、没有编译产物，一套包通吃 amd64/arm64。
3. **不自己写 `postinst` 装图标缓存。** `/usr/share/applications` 与
   `/usr/share/icons/hicolor` 有 `desktop-file-utils`、`hicolor-icon-theme`
   自带的 dpkg trigger，装上就生效。
4. **`postinst` 只做一件事：`py3compile`。** 策略不允许把 `.pyc` 打进包里，
   字节码必须装机后再编。

### 构建（本机，免 root）

本机没有 `dpkg-dev` / `debhelper`，也没有 root，所以打包脚本不依赖它们，
只用 `tarfile` + `ar` + `dpkg-deb`：

```bash
./packaging/build_deb.py          # → dist/shotx_0.9.1_all.deb
./packaging/check_deb.py          # 校验：清单、权限、元数据、import、selftest
```

`build_deb.py` 直接读 `debian/control`、`debian/changelog`、`app/shotx/__init__.py`，
所以版本号只有一处要改。

### 校验（check_deb.py 做什么）

- `dpkg-deb -f/-x` 拆包，逐个文件与源码树比字节，防止拿旧代码打包；
- 权限、属主、有没有混进 `__pycache__`；
- `desktop-file-validate`、`appstreamcli validate`、`groff` 渲染 man 页；
- 把包里 50 个模块全部 `import` 一遍 —— 这一步顺带验证了 `Depends` 写全没有；
- 在拆包结果上真跑 `shotx --version` 与 `shotx --selftest`（10 项）；
- 核对 `Depends` 里每个包在本机是否装得上。

当前状态：**全部通过**，16 个运行时依赖在本机均已安装。

### 安装 / 卸载

```bash
sudo apt install ./dist/shotx_0.9.1_all.deb   # apt 会自动补齐依赖
sudo apt remove shotx
```

如果之前用 `./install.sh` 装过用户级版本，先清掉，否则会"装了新版却还跑旧版"
（`~/.local/bin` 在 `PATH` 里排在 `/usr/bin` 前面，用户级 desktop 条目也会
盖掉系统条目）：

```bash
rm -rf ~/.local/share/shotx ~/.local/bin/shotx
rm -f ~/.local/share/applications/io.github.shotx.ShotX.desktop
```

特权要求：包本身不碰 `/etc`、不注册服务、不建系统用户，`postinst` 只跑一次
`py3compile`，卸载即可还原。

> ⚠️ 本开发容器没有 root（`sudo` 被 `no_new_privs` 挡住），所以"真装一遍"
> 这一步只能由你在桌面机器上做。打包脚本能保证的是：文件清单、依赖、
> 元数据、模块可导入、自检通过。

### 正式源包（PPA / Launchpad）

`debian/` 是标准 debhelper 源包（`3.0 (native)`，`dh-python`），
`debian/rules` 复用同一个文件清单：

```bash
dpkg-buildpackage -us -uc -b        # 需要 dpkg-dev + debhelper + dh-python
lintian ../shotx_0.9.1_all.changes
debuild -S -sa                      # 打源码包传 Launchpad
dput ppa:<你的账号>/shotx ../shotx_0.9.1_source.changes
```

CI 里已经跑这条路径（`.github/workflows/package.yml`），本机不装 debhelper
也能在图里验证。

---

## 二、Snap：能上，但不该先上

### 卡在哪

程序对 portal 的依赖比一般应用重，三个接口全用：`Screenshot`、`ScreenCast`、
`GlobalShortcuts`，并且启动时会调用
`org.freedesktop.host.portal.Registry.Register`，把宿主 app id 注册成
`io.github.shotx.ShotX`（见 `app/shotx/launcher.py` 开头那段注释，这是
GNOME 50 下快捷键能记在正确应用名下的前提）。

在 strict snap 里：

1. **app id 冲突。** portal 认的是 snap 的 apparmor 标签（形如
   `snap.shotx.shotx`），不是我们注册的反向域名 id。Register 那一步要么被拒、
   要么被忽略，结果是快捷键绑定、屏幕共享授权都记在另一个名字下。
2. **截图文件的去向。** Screenshot portal 返回的是一个文件 URI。strict 沙箱
   里只能读到挂进沙箱的路径（FileChooser portal 的文件会挂到
   `/run/user/<uid>/doc/`，Screenshot 走的是不是同一条路要实测）。
3. **保存目录与自启动。** `~/Pictures/ShotX` 需要 `home` 接口；开机自启动在
   snap 里要另写一份 `snap run` 的 autostart 条目，和现在的
   `~/.config/autostart/io.github.shotx.ShotX.desktop` 逻辑不一样。
4. **体积。** 得带 GNOME 扩展提供的 GTK4 + Python gi + GStreamer 插件。

同类工具的现实情况可以参考：Flameshot 的 snap 是 **classic** 模式；
2026 年 3 月还有个截图工具（aurora-screenshots）在论坛提交 classic 申请，
理由就是"X11 全局热键和截图在严格沙箱里做不到"。

### 两条路

- **strict（推荐先试）**：写 `snap/snapcraft.yaml`，`base: core24`，
  用 `gnome` 扩展，接口 `wayland, x11, desktop, home, audio-record, pipewire,
  gsettings, screen-inhibit-control`。需要在代码里加一个"是不是 snap 里跑"
  的分支（`os.environ.get("SNAP")`），跳过 Register、改用 snap 自己的 app id。
  改完必须在真机 `snapcraft pack` + `snap install --dangerous` 实测三个 portal。
- **classic**：不用改代码，但要到 forum.snapcraft.io 发帖申请，人工审核，
  周期不定；审核通过后才能在商店发布。

### 结论

snap 不是"打个包就完事"，它要改应用代码 + 真机验证 + 可能的商店审核。
等你确认要走这条，我再动手；顺序上建议排在 Flatpak 之后。

---

## 三、Flatpak：技术上最顺，但有个 id 门槛

Flatpak 的 portal 支持是原生的（portal 本来就是 Flatpak 项目搞出来的），
所以 `Screenshot` / `ScreenCast` / `GlobalShortcuts` 这套用法在 Flatpak 里
是"正常路径"，比 snap 省事得多。

manifest 大致长这样（还没落地）：

```yaml
app-id: io.github.shotx.ShotX
runtime: org.gnome.Platform
runtime-version: "48"
sdk: org.gnome.Sdk
command: shotx

finish-args:
  - --socket=wayland
  - --socket=fallback-x11
  - --share=ipc
  - --device=dri
  - --socket=pulseaudio
  - --talk-name=org.freedesktop.portal.Desktop
  - --talk-name=org.kde.StatusNotifierWatcher
  - --filesystem=xdg-pictures/ShotX
  - --filesystem=xdg-config/autostart:create
```

**门槛**：Flathub 要求 app id 能对应到真实的 GitHub 账号或域名。
仓库在 `xiguazhiPrince/shotX`，但 id 是 `io.github.shotx.ShotX` ——
`shotx` 这个账号不是你的，所以提审会被退回。两条解法：

1. 把 id 改成 `io.github.xiguazhiprince.ShotX`。代价：portal 的快捷键记账
   按 app id 走，改完已绑定的快捷键要重绑一次；desktop 条目、图标名、
   `StartupWMClass` 一起改。改动面不小，但一次性。
2. 你有 `shotx.dev` / `shotx.io` 之类域名的话，用 `dev.shotx.ShotX` 这类 id，
   Flathub 会给你一个 DNS TXT 验证。

---

## 四、给用户的三行安装说明（README 用）

```bash
# Ubuntu / Debian
sudo apt install ./shotx_0.9.1_all.deb
shotx --selftest
```

---

## 五、自动发布（打 tag 就发）

推一个 `v*` 标签，GitHub Actions 会自动跑完测试、打两个包、校验、发 Release：

```bash
git tag v0.9.1
git push origin v0.9.1
```

发布前会依次卡这几道关，任何一道不过都不会发：

1. 三个打包 job 全绿（单测、免 root 构建、debhelper 构建 + lintian）；
2. `packaging/check_version.py`：tag 必须等于 `v` + 版本号，且
   `app/shotx/__init__.py`、`debian/changelog`、metainfo 三处版本一致；
3. 对 debhelper 打的包再跑一次 `check_deb.py`（和 ship 出去的完全是同一个文件）。

Release 里挂的资产：`shotx_<版本>_all.deb`、`SHA256SUMS`、`.changes`、
`.buildinfo`（后两个是构建溯源，lintian 和 Launchpad 都用得上）。

预发布用 `~`，不要用连字符 —— native 包的版本里不能有连字符：

```bash
# 版本号写 0.9.1~rc1，tag 也写 v0.9.1~rc1，会自动标成 Pre-release
git tag v0.9.1~rc1
```

想重发同一个版本，直接删 Release 和 tag 再推一次比较省事；改版本号更干净。

## 六、发布检查清单

- [ ] `app/shotx/__init__.py` 的 `APP_VERSION`、`debian/changelog` 首行、
      metainfo 里的 `<release>` 三处版本一致
- [ ] `./packaging/build_deb.py && ./packaging/check_deb.py` 全绿
- [ ] `PYTHONPATH=app python3 -m unittest discover -s tests` 全绿
- [ ] 真机装一遍：`sudo apt install ./dist/shotx_*.deb`，从菜单启动，
      走 `docs/verification.md` 的清单
- [ ] `git tag v<version> && git push origin v<version>`，等 Actions 发 Release
- [ ] Release 出来以后，下载附件在干净机器上装一遍（CI 只能验证到"包是完整的"）

## 七、产物在哪

| 触发 | 产物 | 位置 |
|---|---|---|
| push main / PR | 两个 deb + 校验和 | Actions run 的 artifact（要登录、90 天过期） |
| push `v*` tag | deb + SHA256SUMS + 源码包信息 | GitHub Release（长期、免登录） |

artifact 是给 CI 和临时取包用的；真正给用户装的是 Release 里那一份。
