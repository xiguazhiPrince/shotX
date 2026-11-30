#!/usr/bin/env python3
"""检查版本号是否三处一致，以及 tag 和产物对不对得上。

版本号散在三个地方，任何一个忘了改都会发出一个"名字对、内容不对"的包：

* ``app/shotx/__init__.py`` 的 ``APP_VERSION``（程序自己报的版本）
* ``debian/changelog`` 首行（deb 的版本）
* ``data/io.github.shotx.ShotX.metainfo.xml`` 里最新的 ``<release>``（软件中心看到的版本）

用法：

    ./packaging/check_version.py                     # 只查三处是否一致
    ./packaging/check_version.py v0.9.0              # 再查 tag 是否等于 v + 版本
    ./packaging/check_version.py v0.9.0 --deb-dir dist   # 再查 deb 文件名
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
APP_INIT = ROOT / "app" / "shotx" / "__init__.py"
CHANGELOG = ROOT / "debian" / "changelog"
METAINFO = ROOT / "data" / "io.github.shotx.ShotX.metainfo.xml"

PROBLEMS: list[str] = []


def ok(message: str) -> None:
    print(f"  ✓ {message}")


def bad(message: str) -> None:
    PROBLEMS.append(message)
    print(f"  ✗ {message}")


def app_version() -> str:
    text = APP_INIT.read_text(encoding="utf-8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise SystemExit("app/shotx/__init__.py 里找不到 APP_VERSION")
    return match.group(1)


def changelog_version() -> str:
    first = CHANGELOG.read_text(encoding="utf-8").splitlines()[0]
    match = re.match(r"^\S+ \(([^)]+)\)", first)
    if not match:
        raise SystemExit(f"debian/changelog 首行格式不对：{first!r}")
    version = match.group(1)
    return version.split("-")[0] if "-" in version else version


def metainfo_version() -> str:
    root = ElementTree.parse(METAINFO).getroot()
    releases = root.findall("./releases/release")
    if not releases:
        raise SystemExit("metainfo 里没有 <release>")
    return (releases[0].get("version") or "").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查 ShotX 的版本号一致性")
    parser.add_argument("tag", nargs="?", help="Git tag，形如 v0.9.0")
    parser.add_argument(
        "--deb-dir",
        action="append",
        default=[],
        metavar="DIR",
        help="检查该目录里的 deb 文件名与版本一致（可重复）",
    )
    args = parser.parse_args(argv)

    print("[版本]")
    versions = {
        "app/shotx/__init__.py": app_version(),
        "debian/changelog": changelog_version(),
        "metainfo 最新 release": metainfo_version(),
    }
    for source, value in versions.items():
        ok(f"{source} = {value}")
    unique = set(versions.values())
    if len(unique) != 1:
        bad("三处版本号不一致：" + "、".join(f"{k}={v}" for k, v in versions.items()))
        print()
        print(f"✗ {len(PROBLEMS)} 个问题")
        return 1
    version = unique.pop()

    if args.tag:
        print("[tag]")
        expected = f"v{version}"
        if args.tag != expected:
            bad(f"tag 是 {args.tag}，按版本号应该是 {expected}")
            print()
            print("  native 包的版本里不能带连字符，所以 v0.9.0-rc1 这种写法不行；")
            print("  预发布请用 ~，例如 0.9.0~rc1（tag 就是 v0.9.0~rc1）。")
        else:
            ok(f"tag {args.tag} 与版本号一致")

    for directory in args.deb_dir:
        print(f"[deb 文件名] {directory}")
        debs = sorted(Path(directory).glob("*.deb"))
        if not debs:
            bad(f"{directory} 里没有 deb")
            continue
        for deb in debs:
            expected = f"shotx_{version}_all.deb"
            if deb.name != expected:
                bad(f"{deb.name} 与版本号对不上，应该是 {expected}")
            else:
                ok(deb.name)

    print()
    if PROBLEMS:
        print(f"✗ {len(PROBLEMS)} 个问题")
        return 1
    print("✓ 版本号一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
