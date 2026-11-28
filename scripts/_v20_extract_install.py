"""v0.20 环境安装器：Blender 4.5.17 LTS zip → D:\\Blender；FreeCAD 1.1.4 7z → D:\\FreeCAD。

只做解压与目录归一（zip/7z 是官方发行包，SHA256 已对过 FreeCAD 官方校验文件）。
归一规则：解压后若顶层只有一个目录且根层无 exe，则把该目录内容上提一层，
保证最终 D:\\Blender\\blender.exe、D:\\FreeCAD\\...\\FreeCAD(.exe) 直接可用。
安全：解压前校验归档成员名——拒绝绝对路径与 `..` 上跳（防路径穿越）。
"""
from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

import py7zr

JOBS = [
    ("blender", Path(r"D:\_v20_downloads\blender\blender-4.5.17-windows-x64.zip"),
     Path(r"D:\Blender")),
    ("freecad", Path(r"D:\_v20_downloads\freecad\FreeCAD_1.1.4-Windows-x86_64-py311.7z"),
     Path(r"D:\FreeCAD")),
]


def _validate_member(name: str, root: Path) -> None:
    """归档成员名安全校验：拒绝绝对路径、盘符、`..` 上跳（路径穿越）。"""
    if not name or "\x00" in name:
        raise ValueError("bad archive member name: %r" % name)
    pp = PureWindowsPath(name)
    if pp.is_absolute() or (len(name) > 1 and name[1] == ":"):
        raise ValueError("absolute path in archive: %r" % name)
    pp = PurePosixPath(name.replace("\\", "/"))
    if pp.is_absolute():
        raise ValueError("absolute path in archive: %r" % name)
    if ".." in pp.parts:
        raise ValueError("parent traversal in archive: %r" % name)
    resolved_root = os.path.normpath(str(root)) + os.sep
    resolved = os.path.normpath(os.path.join(str(root), name))
    if not resolved.startswith(resolved_root):
        raise ValueError("member escapes target dir: %r" % name)


def normalize(target: Path) -> None:
    entries = list(target.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        for child in inner.iterdir():
            shutil.move(str(child), str(target / child.name))
        inner.rmdir()
        print("normalized: raised contents of %s into %s" % (inner, target))


def find_exe(target: Path) -> list:
    return [str(p) for p in target.rglob("*.exe")
            if p.stem.lower() in ("blender", "freecad")]


def _extract_zip(archive: Path, stage: Path) -> None:
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            _validate_member(info.filename, stage)
        zf.extractall(stage)


def _extract_7z(archive: Path, stage: Path) -> None:
    with py7zr.SevenZipFile(archive, mode="r") as sz:
        for entry in sz.list():
            _validate_member(entry.filename, stage)
        sz.extractall(stage)


def main() -> int:
    for name, archive, target in JOBS:
        if not archive.exists():
            print("[%s] archive missing: %s" % (name, archive))
            return 1
        if target.exists() and any(target.iterdir()):
            print("[%s] target already populated: %s (skip extract)"
                  % (name, target))
        else:
            stage = archive.parent / ("_extract_" + name)
            if stage.exists():
                shutil.rmtree(stage)
            stage.mkdir(parents=True)
            print("[%s] extracting %s (%.1f MB) -> %s"
                  % (name, archive.name, archive.stat().st_size / 1e6, stage),
                  flush=True)
            if archive.suffix == ".zip":
                _extract_zip(archive, stage)
            else:
                _extract_7z(archive, stage)
            target.mkdir(parents=True, exist_ok=True)
            for child in stage.iterdir():
                shutil.move(str(child), str(target / child.name))
            stage.rmdir()
            normalize(target)
        exes = find_exe(target)
        print("[%s] DONE target=%s" % (name, target), flush=True)
        for e in exes:
            print("[%s] exe: %s" % (name, e), flush=True)
        if not exes:
            print("[%s] WARN: no blender/freecad exe found" % name)
            top = sorted(p.name for p in target.iterdir())[:15]
            print("[%s] top-level: %s" % (name, top))
    return 0


if __name__ == "__main__":
    sys.exit(main())
