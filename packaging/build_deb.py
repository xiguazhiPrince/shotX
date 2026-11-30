#!/usr/bin/env python3
"""构建 / 暂存「定格 ShotX」的 deb 安装包。

这个脚本有两条用途，用的是同一份文件清单：

1. **本地免 root 构建**（默认）：只用 ``tarfile``、``ar``、``dpkg-deb``，
   不需要 dpkg-dev、debhelper、fakeroot，也不需要 sudo。
   产物是可直接 ``sudo apt install ./dist/shotx_*.deb`` 的二进制包。

    ./packaging/build_deb.py

2. **给 debian/rules 复用**：把同一棵树暂存到 ``debian/shotx``，
   再交给官方 debhelper（dh_python3 / dh_installchangelogs 等）打包。

    ./packaging/build_deb.py --stage-dir debian/shotx --for-dh

两条路径共用 ``FILES`` 与 ``debian/control``，避免清单漂移。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app" / "shotx"
DATA_DIR = ROOT / "data"
DEBIAN_DIR = ROOT / "debian"

APP_ID = "io.github.shotx.ShotX"
PYTHON_SITE = "usr/lib/python3/dist-packages"
PYTHON_PKG_PATH = f"{PYTHON_SITE}/shotx"
PACKAGE = "shotx"

POSTINST = """#!/bin/sh
set -e

if [ "$1" = "configure" ] && command -v py3compile >/dev/null 2>&1; then
    # 字节码只是启动优化，编不出来不该让安装失败。
    py3compile -p shotx /usr/lib/python3/dist-packages/shotx || true
fi

exit 0
"""

POSTRM = """#!/bin/sh
set -e

if command -v py3clean >/dev/null 2>&1; then
    py3clean -p shotx /usr/lib/python3/dist-packages/shotx || true
fi

exit 0
"""


# --------------------------------------------------------------------------
# 元数据
# --------------------------------------------------------------------------


def read_app_metadata() -> dict[str, str]:
    """从 app/shotx/__init__.py 读取 APP_ID / APP_NAME / APP_VERSION。"""
    text = (APP_DIR / "__init__.py").read_text(encoding="utf-8")
    found: dict[str, str] = {}
    for key in ("APP_ID", "APP_NAME", "APP_SHORT_NAME", "APP_VERSION"):
        match = re.search(rf'^{key}\s*=\s*"([^"]+)"', text, re.MULTILINE)
        if not match:
            raise SystemExit(f"app/shotx/__init__.py 里找不到 {key}")
        found[key] = match.group(1)
    return found


def read_changelog_version() -> tuple[str, str, str]:
    """返回 (包名, 完整版本, 上游版本)，例如 ('shotx', '0.9.0-1', '0.9.0')。"""
    text = (DEBIAN_DIR / "changelog").read_text(encoding="utf-8")
    first = text.splitlines()[0]
    match = re.match(r"^(\S+) \(([^)]+)\)", first)
    if not match:
        raise SystemExit(f"debian/changelog 第一行格式不对：{first!r}")
    name, version = match.group(1), match.group(2)
    upstream = version.split("-")[0] if "-" in version else version
    return name, version, upstream


def parse_control_fields() -> list[list[tuple[str, str]]]:
    """把 debian/control 解析成 [[(字段, 值)], ...]，值保留原始折行。"""
    paragraphs: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    for line in (DEBIAN_DIR / "control").read_text(encoding="utf-8").splitlines():
        if line.strip() == "":
            if current:
                paragraphs.append(current)
                current = []
            continue
        if line[:1] in (" ", "\t") and current:
            key, value = current[-1]
            current[-1] = (key, value + "\n" + line)
            continue
        key, _, value = line.partition(":")
        current.append((key.strip(), value.lstrip()))
    if current:
        paragraphs.append(current)
    return paragraphs


_RELATION_FIELDS = {"Depends", "Recommends", "Suggests", "Provides", "Conflicts", "Breaks"}


def _clean_relations(value: str) -> str:
    """去掉 ${misc:Depends} 这类由 debhelper 展开的占位符，并重新折行。"""
    items = [
        item.strip()
        for item in re.split(r",\s*", value.replace("\n", " "))
        if item.strip()
    ]
    items = [item for item in items if "${" not in item]
    if not items:
        return ""
    return ",\n ".join(items)


def binary_control(version: str, installed_size: int) -> str:
    """用 debian/control 里的二进制段生成 .deb 的 control 文件。"""
    source_fields: dict[str, str] = {}
    stanza: list[tuple[str, str]] | None = None
    paragraphs = parse_control_fields()
    if paragraphs:
        source_fields = dict(paragraphs[0])
    for paragraph in paragraphs:
        if any(key == "Package" for key, _value in paragraph):
            stanza = paragraph
            break
    if stanza is None:
        raise SystemExit("debian/control 里没有二进制包段（Package: ...）")

    fields: dict[str, str] = {}
    for key, value in stanza:
        if key in _RELATION_FIELDS:
            value = _clean_relations(value)
            if not value:
                continue
        fields[key] = value

    if "Package" not in fields or "Section" not in fields:
        raise SystemExit("debian/control 的二进制段缺少 Package 或 Section 字段")
    # dpkg 要求 .deb 的 control 自带 Maintainer；二进制段通常省略，从源码段继承。
    for key in ("Maintainer", "Homepage"):
        if not fields.get(key) and source_fields.get(key):
            fields[key] = source_fields[key]

    ordered = ["Package", "Version", "Architecture", "Section", "Priority", "Maintainer",
               "Installed-Size", "Depends", "Recommends", "Suggests", "Homepage",
               "Description"]
    fields.update(
        {
            "Version": version,
            "Architecture": "all",
            "Installed-Size": str(installed_size),
        }
    )
    out = [f"{key}: {fields[key]}" for key in ordered if fields.get(key)]
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# 文件清单
# --------------------------------------------------------------------------


def _python_module_files() -> list[tuple[str, bytes, int]]:
    files: list[tuple[str, bytes, int]] = []
    for path in sorted(APP_DIR.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        relative = path.relative_to(APP_DIR).as_posix()
        files.append(
            (f"{PYTHON_PKG_PATH}/{relative}", path.read_bytes(), 0o644)
        )
    return files


def collect_files(*, for_dh: bool) -> list[tuple[str, bytes, int]]:
    """返回 (安装路径, 内容, 权限) 列表；路径不带前导斜杠。

    ``for_dh`` 为真时交给 debhelper 处理文档与压缩：copyright、changelog、
    man 页不在这里生成，避免与 dh_installdocs / dh_installchangelogs /
    dh_compress 重复安装。
    """
    files: list[tuple[str, bytes, int]] = [
        ("usr/bin/shotx", (DATA_DIR / "shotx-launcher").read_bytes(), 0o755),
        (
            f"usr/share/applications/{APP_ID}.desktop",
            (DATA_DIR / f"{APP_ID}.desktop").read_bytes(),
            0o644,
        ),
        (
            f"usr/share/icons/hicolor/scalable/apps/{APP_ID}.svg",
            (DATA_DIR / f"{APP_ID}.svg").read_bytes(),
            0o644,
        ),
        (
            f"usr/share/metainfo/{APP_ID}.metainfo.xml",
            (DATA_DIR / f"{APP_ID}.metainfo.xml").read_bytes(),
            0o644,
        ),
    ]
    files.extend(_python_module_files())

    man_text = (DATA_DIR / "shotx.1").read_bytes()
    if for_dh:
        files.append(("usr/share/man/man1/shotx.1", man_text, 0o644))
    else:
        compressed = gzip.compress(man_text, compresslevel=9, mtime=0)
        files.append(("usr/share/man/man1/shotx.1.gz", compressed, 0o644))

    if not for_dh:
        files.append(
            ("usr/share/doc/shotx/copyright", (DEBIAN_DIR / "copyright").read_bytes(), 0o644)
        )
        changelog = (DEBIAN_DIR / "changelog").read_bytes()
        files.append(
            (
                "usr/share/doc/shotx/changelog.Debian.gz",
                gzip.compress(changelog, compresslevel=9, mtime=0),
                0o644,
            )
        )
    return files


def stage(dest: Path, *, for_dh: bool) -> list[tuple[str, bytes, int]]:
    files = collect_files(for_dh=for_dh)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    for relative, content, mode in files:
        target = dest / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(mode)
    return files


# --------------------------------------------------------------------------
# 归档
# --------------------------------------------------------------------------


def _source_date_epoch() -> int:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        return int(epoch)
    stamps = [p.stat().st_mtime for p in (APP_DIR).rglob("*.py")]
    stamps += [(DEBIAN_DIR / "changelog").stat().st_mtime]
    stamps += [p.stat().st_mtime for p in DATA_DIR.iterdir() if p.is_file()]
    return int(max(stamps))


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes, mode: int, mtime: int) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = mtime
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.type = tarfile.REGTYPE
    archive.addfile(info, io.BytesIO(data))


def _add_dir(archive: tarfile.TarFile, name: str, mtime: int) -> None:
    info = tarfile.TarInfo(name)
    info.size = 0
    info.mode = 0o755
    info.mtime = mtime
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.type = tarfile.DIRTYPE
    archive.addfile(info, io.BytesIO())


def _write_tar_xz(path: Path, entries: list[tuple[str, bytes | None, int]], mtime: int) -> None:
    """``entries`` 里的 None 表示目录。"""
    with tarfile.open(path, mode="w:xz", preset=9) as archive:
        for name, data, mode in entries:
            if data is None:
                _add_dir(archive, name, mtime)
            else:
                _add_bytes(archive, name, data, mode, mtime)


def _dir_entries(files: list[tuple[str, bytes, int]]) -> list[str]:
    dirs: set[str] = set()
    for relative, _content, _mode in files:
        parts = relative.split("/")[:-1]
        for index in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:index]))
    return sorted(dirs)


def build_deb(out_dir: Path, *, keep_stage: bool = False) -> Path:
    name, version, upstream = read_changelog_version()
    metadata = read_app_metadata()
    if metadata["APP_VERSION"] != upstream:
        print(
            f"⚠ app/shotx/__init__.py 的版本是 {metadata['APP_VERSION']}，"
            f"debian/changelog 的上游版本是 {upstream}；发布前记得对齐。",
            file=sys.stderr,
        )
    if name != PACKAGE:
        raise SystemExit(f"debian/changelog 的包名是 {name}，脚本期望 {PACKAGE}")

    mtime = _source_date_epoch()
    work = Path(tempfile.mkdtemp(prefix="shotx-deb-"))
    stage_root = work / "stage"
    files = stage(stage_root, for_dh=False)

    installed_kib = int(
        subprocess.run(
            ["du", "-sk", str(stage_root)], check=True, capture_output=True, text=True
        ).stdout.split()[0]
    )

    md5sums = []
    for relative, _content, _mode in files:
        digest = hashlib.md5((stage_root / relative).read_bytes()).hexdigest()
        md5sums.append(f"{digest}  {relative}")
    md5sums_text = ("\n".join(sorted(md5sums)) + "\n").encode("utf-8")

    control_dir = work / "control"
    control_dir.mkdir()
    (control_dir / "control").write_text(
        binary_control(version, installed_kib), encoding="utf-8"
    )
    (control_dir / "md5sums").write_bytes(md5sums_text)
    (control_dir / "postinst").write_text(POSTINST, encoding="utf-8")
    (control_dir / "postrm").write_text(POSTRM, encoding="utf-8")
    (control_dir / "postinst").chmod(0o755)
    (control_dir / "postrm").chmod(0o755)

    control_tar = work / "control.tar.xz"
    control_entries: list[tuple[str, bytes | None, int]] = [
        ("./control", (control_dir / "control").read_bytes(), 0o644),
        ("./md5sums", md5sums_text, 0o644),
        ("./postinst", POSTINST.encode("utf-8"), 0o755),
        ("./postrm", POSTRM.encode("utf-8"), 0o755),
    ]
    _write_tar_xz(control_tar, control_entries, mtime)

    data_tar = work / "data.tar.xz"
    data_entries: list[tuple[str, bytes | None, int]] = [
        (f"./{directory}", None, 0o755) for directory in _dir_entries(files)
    ]
    data_entries += [
        (f"./{relative}", (stage_root / relative).read_bytes(), mode)
        for relative, _content, mode in files
    ]
    _write_tar_xz(data_tar, data_entries, mtime)

    debian_binary = work / "debian-binary"
    debian_binary.write_bytes(b"2.0\n")

    ar = shutil.which("ar")
    if ar is None:
        raise SystemExit("找不到 ar（binutils），无法生成 deb")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{PACKAGE}_{version}_all.deb"
    if target.exists():
        target.unlink()

    # ar rcD：D 让 ar 不写入时间戳/属主，保证可复现
    subprocess.run(
        [ar, "rcD", str(target), str(debian_binary), str(control_tar), str(data_tar)],
        check=True,
    )
    target.chmod(0o644)

    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (out_dir / "SHA256SUMS").write_text(f"{digest}  {target.name}\n", encoding="utf-8")

    if keep_stage:
        print(f"暂存目录：{stage_root}")
    else:
        shutil.rmtree(work, ignore_errors=True)

    print(f"✓ {target}  （{target.stat().st_size / 1024:.1f} KiB，Installed-Size: {installed_kib} KiB）")
    print(f"  sha256 {digest}")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建 shotx 的 deb 包")
    parser.add_argument(
        "--stage-dir",
        metavar="DIR",
        help="只暂存文件树（给 debian/rules 用），不打包",
    )
    parser.add_argument(
        "--for-dh",
        action="store_true",
        help="配合 --stage-dir：文档与 man 页交给 debhelper 处理",
    )
    parser.add_argument(
        "--out-dir",
        default=str(ROOT / "dist"),
        help="deb 输出目录（默认 dist/）",
    )
    parser.add_argument("--keep-stage", action="store_true", help="保留临时暂存目录便于检查")
    args = parser.parse_args(argv)

    if args.stage_dir:
        dest = Path(args.stage_dir).resolve()
        files = stage(dest, for_dh=args.for_dh)
        print(f"✓ 暂存 {len(files)} 个文件到 {dest}")
        return 0

    build_deb(Path(args.out_dir).resolve(), keep_stage=args.keep_stage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
