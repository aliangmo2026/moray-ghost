"""操作树路由（v0.20 P1）：POST /api/ghost/operation。

把一段连贯的 3D 动作序列（focus → 中键 orbit → G 移动 → 回车…）作为
一棵 JSON 操作树交给 operation_tree.run_tree 执行。鉴权由 app.main 的
token 中间件统一处理（写动作，必须带 X-Ghost-Token）；每个输入 op 仍走
controller.run_action 全门禁（窗口锁/能力令牌/审计/节流/Fail-Safe）。
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from app.core import operation_tree

LOG = logging.getLogger("moray-ghost.operation")

router = APIRouter(prefix="/api/ghost")


class OperationBody(BaseModel):
    model_config = ConfigDict(extra="allow")  # 主仓多传字段直接忽略

    # 树 spec 原样透传给 run_tree（hwnd/capabilities/steps/on_failure…）
    name: str = "unnamed"


@router.post("/operation")
def run_operation(body: Dict[str, Any]) -> Any:
    """执行一棵操作树；规格错误 400，执行失败 200 + ok=false（部分执行如实上报）。"""
    if not isinstance(body, dict) or not body:
        return JSONResponse(status_code=400, content={
            "ok": False, "error": "OPTREE_BAD_SPEC",
            "detail": "request body must be the tree spec object"})
    try:
        report = operation_tree.run_tree(body)
    except operation_tree.OperationTreeError as exc:
        return JSONResponse(status_code=400, content={
            "ok": False, "error": exc.code, "detail": exc.detail,
            **exc.data})
    return report


@router.get("/operation/schema")
def operation_schema() -> Dict[str, Any]:
    """操作树支持的 op 与参数白名单（给主仓/大模型的自描述契约）。"""
    return {
        "ops": list(operation_tree.ALL_OPS),
        "input_ops": list(operation_tree.INPUT_OPS),
        "max_steps": operation_tree.MAX_STEPS,
        "step_keys": sorted(operation_tree.STEP_KEYS),
        "tree_keys": ["name", "hwnd", "capabilities", "steps", "on_failure",
                      "continue_on_error", "viewport"],
        "example": {
            "name": "orbit_then_move",
            "hwnd": 0,
            "capabilities": {"allowed_windows": ["blender.exe"]},
            "steps": [
                {"op": "focus"},
                {"op": "wait_stable", "timeout": 8},
                {"op": "drag", "button": "middle",
                 "from_frac": [0.5, 0.55], "dx": 240, "dy": 90,
                 "steps": 54, "duration_ms": 900, "expect_change": True},
                {"op": "key", "key": "g", "channel": "virtual"},
                {"op": "key", "key": "x", "channel": "virtual"},
                {"op": "key", "key": "1", "channel": "virtual"},
                {"op": "key", "key": "0", "channel": "virtual"},
                {"op": "key", "key": "enter", "channel": "virtual"},
            ],
            "on_failure": [
                {"op": "key", "key": "escape", "channel": "virtual"},
                {"op": "release_keys"},
            ],
        },
    }
