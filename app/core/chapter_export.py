"""网课采集与导出：把屏幕文本投递给 GhostTutor（契约 ghosttutor.chapter.v1）。

moray-ghost 只负责「看屏幕 + 抓文本」，GhostTutor 负责「蒸馏 + 归档」，
两者只通过一个 JSON 文件握手，互不依赖对方的内部实现：

    E:\\GhostTutor\\data\\inbox\\<课程名>\\<章节名>.json

设计红线：
- 只写 GhostTutor 的 inbox，不读写 GhostTutor 的其它目录；
- 课程名/章节名先净化（拒绝 `..`、盘符、Windows 非法字符、保留设备名），
  落盘前再校验 resolve() 后仍在 inbox 根内——跨项目投递也绝不越界；
- 先写同目录临时文件再 os.replace 原子换名：GhostTutor 的扫描线程
  永远看不到半截 JSON（扫描器只认 *.json，临时名也天然不匹配）；
- capture_hash = md5(raw_text UTF-8) 的 32 位十六进制，用于判重；
- raw_text 缺省时才做 OCR（只读、不产生任何输入），且只接受 native 窗口。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Union

from .config import GHOSTTUTOR_INBOX

# 与 GhostTutor ghost_bridge.GHOST_CHAPTER_FORMAT 对齐；不一致时对方会告警降级。
CHAPTER_FORMAT = "ghosttutor.chapter.v1"

# Windows 文件名非法字符（路径分隔符/通配符/冒号等）
_ILLEGAL_CHARS = '<>:"/\\|?*'
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL"} | {
    "{}{}".format(prefix, i)
    for prefix in ("COM", "LPT") for i in range(1, 10)
}
_MAX_COMPONENT = 100  # 单级文件名上限（留足 260 路径长度预算）

# 标题栏按钮被 OCR 成单字符时的常见噪声（客户区裁剪后基本不会出现，兜底）
_CHROME_GLYPHS = {"×", "?", "？", "□", "▢"}


class ChapterExportError(Exception):
    """导出失败的基类：带 HTTP 语义，供路由层直接映射。"""

    status = 400
    error = "CHAPTER_EXPORT_ERROR"

    def __init__(self, detail: str, **data: Any):
        super().__init__(detail)
        self.detail = detail
        self.data = data


class ChapterTextEmpty(ChapterExportError):
    error = "CHAPTER_TEXT_EMPTY"


class ChapterPathInvalid(ChapterExportError):
    error = "CHAPTER_PATH_INVALID"


class ChapterExists(ChapterExportError):
    status = 409
    error = "CHAPTER_EXISTS"


def capture_hash(raw_text: str) -> str:
    """capture_hash = md5(raw_text UTF-8) 十六进制（32 位小写）。"""
    return hashlib.md5(str(raw_text).encode("utf-8")).hexdigest()


def build_chapter_payload(
    course: str,
    chapter: str,
    raw_text: str,
    *,
    chapter_id: Optional[str] = None,
    title: Optional[str] = None,
    duration_sec: int = 0,
    captured_at: Optional[str] = None,
) -> Dict[str, Any]:
    """拼装 ghosttutor.chapter.v1 JSON（不落盘，便于单测/其它投递方式复用）。"""
    course_name = _require_text(course, "course")
    chapter_name = _require_text(chapter, "chapter")

    # 统一 CRLF → LF：同一段内容来自 Text/OCR 时哈希一致。
    text = str(raw_text).replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise ChapterTextEmpty("raw_text 为空：抓取失败或窗口内无可读文本")

    cid = str(chapter_id).strip() if chapter_id is not None else ""
    return {
        "format": CHAPTER_FORMAT,
        "course": course_name,
        "chapter_id": cid or _derive_chapter_id(chapter_name),
        "title": str(title).strip() if title is not None and str(title).strip()
        else _derive_title(chapter_name),
        "raw_text": text,
        "capture_hash": capture_hash(text),
        "duration_sec": _safe_int(duration_sec),
        "captured_at": captured_at or time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def export_chapter_json(
    course: str,
    chapter: str,
    raw_text: Optional[str] = None,
    *,
    chapter_id: Optional[str] = None,
    title: Optional[str] = None,
    duration_sec: int = 0,
    window: Optional[str] = None,
    hwnd: Optional[int] = None,
    monitor: int = 1,
    inbox_dir: Optional[Union[Path, str]] = None,
    overwrite: bool = True,
) -> Dict[str, Any]:
    """采集一章并投递到 GhostTutor inbox，返回落盘元数据。

    raw_text 为空时调用 OCR 从窗口抠字（window=标题子串 / hwnd=句柄；
    两者都不给则读前台窗口，只读、零输入）。OCR 失败向上抛 VLError。
    """
    source = "raw_text"
    window_info: Optional[Dict[str, Any]] = None
    ocr_controls = 0
    if raw_text is None:
        captured = capture_window_text(window=window, hwnd=hwnd,
                                       monitor=monitor)
        raw_text = captured["text"]
        window_info = captured.get("window")
        ocr_controls = captured.get("controls", 0)
        source = "ocr"

    payload = build_chapter_payload(
        course, chapter, raw_text, chapter_id=chapter_id, title=title,
        duration_sec=duration_sec)

    inbox = Path(inbox_dir) if inbox_dir else GHOSTTUTOR_INBOX
    path = _resolve_target(inbox, str(course), str(chapter))
    if path.exists() and not overwrite:
        raise ChapterExists("目标章节已存在（overwrite=false）：" + str(path))

    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _atomic_write(path, body)

    return {
        "ok": True,
        "path": str(path),
        "inbox": str(path.parent.parent),
        "course": payload["course"],
        "chapter_id": payload["chapter_id"],
        "title": payload["title"],
        "capture_hash": payload["capture_hash"],
        "hash_algo": "md5",
        "raw_text_chars": len(payload["raw_text"]),
        "raw_text_bytes": len(payload["raw_text"].encode("utf-8")),
        "duration_sec": payload["duration_sec"],
        "captured_at": payload["captured_at"],
        "source": source,
        "window": window_info,
        "ocr_controls": ocr_controls,
    }


def capture_window_text(window: Optional[str] = None,
                        hwnd: Optional[int] = None,
                        monitor: int = 1) -> Dict[str, Any]:
    """OCR 指定窗口的可见文本，按 y→x 近似阅读顺序拼成 raw_text。

    走 vl_driver.analyze(backend="ocr")：只读、不产生输入；窗口解析规则与
    /vl/analyze 完全一致（标题子串唯一命中 / hwnd / 缺省前台窗口）。
    """
    from . import vl_driver  # 延迟导入：避免仅用纯文本导出时加载视觉栈

    result = vl_driver.analyze(monitor=monitor, window=window, hwnd=hwnd,
                               backend="ocr")
    controls = list(result.get("controls") or [])
    # 只要客户区：_analyze_ocr 裁的是整窗（含标题栏），标题文字/最小化按钮
    # 字形会混进正文。ClientToScreen 给的是物理坐标，与 OCR bbox 同系。
    client_top = _client_top((result.get("window") or {}).get("hwnd"))
    if client_top is not None:
        controls = [
            item for item in controls
            if _bbox_center_y(item) >= client_top
        ]
    controls = sorted(
        controls,
        key=lambda item: (int(item.get("bbox", [0, 0])[1]),
                          int(item.get("bbox", [0, 0])[0])))
    lines = [str(item.get("text") or "").strip() for item in controls]
    lines = [line for line in lines
             if line and not (len(line) == 1 and line in _CHROME_GLYPHS)]
    text = "\n".join(lines)
    if not text:
        raise ChapterTextEmpty(
            "OCR 未读到文本：窗口 " + repr((result.get("window") or {}).get("title"))
            + " 可能被遮挡或内容为空")
    return {
        "text": text,
        "controls": len(lines),
        "window": result.get("window"),
        "backend": result.get("backend", "ocr"),
    }


def _require_text(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ChapterPathInvalid(label + " 不能为空")
    return text


def _client_top(hwnd: Any) -> Optional[int]:
    """窗口客户区顶边的屏幕物理 y；取不到返回 None（不过滤，保持可用）。"""
    try:
        import win32gui
        return int(win32gui.ClientToScreen(int(hwnd), (0, 0))[1])
    except Exception:  # noqa: BLE001  窗口中途消失/非 win32：退回不过滤
        return None


def _bbox_center_y(item: Dict[str, Any]) -> int:
    try:
        bbox = item.get("bbox") or [0, 0, 1, 1]
        return int(bbox[1]) + max(1, int(bbox[3])) // 2
    except (TypeError, ValueError, IndexError):
        return 0


def _safe_component(value: str, label: str) -> str:
    """把任意字符串变成安全的单级文件名（不改变 payload 里的原始值）。"""
    raw = str(value or "").strip()
    if not raw:
        raise ChapterPathInvalid(label + " 不能为空")
    if raw in (".", ".."):
        raise ChapterPathInvalid(label + " 不能是 '.' 或 '..'：" + repr(raw))

    cleaned = "".join(
        "_" if (ch in _ILLEGAL_CHARS or ord(ch) < 32) else ch for ch in raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().rstrip(". ")
    if not cleaned:
        raise ChapterPathInvalid(label + " 净化后为空：" + repr(raw))
    if cleaned.split(".")[0].upper() in _RESERVED_NAMES:
        cleaned = "_" + cleaned
    return cleaned[:_MAX_COMPONENT].rstrip(". ") or "_"


def _resolve_target(inbox: Union[Path, str], course: str,
                    chapter: str) -> Path:
    """→ <inbox>/<课程名>/<章节名>.json，并保证不逃逸 inbox 根。"""
    root = Path(inbox).expanduser().resolve()
    course_dir = root / _safe_component(course, "course")
    filename = _safe_component(chapter, "chapter") + ".json"
    target = (course_dir / filename).resolve()
    # 恰好一层子目录，且父父目录就是 inbox 根（防符号链接/.. 逃逸）
    if os.path.normcase(str(target.parent.parent)) != os.path.normcase(str(root)):
        raise ChapterPathInvalid(
            "目标路径逃逸 inbox 根：" + str(target) + "（root=" + str(root) + "）")
    course_dir.mkdir(parents=True, exist_ok=True)
    return target


def _atomic_write(path: Path, body: str) -> None:
    """同目录临时文件 + os.replace：扫描方永远读不到半截 JSON。"""
    tmp = path.with_name(".{}.{}.tmp".format(path.stem, uuid.uuid4().hex[:8]))
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _derive_chapter_id(chapter: str) -> str:
    """章节名 → 契约必填 chapter_id：优先前导编号（02_xxx / 第2章）。"""
    text = str(chapter).strip()
    match = re.match(r"^\s*(\d{1,4})", text)
    if match:
        return match.group(1)
    match = re.match(r"^\s*第\s*(\d{1,4})\s*[章节讲课]", text)
    if match:
        return match.group(1)
    return _safe_component(text, "chapter")


def _derive_title(chapter: str) -> str:
    """章节名 → 人类可读标题：去掉前导编号/「第N章」前缀。"""
    text = str(chapter).strip()
    stripped = re.sub(r"^\s*\d{1,4}\s*[_\-—.、\s]*", "", text)
    stripped = re.sub(r"^\s*第\s*\d{1,4}\s*[章节讲课]\s*", "", stripped)
    return (stripped or text).strip()


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0
