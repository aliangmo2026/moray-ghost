"""生成一份 GhostTutor 契约样例 JSON，并真实投递到 GhostTutor inbox。

用法（默认用内置测试文本）：
    .venv\\Scripts\\python.exe scripts\\export_sample_chapter.py

    # 换成自己的 OCR 原文
    .venv\\Scripts\\python.exe scripts\\export_sample_chapter.py --text-file raw.txt

    # 只写文件、不做 GhostTutor 反读校验
    .venv\\Scripts\\python.exe scripts\\export_sample_chapter.py --no-verify

落盘路径：<GHOSTTUTOR_INBOX>/<课程名>/<章节名>.json
默认：E:\\GhostTutor\\data\\inbox\\军事理论\\03_现代战争与信息化装备.json

校验方式与 GhostTutor 消费端一致：导入 ghost_bridge.collect_from_file()
反读刚写的文件（只读，不会把样例移入 done/）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import chapter_export  # noqa: E402
from app.core.config import GHOSTTUTOR_INBOX  # noqa: E402

# 模拟滚动截屏 + OCR 的脏文本（导航噪声 / 断行 / 重复截到同一段）
SAMPLE_TEXT = """首页
课程介绍
军事理论
上一页
3 / 12

第三章 现代战争与信息化装备

信息化装备是军队战斗力的重要物质基础，是打赢现代
战争的关键因素。
信息化装备是军队战斗力的重要物质基础，是打赢现代
战争的关键因素。

现代战争强调体系对抗、信息主导、精确打击。
02:15 / 48:30
下一页
"""

DEFAULT_COURSE = "军事理论"
DEFAULT_CHAPTER = "03_现代战争与信息化装备"
DEFAULT_DURATION = 2640  # 44 分钟


def _force_utf8_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _load_text(path: str | None) -> str:
    if not path:
        return SAMPLE_TEXT
    return Path(path).read_text(encoding="utf-8")


def _verify(path: Path, ghosttutor_root: Path,
            expected: dict) -> bool:
    """用 GhostTutor 自己的适配器反读，证明格式真的可消费。"""
    bridge_file = ghosttutor_root / "ghosttutor" / "collectors" / "ghost_bridge.py"
    if not bridge_file.exists():
        print("[skip] 找不到 GhostTutor ghost_bridge.py：{}".format(bridge_file))
        return False

    if str(ghosttutor_root) not in sys.path:
        sys.path.insert(0, str(ghosttutor_root))
    from ghosttutor.collectors.ghost_bridge import (  # noqa: E402
        GHOST_CHAPTER_FORMAT, collect_from_file)

    chapter = collect_from_file(path)
    checks = {
        "format": GHOST_CHAPTER_FORMAT == expected["format"],
        "course": chapter.course == expected["course"],
        "chapter_id": chapter.chapter_id == expected["chapter_id"],
        "title": chapter.title == expected["title"],
        "capture_hash": chapter.capture_hash == expected["capture_hash"],
        "source=ghost": chapter.source == "ghost",
        "subtitles": len(chapter.subtitles) > 0,
    }
    print("\n[verify] GhostTutor collect_from_file() 反读：")
    print("  course={!r} chapter_id={!r} title={!r}".format(
        chapter.course, chapter.chapter_id, chapter.title))
    print("  source={} capture_hash={} subtitles={} 行".format(
        chapter.source, chapter.capture_hash, len(chapter.subtitles)))
    print("  duration_sec={}".format(chapter.duration_sec))
    for line in chapter.subtitles[:3]:
        print("  | " + line)
    ok = all(checks.values())
    print("[verify] {}（{}）".format(
        "PASS" if ok else "FAIL",
        ", ".join("{}={}".format(k, v) for k, v in checks.items())))
    return ok


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdout()
    parser = argparse.ArgumentParser(description="生成 GhostTutor 章节 JSON 样例")
    parser.add_argument("--course", default=DEFAULT_COURSE, help="课程名")
    parser.add_argument("--chapter", default=DEFAULT_CHAPTER, help="章节名")
    parser.add_argument("--chapter-id", default=None, help="章节编号（默认自动推导）")
    parser.add_argument("--title", default=None, help="章节标题（默认自动推导）")
    parser.add_argument("--duration-sec", type=int, default=DEFAULT_DURATION)
    parser.add_argument("--text-file", default=None, help="替换内置样例文本")
    parser.add_argument("--inbox", default=str(GHOSTTUTOR_INBOX),
                        help="GhostTutor inbox 目录")
    parser.add_argument("--ghosttutor-root", default=r"E:\GhostTutor")
    parser.add_argument("--overwrite", action="store_true",
                        help="目标已存在时覆盖（默认不覆盖）")
    parser.add_argument("--no-verify", action="store_true",
                        help="跳过 GhostTutor collect_from_file 反读")
    args = parser.parse_args(argv)

    text = _load_text(args.text_file)
    try:
        meta = chapter_export.export_chapter_json(
            args.course, args.chapter, text,
            chapter_id=args.chapter_id, title=args.title,
            duration_sec=args.duration_sec, inbox_dir=args.inbox,
            overwrite=args.overwrite)
    except chapter_export.ChapterExists as exc:
        print("[exists] {}\n         加 --overwrite 覆盖，或换一个 --chapter".format(exc))
        return 2
    except chapter_export.ChapterExportError as exc:
        print("[fail] {}: {}".format(exc.error, exc.detail))
        return 1

    print("== 样例 JSON 已投递 ==")
    print("path         : {}".format(meta["path"]))
    print("format       : {}".format(
        json.loads(Path(meta["path"]).read_text(encoding="utf-8"))["format"]))
    print("course       : {}".format(meta["course"]))
    print("chapter_id   : {}".format(meta["chapter_id"]))
    print("title        : {}".format(meta["title"]))
    print("capture_hash : {} ({})".format(meta["capture_hash"], meta["hash_algo"]))
    print("raw_text     : {} 字符 / {} 字节".format(
        meta["raw_text_chars"], meta["raw_text_bytes"]))
    print("source       : {}".format(meta["source"]))

    # 用落盘后的真实内容做期望值（与文件逐字节一致，而不是内存里的旧值）
    payload = json.loads(Path(meta["path"]).read_text(encoding="utf-8"))
    if args.no_verify:
        return 0
    ok = _verify(Path(meta["path"]), Path(args.ghosttutor_root), payload)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
