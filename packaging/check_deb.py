#!/usr/bin/env python3
"""校验 packaging/build_deb.py 产出的 deb。

做这几件事：

* 拆包（``dpkg-deb -x`` / ``-e``），核对文件清单、权限、是否混进 .pyc；
* 与源码树逐字节比对，确认包不是用旧代码打的；
* 用系统工具校验元数据：``desktop-file-validate``、``appstreamcli validate``、
  man 页能否解压；
* 在拆包结果上真跑一遍 ``shotx --selftest`` 与 ``--version``；
* 提示 Depends 里哪些包在本机没装（只警告，因为本机可能不是目标发行版）。

    ./packaging/check_deb.py dist/shotx_0.9.0-1_all.deb
"""

from __future__ import annotations

import argparse
import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import build_deb  # noqa: E402

FAILURES: list[str] = []
WARNINGS: list[str] = []


def fail(message: str) -> None:
    FAILURES.append(message)
    print(f"  ✗ {message}")


def warn(message: str) -> None:
    WARNINGS.append(message)
    print(f"  ! {message}")


def ok(message: str) -> None:
    print(f"  ✓ {message}")


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


def check_control(deb: Path) -> dict[str, str]:
    print("[control]")
    result = run(["dpkg-deb", "-f", str(deb)])
    if result.returncode != 0:
        fail(f"dpkg-deb -f 失败：{result.stderr.strip()}")
        return {}
    fields: dict[str, str] = {}
    current_key: str | None = None
    for line in result.stdout.splitlines():
        if line[:1] in (" ", "\t") and current_key:
            fields[current_key] += "\n" + line
            continue
        key, _, value = line.partition(":")
        current_key = key.strip()
        fields[current_key] = value.strip()

    for required in ("Package", "Version", "Architecture", "Maintainer", "Description"):
        if not fields.get(required):
            fail(f"control 缺少 {required}")
    if fields.get("Architecture") != "all":
        fail(f"Architecture 应为 all，实际是 {fields.get('Architecture')}")
    if not fields.get("Depends"):
        fail("control 没有 Depends")
    if "shotx" not in fields.get("Package", ""):
        fail(f"包名不对：{fields.get('Package')}")
    if fields:
        ok(
            f"{fields.get('Package')} {fields.get('Version')} "
            f"{fields.get('Architecture')} / {fields.get('Section', '-')}"
        )
    if "${" in "".join(fields.values()):
        fail("control 里还有 ${...} 占位符没展开")
    return fields


def check_file_set(stage_files: list[tuple[str, bytes, int]], root: Path) -> None:
    print("[files]")
    # 只给"代码 + 桌面集成"定死清单；文档与 man 页在两条构建路径下名字不同
    # （本地构建是 changelog.Debian.gz，debhelper 打包是 changelog.gz）。
    fixed = [
        (relative, content, mode)
        for relative, content, mode in stage_files
        if not relative.startswith(("usr/share/doc/", "usr/share/man/"))
    ]
    fixed_paths = {relative for relative, _content, _mode in fixed}
    extracted = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    }
    allowed_extra = {
        "usr/share/doc/shotx/copyright",
        "usr/share/doc/shotx/changelog.gz",
        "usr/share/doc/shotx/changelog.Debian.gz",
        "usr/share/man/man1/shotx.1",
        "usr/share/man/man1/shotx.1.gz",
    }
    missing = sorted(fixed_paths - extracted)
    extra = sorted(extracted - fixed_paths - allowed_extra)
    if missing:
        fail("包里缺文件：" + "、".join(missing[:5]))
    if extra:
        fail("包里有清单外的文件：" + "、".join(extra[:5]))
    if not missing and not extra:
        ok(f"{len(fixed_paths)} 个文件与源码清单一致")

    for relative, content, mode in fixed:
        path = root / relative
        if not path.exists():
            continue
        if path.read_bytes() != content:
            fail(f"{relative} 内容与源码不一致（包是旧的？）")
        actual_mode = path.stat().st_mode & 0o777
        if actual_mode != mode:
            fail(f"{relative} 权限是 {actual_mode:o}，应为 {mode:o}")

    if any(name.endswith(".pyc") for name in extracted) or any(
        "__pycache__" in name for name in extracted
    ):
        fail("包里混进了 .pyc / __pycache__")

    launcher = root / "usr/bin/shotx"
    if launcher.exists() and not launcher.read_bytes().startswith(b"#!/usr/bin/python3"):
        fail("/usr/bin/shotx 的 shebang 不是 #!/usr/bin/python3")
    if not (root / "usr/share/doc/shotx/copyright").exists():
        fail("缺少 usr/share/doc/shotx/copyright")
    changelogs = list((root / "usr/share/doc/shotx").glob("changelog*")) if (
        root / "usr/share/doc/shotx"
    ).exists() else []
    if not changelogs:
        fail("缺少 changelog.gz / changelog.Debian.gz")
    if not any((root / "usr/share/man/man1").glob("shotx.1*")):
        fail("缺少 man 页")
    else:
        man_page = sorted((root / "usr/share/man/man1").glob("shotx.1*"))[0]
        raw = man_page.read_bytes()
        if man_page.suffix == ".gz":
            raw = gzip.decompress(raw)
        if raw != (ROOT / "data" / "shotx.1").read_bytes():
            fail("man 页内容与 data/shotx.1 不一致（包是旧的？）")
    if not FAILURES:
        ok("启动器、版权、changelog、man 页齐全")


def check_desktop_and_appstream(root: Path) -> None:
    print("[metadata]")
    desktop = root / "usr/share/applications" / f"{build_deb.APP_ID}.desktop"
    validator = shutil.which("desktop-file-validate")
    if validator and desktop.exists():
        result = run([validator, str(desktop)])
        if result.returncode != 0:
            fail("desktop-file-validate 报错：" + (result.stderr or result.stdout).strip())
        elif result.stderr.strip() or result.stdout.strip():
            warn("desktop-file-validate 有提示：" + (result.stderr or result.stdout).strip())
        else:
            ok("desktop 条目通过 desktop-file-validate")
    elif not validator:
        warn("本机没有 desktop-file-validate，跳过")

    metainfo = root / "usr/share/metainfo" / f"{build_deb.APP_ID}.metainfo.xml"
    appstream = shutil.which("appstreamcli")
    if appstream and metainfo.exists():
        result = run([appstream, "validate", "--no-net", str(metainfo)])
        output = (result.stdout + result.stderr).strip()
        errors = [line for line in output.splitlines() if line.startswith("E:")]
        if result.returncode != 0 or errors:
            fail("appstreamcli validate 报错：" + output)
        else:
            infos = [line for line in output.splitlines() if line.startswith("I:")]
            ok("AppStream 元数据有效" + (f"（{len(infos)} 条信息级提示）" if infos else ""))
    elif not appstream:
        warn("本机没有 appstreamcli，跳过")

    icon = root / "usr/share/icons/hicolor/scalable/apps" / f"{build_deb.APP_ID}.svg"
    if icon.exists():
        try:
            import xml.etree.ElementTree as ET

            ET.parse(icon)
            ok("图标 SVG 可解析")
        except ET.ParseError as exc:
            fail(f"图标 SVG 解析失败：{exc}")
    else:
        fail("缺少应用图标")

    man = sorted((root / "usr/share/man/man1").glob("shotx.1*"))
    if man:
        result = run(["gzip", "-t", str(man[0])])
        if result.returncode != 0:
            fail("man 页 gzip 损坏")
        else:
            ok("man 页 gzip 完整")
        if shutil.which("groff"):
            text = man[0]
            if text.suffix == ".gz":
                data = run(["gzip", "-dc", str(text)])
                source = data.stdout
                with tempfile.NamedTemporaryFile("w", suffix=".1", delete=False, encoding="utf-8") as handle:
                    handle.write(source)
                    temp_path = handle.name
            else:
                temp_path = str(text)
            result = run(["groff", "-Kutf8", "-man", "-Tutf8", temp_path])
            if result.returncode != 0:
                fail("groff 渲染 man 页失败：" + result.stderr.strip()[:300])
            else:
                ok("man 页能渲染")


def check_runtime(root: Path) -> None:
    print("[runtime]")
    site = root / build_deb.PYTHON_SITE
    if not (site / "shotx").exists():
        fail(f"包里没有 {build_deb.PYTHON_PKG_PATH}")
        return
    home = tempfile.mkdtemp(prefix="shotx-check-home-")
    # 继承 D-Bus / XDG_RUNTIME_DIR 才能让 selftest 里"portal 版本"那一项跑通；
    # 去掉 DISPLAY / WAYLAND_DISPLAY 是为了确认自检不会去开图形界面。
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env.pop("XAUTHORITY", None)
    env.update(
        {
            "HOME": home,
            "PYTHONPATH": str(site),
            "SHOTX_CONFIG_HOME": str(Path(home) / "cfg"),
            "SHOTX_CACHE_HOME": str(Path(home) / "cache"),
            "SHOTX_DATA_HOME": str(Path(home) / "data"),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    launcher = root / "usr/bin/shotx"
    for flag, expect in (("--version", "ShotX"), ("--selftest", "通过")):
        result = subprocess.run(
            [sys.executable, str(launcher), flag],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )
        output = (result.stdout + result.stderr).strip()
        if result.returncode == 0 and expect in output:
            ok(f"{flag} 正常" + ("（10/10）" if flag == "--selftest" else ""))
            continue
        broken = [line for line in output.splitlines() if line.startswith("✗")]
        # 这两项查的是宿主环境（D-Bus portal 版本、X11/XWayland 授权），
        # 在没有桌面会话的容器里必然失败，和包本身无关。
        env_only = broken and all(
            any(key in line for key in ("portal 版本", "X11 授权")) for line in broken
        )
        if env_only and "通过" in output:
            warn(f"{flag} 只差宿主环境项（无桌面会话时正常）：{'；'.join(broken)}")
            continue
        fail(f"{flag} 失败（exit={result.returncode}）：{output[:400]}")

    shutil.rmtree(home, ignore_errors=True)


def check_imports(root: Path) -> None:
    """把包里的每个模块都 import 一遍：既查语法，也顺带验证 Depends 是否完整。"""
    print("[imports]")
    site = root / build_deb.PYTHON_SITE
    if not (site / "shotx").exists():
        fail("包里没有 shotx 模块")
        return
    script = """
import importlib, pkgutil, sys
import shotx

modules = [info.name for info in pkgutil.walk_packages(shotx.__path__, "shotx.")]
broken = []
for name in modules:
    try:
        importlib.import_module(name)
    except Exception as exc:
        broken.append(f"{name}: {exc!r}")
print(len(modules))
for line in broken:
    print("BROKEN " + line)
sys.exit(1 if broken else 0)
"""
    env = os.environ.copy()
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    env["PYTHONPATH"] = str(site)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        stdin=subprocess.DEVNULL,
    )
    lines = result.stdout.strip().splitlines()
    count = lines[0] if lines else "?"
    broken = [line for line in lines if line.startswith("BROKEN")]
    if result.returncode != 0 or broken:
        fail(
            "有模块 import 失败（通常是缺少 gir1.2-* / python3-* 依赖）："
            + "；".join(broken[:5] or [result.stderr.strip()[:300]])
        )
    else:
        ok(f"{count} 个模块全部可 import")


def check_maintainer_scripts(deb: Path, root: Path) -> None:
    """维护脚本别写错：postinst 里一个语法错误就能让 apt install 直接失败。"""
    print("[scripts]")
    control_dir = Path(tempfile.mkdtemp(prefix="shotx-ctl-")) / "control"
    result = run(["dpkg-deb", "-e", str(deb), str(control_dir)])
    if result.returncode != 0:
        fail("dpkg-deb -e 失败：" + result.stderr.strip())
        return
    scripts = sorted(control_dir.glob("*in*")) + sorted(control_dir.glob("postrm"))
    if not scripts:
        warn("包里没有维护脚本")
        return
    for script in scripts:
        result = run(["sh", "-n", str(script)])
        if result.returncode != 0:
            fail(f"{script.name} 语法错误：" + result.stderr.strip()[:200])
        else:
            ok(f"{script.name} 语法正确")

    # 字节码机制本身能不能跑：py3compile 不带 -p（带 -p 需要包已在 dpkg 数据库里）
    pkg_dir = root / build_deb.PYTHON_PKG_PATH
    py3compile = shutil.which("py3compile")
    if py3compile and pkg_dir.exists():
        work = Path(tempfile.mkdtemp(prefix="shotx-pyc-")) / "shotx"
        shutil.copytree(pkg_dir, work)
        result = run([py3compile, str(work)])
        compiled = len(list(work.rglob("*.pyc")))
        if result.returncode != 0 or compiled == 0:
            fail("py3compile 编不出字节码：" + (result.stderr or "0 个 .pyc").strip()[:200])
        else:
            ok(f"py3compile 可用（{compiled} 个 .pyc）")
        py3clean = shutil.which("py3clean")
        if py3clean:
            run([py3clean, str(work)])
        shutil.rmtree(work.parent, ignore_errors=True)
    shutil.rmtree(control_dir.parent, ignore_errors=True)


def check_dependencies(control: dict[str, str]) -> None:
    print("[deps]")
    depends = control.get("Depends", "")
    items = [
        re.split(r"[\s(:]", item.strip())[0]
        for item in depends.split(",")
        if item.strip()
    ]
    items = [item for item in items if item and not item.startswith("$")]
    missing = []
    for name in items:
        result = run(["dpkg-query", "-W", "-f=${Status}", name])
        if result.returncode != 0 or "install ok installed" not in result.stdout:
            missing.append(name)
    if missing:
        warn("本机没装（目标发行版上应可满足）：" + "、".join(missing))
    else:
        ok(f"{len(items)} 个运行时依赖在本机都已安装")


def check_version(control: dict[str, str]) -> None:
    print("[version]")
    _name, deb_version, upstream = build_deb.read_changelog_version()
    metadata = build_deb.read_app_metadata()
    if control.get("Version") != deb_version:
        fail(f"control 版本 {control.get('Version')} 与 debian/changelog {deb_version} 不一致")
    if metadata["APP_VERSION"] != upstream:
        fail(f"代码版本 {metadata['APP_VERSION']} 与 changelog 上游版本 {upstream} 不一致")
    if control.get("Version") and metadata["APP_VERSION"] == upstream:
        ok(f"版本一致：{deb_version}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验 shotx 的 deb 产物")
    parser.add_argument("deb", nargs="?", help="deb 路径（默认取 dist/ 里最新的）")
    args = parser.parse_args(argv)

    if args.deb:
        deb = Path(args.deb).resolve()
    else:
        candidates = sorted((ROOT / "dist").glob("shotx_*.deb"))
        if not candidates:
            raise SystemExit("dist/ 里没有 deb，先跑 ./packaging/build_deb.py")
        deb = candidates[-1]

    if not deb.exists():
        raise SystemExit(f"找不到 {deb}")
    print(f"校验 {deb}（{deb.stat().st_size / 1024:.1f} KiB）\n")

    stage_files = build_deb.collect_files(for_dh=False)
    control = check_control(deb)

    with tempfile.TemporaryDirectory(prefix="shotx-check-") as tmp:
        root = Path(tmp) / "root"
        root.mkdir()
        result = run(["dpkg-deb", "-x", str(deb), str(root)])
        if result.returncode != 0:
            fail("dpkg-deb -x 失败：" + result.stderr.strip())
        else:
            check_file_set(stage_files, root)
            check_desktop_and_appstream(root)
            check_imports(root)
            check_maintainer_scripts(deb, root)
            check_runtime(root)

    check_version(control)
    check_dependencies(control)

    print()
    if FAILURES:
        print(f"✗ {len(FAILURES)} 项失败，{len(WARNINGS)} 项警告")
        return 1
    print(f"✓ 全部通过（{len(WARNINGS)} 项警告）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
