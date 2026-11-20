"""网课采集与导出路由（GhostTutor 契约 ghosttutor.chapter.v1）。

POST /api/ghost/chapter/export —— 把一段屏幕文本（或指定窗口的 OCR 结果）
投递到 GhostTutor 的 inbox。鉴权由 app.main 的 token 中间件统一处理：
这是**写跨项目文件**的接口，不在开放路径白名单里，必须带 X-Ghost-Token。

只写 <inbox>/<课程名>/<章节名>.json，不触碰 GhostTutor 其它数据；
raw_text 缺省时才启动 OCR（只读，不产生任何输入）。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.core import chapter_export as exporter
from app.core import vl_driver

LOG = logging.getLogger("moray-ghost.chapter")

router = APIRouter(prefix="/api/ghost")


class ChapterExportBody(BaseModel):
    model_config = ConfigDict(extra="allow")  # 主仓多传字段直接忽略

    course: str = Field(..., min_length=1, description="课程名（inbox 子目录）")
    chapter: str = Field(..., min_length=1,
                         description="章节名（JSON 文件名，如 02_军事思想）")
    raw_text: Optional[str] = Field(
        default=None,
        description="屏幕抓取到的原始文本；缺省则 OCR 指定窗口（window/hwnd）")
    chapter_id: Optional[str] = Field(
        default=None, description="章节编号；缺省从章节名前导数字推导")
    title: Optional[str] = Field(
        default=None, description="章节标题；缺省去掉章节名编号前缀")
    duration_sec: int = Field(default=0, ge=0, description="章节时长（秒）")
    window: Optional[str] = Field(
        default=None, description="窗口标题子串（OCR 用，须唯一命中）")
    hwnd: Optional[int] = Field(default=None, ge=0, description="窗口句柄")
    monitor: int = Field(default=1, ge=0, description="抓屏屏号（0=全屏联合区）")
    overwrite: bool = Field(default=True, description="false 时目标已存在返回 409")


def _error(status: int, code: str, detail: str,
           **data: Any) -> JSONResponse:
    content: Dict[str, Any] = {"ok": False, "error": code, "detail": detail}
    content.update(data)
    return JSONResponse(status_code=status, content=content)


@router.post("/chapter/export")
def chapter_export(body: ChapterExportBody) -> Dict[str, Any]:
    """采集一章 → 拼装契约 JSON → 原子写入 GhostTutor inbox。"""
    try:
        result = exporter.export_chapter_json(
            body.course, body.chapter, body.raw_text,
            chapter_id=body.chapter_id, title=body.title,
            duration_sec=body.duration_sec, window=body.window,
            hwnd=body.hwnd, monitor=body.monitor,
            overwrite=body.overwrite)
    except exporter.ChapterExportError as exc:
        return _error(exc.status, exc.error, exc.detail, **exc.data)
    except vl_driver.VLError as exc:
        return _error(exc.status, exc.error, exc.detail, **(exc.data or {}))
    except OSError as exc:
        LOG.exception("chapter export io failed")
        return _error(500, "EXPORT_IO_ERROR", str(exc))

    LOG.info("chapter exported: course=%s chapter=%s path=%s hash=%s",
             result.get("course"), result.get("chapter_id"),
             result.get("path"), result.get("capture_hash"))
    return result
