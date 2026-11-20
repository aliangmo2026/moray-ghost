"""v0.18 网课采集与导出自测（GhostTutor 契约 ghosttutor.chapter.v1）。

覆盖：
  A 纯函数：md5 已知向量 / 必填字段 / chapter_id 与 title 推导 / CRLF 归一
  B 落盘：<inbox>/<课程名>/<章节名>.json / 内容回读 / 无临时文件残留 / 覆盖语义
  C 安全：非法字符净化 / `..` 拒绝 / 跨目录逃逸不外泄 / Windows 保留设备名
  D 跨项目：GhostTutor 的 ghost_bridge.collect_from_file() 反读
  E 可选 OCR（--with-ocr）：自建 Tk 靶窗 → capture_window_text → 导出
  F 路由：app.main 已装配 POST /api/ghost/chapter/export，且不在开放路径
  G 路由处理器：直接调用 handler（临时 inbox，覆盖成功/冲突两条分支）

运行：
    .venv\\Scripts\\python.exe scripts\\test_v18_chapter_export.py
    .venv\\Scripts\\python.exe scripts\\test_v18_chapter_export.py --with-ocr
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core import chapter_export as ce  # noqa: E402

RESULTS: list = []
GHOSTTUTOR_ROOT = Path(os.getenv("GHOSTTUTOR_ROOT", r"E:\GhostTutor"))

SAMPLE = """首页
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


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append(bool(ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}"
          + (f"  | {detail}" if detail else ""), flush=True)
    return bool(ok)


def part_a_pure() -> None:
    print("\n-- A 纯函数（契约拼装） --")
    check("A1 md5 已知向量",
          ce.capture_hash("abc") == "900150983cd24fb0d6963f7d28e17f72",
          ce.capture_hash("abc"))

    payload = ce.build_chapter_payload(
        "军事理论", "02_军事思想", "第一行\r\n第二行",
        duration_sec=2640, captured_at="2026-11-20T10:00:00")
    required = ("course", "chapter_id", "title", "raw_text", "capture_hash")
    check("A2 契约必填字段齐全",
          all(str(payload.get(k) or "").strip() for k in required),
          str({k: payload.get(k) for k in required}))
    check("A3 format 正确",
          payload["format"] == "ghosttutor.chapter.v1", payload["format"])
    check("A4 chapter_id 从章节名推导", payload["chapter_id"] == "02",
          payload["chapter_id"])
    check("A5 title 去掉编号前缀", payload["title"] == "军事思想",
          payload["title"])
    check("A6 CRLF 归一", payload["raw_text"] == "第一行\n第二行",
          repr(payload["raw_text"]))
    check("A7 capture_hash = md5(raw_text)",
          payload["capture_hash"] == ce.capture_hash(payload["raw_text"]))

    try:
        ce.build_chapter_payload("军事理论", "空章", "  \n\r\n ")
        empty_ok = False
    except ce.ChapterTextEmpty:
        empty_ok = True
    check("A8 空文本拒绝", empty_ok)

    check("A9 「第N章」推导",
          ce._derive_chapter_id("第2章 军事思想") == "2"
          and ce._derive_title("第2章 军事思想") == "军事思想",
          "{} / {}".format(ce._derive_chapter_id("第2章 军事思想"),
                           ce._derive_title("第2章 军事思想")))


def part_b_write(inbox: Path) -> Path:
    print("\n-- B 落盘（跨项目路径与覆盖语义） --")
    meta = ce.export_chapter_json(
        "军事理论", "02_军事思想", SAMPLE, duration_sec=2640,
        inbox_dir=inbox)
    target = inbox / "军事理论" / "02_军事思想.json"
    check("B1 路径为 <inbox>/<课程名>/<章节名>.json",
          Path(meta["path"]) == target.resolve(), meta["path"])
    check("B2 文件存在且可解析", target.is_file(), str(target))

    payload = json.loads(target.read_text(encoding="utf-8"))
    check("B3 落盘内容与返回值一致",
          payload["capture_hash"] == meta["capture_hash"]
          and payload["course"] == "军事理论"
          and payload["chapter_id"] == "02")
    check("B4 落盘文本 hash 可复算",
          ce.capture_hash(payload["raw_text"]) == payload["capture_hash"])
    check("B5 无临时文件残留",
          not list(target.parent.glob(".*.tmp")),
          str(list(target.parent.glob(".*.tmp"))))
    check("B6 无 BOM（GhostTutor 按 utf-8 读）",
          not target.read_bytes().startswith(b"\xef\xbb\xbf"))

    meta2 = ce.export_chapter_json(
        "军事理论", "02_军事思想", "覆盖后的新文本", inbox_dir=inbox)
    payload2 = json.loads(target.read_text(encoding="utf-8"))
    check("B7 overwrite=true 覆盖并换 hash",
          payload2["raw_text"] == "覆盖后的新文本"
          and meta2["capture_hash"] != meta["capture_hash"])

    try:
        ce.export_chapter_json("军事理论", "02_军事思想", "不该写进去",
                               inbox_dir=inbox, overwrite=False)
        kept = False
    except ce.ChapterExists:
        kept = True
    check("B8 overwrite=false 返回冲突且不动原文件",
          kept and json.loads(target.read_text(encoding="utf-8"))["raw_text"]
          == "覆盖后的新文本")
    return target


def part_c_security(inbox: Path) -> None:
    print("\n-- C 安全（净化与逃逸防护） --")
    root = inbox.resolve()

    try:
        ce.export_chapter_json("..", "逃逸", "x", inbox_dir=inbox)
        dotdot_ok = False
    except ce.ChapterPathInvalid:
        dotdot_ok = True
    check("C1 课程名 '..' 被拒绝", dotdot_ok)

    meta = ce.export_chapter_json("../evil", "a/b", "x", inbox_dir=inbox)
    target = Path(meta["path"]).resolve()
    check("C2 路径穿越被净化且留在 inbox 内",
          root in target.parents and target.parent.parent == root,
          str(target))

    meta = ce.export_chapter_json(
        "军事理论", 'a<b>c:"d/e\\f|g?h*i', "x", inbox_dir=inbox)
    name = Path(meta["path"]).name
    check("C3 Windows 非法字符被替换",
          not any(ch in name for ch in '<>:"/\\|?*') and Path(meta["path"]).is_file(),
          name)

    meta = ce.export_chapter_json("CON", "LPT1", "x", inbox_dir=inbox)
    check("C4 Windows 保留设备名加前缀",
          Path(meta["path"]).name == "_LPT1.json"
          and Path(meta["path"]).parent.name == "_CON",
          meta["path"])

    outside = [p for p in inbox.rglob("*.json")
               if root not in p.resolve().parents]
    check("C5 所有产物都在 inbox 根内", not outside, str(outside))


def part_d_ghosttutor(inbox: Path) -> None:
    print("\n-- D 跨项目反读（GhostTutor ghost_bridge） --")
    bridge_file = GHOSTTUTOR_ROOT / "ghosttutor" / "collectors" / "ghost_bridge.py"
    if not bridge_file.exists():
        check("D1 GhostTutor 可导入", False, "缺少 " + str(bridge_file))
        return

    meta = ce.export_chapter_json(
        "军事理论", "03_现代战争与信息化装备", SAMPLE,
        duration_sec=2640, inbox_dir=inbox)
    if str(GHOSTTUTOR_ROOT) not in sys.path:
        sys.path.insert(0, str(GHOSTTUTOR_ROOT))

    from ghosttutor.collectors.ghost_bridge import (  # noqa: E402
        GHOST_CHAPTER_FORMAT, collect_from_file)

    chapter = collect_from_file(meta["path"])
    payload = json.loads(Path(meta["path"]).read_text(encoding="utf-8"))
    check("D1 format 与接收端一致",
          payload["format"] == GHOST_CHAPTER_FORMAT, payload["format"])
    check("D2 课程/章节/标题还原",
          chapter.course == "军事理论" and chapter.chapter_id == "03"
          and chapter.title == "现代战争与信息化装备",
          "{}/{}/{}".format(chapter.course, chapter.chapter_id, chapter.title))
    check("D3 capture_hash 原样透传",
          chapter.capture_hash == meta["capture_hash"], chapter.capture_hash)
    check("D4 source=ghost", chapter.source == "ghost", chapter.source)
    check("D5 duration_sec 透传", chapter.duration_sec == 2640,
          str(chapter.duration_sec))
    check("D6 清洗后无导航噪声",
          bool(chapter.subtitles)
          and not any(n in line for line in chapter.subtitles
                      for n in ("首页", "上一页", "下一页", "3 / 12")),
          "{} 行".format(len(chapter.subtitles)))
    check("D7 断行被拼回且去重",
          any("信息化装备是军队战斗力的重要物质基础" in line
              for line in chapter.subtitles)
          and sum("信息化装备是军队战斗力的重要物质基础" in line
                  for line in chapter.subtitles) == 1,
          str(chapter.subtitles[:3]))
    check("D8 文件留在 inbox（collect_from_file 只读）",
          Path(meta["path"]).is_file())


def part_e_ocr(inbox: Path) -> None:
    print("\n-- E OCR 采集（自建 Tk 靶窗） --")
    from app.core import screen_mss  # noqa: F401  DPI 感知必须先于 tkinter
    import tkinter as tk

    root = tk.Tk()
    root.title("GhostTutor采集靶窗")
    root.geometry("1000x280+160+160")
    root.configure(bg="white")
    root.attributes("-topmost", True)
    tk.Label(
        root,
        text="军事思想是关于战争、军队和国防的理性认识。\n知彼知己，百战不殆。",
        font=("Microsoft YaHei", 24),
        bg="white", fg="black", justify="left",
    ).pack(expand=True)
    root.update()
    root.lift()
    root.update()
    time.sleep(0.8)
    try:
        captured = ce.capture_window_text(window="GhostTutor采集靶窗")
        text = captured["text"]
        check("E1 OCR 读到中文正文", "军事思想" in text, text[:80])
        check("E2 OCR 读到第二行", "百战不殆" in text, text[:80])
        check("E3 窗口元数据回显",
              (captured.get("window") or {}).get("hwnd"), str(captured.get("window")))

        meta = ce.export_chapter_json(
            "军事理论", "05_OCR靶窗", window="GhostTutor采集靶窗",
            inbox_dir=inbox)
        payload = json.loads(Path(meta["path"]).read_text(encoding="utf-8"))
        check("E4 OCR 导出 source=ocr 且 hash 一致",
              meta["source"] == "ocr" and meta["ocr_controls"] >= 2
              and payload["capture_hash"] == meta["capture_hash"],
              "controls={}".format(meta["ocr_controls"]))
        check("E5 标题栏文字/控件字形已过滤",
              "靶窗" not in text and "?" not in text.splitlines(),
              repr(text[:60]))
    finally:
        root.destroy()


def part_f_route() -> None:
    print("\n-- F 路由装配 --")
    from app.main import app  # noqa: E402  只导入，不启动服务

    # 本机 FastAPI 用惰性 _IncludedRouter 包装 include_router，app.routes
    # 里看不到子路由路径；以 OpenAPI 视图为准（与 /openapi.json 同源）。
    paths = app.openapi().get("paths") or {}
    route = paths.get("/api/ghost/chapter/export") or {}
    check("F1 路由存在", bool(route), "/api/ghost/chapter/export")
    check("F2 方法为 POST",
          "post" in {str(k).lower() for k in route},
          str(sorted(route)))
    from app.main import _is_protected  # noqa: E402
    check("F3 需要 token（不在开放路径白名单）",
          _is_protected("/api/ghost/chapter/export") is True)


def part_g_handler(inbox: Path) -> None:
    print("\n-- G 路由处理器（不经 HTTP，临时 inbox） --")
    from app.api import chapter_routes

    old = ce.GHOSTTUTOR_INBOX
    ce.GHOSTTUTOR_INBOX = inbox
    try:
        result = chapter_routes.chapter_export(
            chapter_routes.ChapterExportBody(
                course="军事理论", chapter="06_接口自测",
                raw_text="第一行\n第二行", duration_sec=65))
        check("G1 handler 成功返回 dict",
              isinstance(result, dict) and result.get("ok") is True,
              str(result)[:120])
        check("G2 handler 落盘路径存在",
              Path(result["path"]).is_file(), result.get("path"))
        check("G3 handler source=raw_text",
              result.get("source") == "raw_text")

        conflict = chapter_routes.chapter_export(
            chapter_routes.ChapterExportBody(
                course="军事理论", chapter="06_接口自测",
                raw_text="不同文本", overwrite=False))
        check("G4 overwrite=false 映射 409",
              getattr(conflict, "status_code", None) == 409,
              str(getattr(conflict, "status_code", None)))
    finally:
        ce.GHOSTTUTOR_INBOX = old


def main(argv: list[str] | None = None) -> int:
    args = set(argv if argv is not None else sys.argv[1:])
    with_ocr = "--with-ocr" in args
    tmp = Path(tempfile.mkdtemp(prefix="ghost_v18_"))
    inbox = tmp / "inbox"
    print("== v0.18 网课采集与导出自测 ==")
    print("临时 inbox:", inbox)
    try:
        part_a_pure()
        part_b_write(inbox)
        part_c_security(inbox)
        part_d_ghosttutor(inbox)
        if with_ocr:
            part_e_ocr(inbox)
        else:
            print("\n-- E OCR 采集（未启用，--with-ocr 开启） --")
        part_f_route()
        part_g_handler(inbox)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r)
    print("\n===== v18 网课采集与导出：{}/{} PASS =====".format(
        passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
