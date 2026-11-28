"""v0.20 自建 3D 视口靶窗（Blender 语义的最小可控替身）。

本机未安装 Blender / Windows 3D 查看器，因此用 Tk Canvas 画一个线框立方体，
复刻 3D 软件最容易踩坑的四类交互：

1. **中键拖拽旋转**（MMB drag）：按住中键连续移动 → 视图 yaw/pitch 变化；
2. **Shift+中键拖拽平移**（Shift+MMB）：视图 pan 偏移变化；
3. **模态快捷键**（Blender 语义）：G/S/R 进入 grab/scale/rotate 模态，
   移动鼠标改变量，左键/Enter 确认，Esc 取消；
4. **上下文焦点**：只有指针位于视口内时快捷键才生效，指针移到右侧面板
   后按键被忽略——复刻 Blender「快捷键按鼠标所在区域分发」的行为。

窗口标题是确定性真值通道（参考 v0.13 迷你 CAD 控制台）：
    moray-v20-3d-<stem>|M:<mode>|Y:<yaw>|P:<pitch>|X:<panx>,<pany>|
    RN:<rotate_moves>|MN:<middle_moves>|GN:<max_gap_ms>|XF:<committed>|
    PV:<preview>|AX:<axis>|F:<focus>|K:<keys>|IG:<ignored>|SV:<saves>|
    CN:<cancels>|CM:<commits>

事件流水写入 argv[2] 指定的 JSONL（默认临时目录），供测试统计丢键、
帧间隔与拖拽平滑度。

用法：
    python _v20_3d_target.py <stem> [jsonl_path]
就绪时 stdout 打印一行：
    READY {"hwnd":..., "title":..., "canvas":[x,y,w,h], "panel":[x,y,w,h], ...}
关闭：父进程对 hwnd 发 WM_CLOSE（本脚本不主动退出）。
"""
from __future__ import annotations

import ctypes
import json
import math
import sys
import tempfile
import time
from pathlib import Path

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 物理像素坐标
    except OSError:
        pass

import tkinter as tk  # noqa: E402

STEM = sys.argv[1] if len(sys.argv) > 1 else "t"
BASE_TITLE = "moray-v20-3d-" + STEM
LOG_PATH = Path(sys.argv[2]) if len(sys.argv) > 2 else \
    Path(tempfile.gettempdir()) / ("moray_v20_3d_" + STEM + ".jsonl")

WIN_W, WIN_H = 1180, 860
CANVAS_W, CANVAS_H = 860, 660
PANEL_W = 280

BG = "#10141c"
VIEW_BG = "#0b0f16"
GRID = "#1f2735"
GRID_MAJOR = "#2d3a4f"
CUBE = "#69c9ff"
CUBE_EDGE = "#9fe3ff"
CUBE_VERT = "#e6f7ff"
AXIS_X = "#e06c75"
AXIS_Y = "#98c379"
AXIS_Z = "#61afef"
HUD = "#8fa3bf"
PANEL_BG = "#151b26"
PANEL_TEXT = "#c9d6e8"
PANEL_DIM = "#7d8da5"
FOCUS_COLOR = "#ffd166"

root = tk.Tk()
root.title(BASE_TITLE)
root.geometry("%dx%d+120+80" % (WIN_W, WIN_H))
root.configure(bg=BG)
root.minsize(900, 700)

body = tk.Frame(root, bg=BG)
body.pack(fill="both", expand=True, padx=14, pady=12)

canvas = tk.Canvas(body, width=CANVAS_W, height=CANVAS_H, bg=VIEW_BG,
                   highlightthickness=1, highlightbackground="#2a3548",
                   cursor="crosshair")
canvas.pack(side="left", fill="both", expand=True)

panel = tk.Frame(body, width=PANEL_W, bg=PANEL_BG, height=CANVAS_H,
                 highlightthickness=1, highlightbackground="#2a3548")
panel.pack(side="left", fill="y", padx=(12, 0))
panel.pack_propagate(False)

panel_title = tk.Label(panel, text="Viewport Inspector", bg=PANEL_BG,
                       fg=PANEL_TEXT, font=("Segoe UI", 12, "bold"),
                       anchor="w")
panel_title.pack(fill="x", padx=14, pady=(14, 8))

panel_hint = tk.Label(
    panel,
    text=("MMB drag  = orbit\n"
          "Shift+MMB = pan\n"
          "G / S / R = modal grab/scale/rotate\n"
          "move mouse, LMB or Enter = commit\n"
          "Esc = cancel\n"
          "Ctrl+S = save"),
    bg=PANEL_BG, fg=PANEL_DIM, justify="left", anchor="w",
    font=("Consolas", 9))
panel_hint.pack(fill="x", padx=14, pady=(0, 12))

panel_state = tk.Label(panel, text="", bg=PANEL_BG, fg=PANEL_TEXT,
                       justify="left", anchor="nw",
                       font=("Consolas", 10))
panel_state.pack(fill="both", expand=True, padx=14, pady=(0, 8))

panel_log = tk.Label(panel, text="", bg=PANEL_BG, fg=PANEL_DIM,
                     justify="left", anchor="sw", wraplength=PANEL_W - 28,
                     font=("Consolas", 8))
panel_log.pack(fill="x", padx=14, pady=(0, 12))


def log_event(kind: str, **kw) -> None:
    rec = {"t": round(time.time(), 6), "mono": round(time.perf_counter(), 6),
           "kind": kind}
    rec.update(kw)
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


st = {
    # 视图（中键旋转 / Shift+中键平移）
    "yaw": 32.0, "pitch": -22.0, "panx": 0.0, "pany": 0.0,
    # 物体（模态变换提交后的真值）
    "obj_yaw": 0.0, "obj_offset": 0.0, "obj_scale": 1.0,
    # 交互状态
    "mode": "idle", "axis": "", "numeric": "", "preview": 0.0,
    "committed": 0.0, "focus": 0, "inside": False,
    "last_x": 0.0, "last_y": 0.0, "start_x": 0.0, "start_y": 0.0,
    "last_motion_t": 0.0, "gap_max": 0.0,
    "middle_moves": 0, "rotate_moves": 0, "pan_moves": 0,
    "mdown": 0, "mup": 0, "keys": 0, "ignored": 0, "saves": 0,
    "cancels": 0, "commits": 0, "last_key": "", "last_event": "",
}

CUBE_VERTS = [
    (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0),
    (1.0, 1.0, -1.0), (-1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0), (1.0, -1.0, 1.0),
    (1.0, 1.0, 1.0), (-1.0, 1.0, 1.0),
]
CUBE_EDGES = [
    (0, 1), (1, 2), (2, 3), (3, 0),
    (4, 5), (5, 6), (6, 7), (7, 4),
    (0, 4), (1, 5), (2, 6), (3, 7),
]


def _rot_view(p, yaw_deg: float, pitch_deg: float):
    x, y, z = p
    ya = math.radians(yaw_deg)
    pa = math.radians(pitch_deg)
    cy, sy = math.cos(ya), math.sin(ya)
    x, z = x * cy + z * sy, -x * sy + z * cy
    cp, sp = math.cos(pa), math.sin(pa)
    y, z = y * cp - z * sp, y * sp + z * cp
    return x, y, z


def _project(p, cx: float, cy: float, scale: float):
    x, y, z = p
    f = 3.4
    cam_z = z + 5.2
    if cam_z < 0.35:
        cam_z = 0.35
    fct = f / cam_z
    return cx + x * fct * scale, cy - y * fct * scale


def _visible_preview() -> float:
    return st["preview"] if st["mode"] != "idle" else 0.0


def current_object():
    """当前物体的（旋转/位移/缩放），包含未提交的模态预览。"""
    pv = _visible_preview()
    yaw = st["obj_yaw"]
    off = st["obj_offset"]
    scl = st["obj_scale"]
    if st["mode"] == "rotate":
        yaw += pv
    elif st["mode"] == "grab":
        off += pv
    elif st["mode"] == "scale":
        scl *= max(0.05, 1.0 + pv / 100.0)
    return yaw, off, scl


def redraw() -> None:
    canvas.delete("all")
    w = max(1, int(canvas.winfo_width()))
    h = max(1, int(canvas.winfo_height()))
    cx = w / 2.0 + st["panx"]
    cy = h / 2.0 + st["pany"]
    scale = min(w, h) * 0.26

    # 地面网格（y = -1.6 平面）
    for i in range(-3, 4):
        p0 = _rot_view((i * 0.9, -1.6, -2.7), st["yaw"], st["pitch"])
        p1 = _rot_view((i * 0.9, -1.6, 2.7), st["yaw"], st["pitch"])
        q0 = _project(p0, cx, cy, scale)
        q1 = _project(p1, cx, cy, scale)
        canvas.create_line(q0[0], q0[1], q1[0], q1[1],
                           fill=GRID_MAJOR if i == 0 else GRID,
                           width=1)
        p0 = _rot_view((-2.7, -1.6, i * 0.9), st["yaw"], st["pitch"])
        p1 = _rot_view((2.7, -1.6, i * 0.9), st["yaw"], st["pitch"])
        q0 = _project(p0, cx, cy, scale)
        q1 = _project(p1, cx, cy, scale)
        canvas.create_line(q0[0], q0[1], q1[0], q1[1],
                           fill=GRID_MAJOR if i == 0 else GRID, width=1)

    # 世界坐标轴（视图旋转，不随物体变换）
    axes = [((0, 0, 0), (1.9, 0, 0), AXIS_X),
            ((0, 0, 0), (0, 1.9, 0), AXIS_Y),
            ((0, 0, 0), (0, 0, 1.9), AXIS_Z)]
    for a, b, color in axes:
        pa = _rot_view(a, st["yaw"], st["pitch"])
        pb = _rot_view(b, st["yaw"], st["pitch"])
        qa = _project(pa, cx, cy, scale)
        qb = _project(pb, cx, cy, scale)
        canvas.create_line(qa[0], qa[1], qb[0], qb[1], fill=color, width=2)

    # 物体：视图旋转之前先做物体自身的 yaw/scale/offset
    obj_yaw, obj_off, obj_scale = current_object()
    pts = []
    for (x, y, z) in CUBE_VERTS:
        x *= obj_scale
        y *= obj_scale
        z *= obj_scale
        ya = math.radians(obj_yaw)
        cyv, syv = math.cos(ya), math.sin(ya)
        x, z = x * cyv + z * syv, -x * syv + z * cyv
        x += obj_off
        p = _rot_view((x, y, z), st["yaw"], st["pitch"])
        pts.append(_project(p, cx, cy, scale))
    for i, j in CUBE_EDGES:
        canvas.create_line(pts[i][0], pts[i][1], pts[j][0], pts[j][1],
                           fill=CUBE_EDGE, width=2)
    for q in pts:
        canvas.create_oval(q[0] - 2.5, q[1] - 2.5, q[0] + 2.5, q[1] + 2.5,
                           fill=CUBE_VERT, outline="")

    # HUD
    mode_txt = st["mode"].upper()
    canvas.create_text(14, 12, anchor="nw", fill=HUD,
                       font=("Consolas", 10),
                       text=("View yaw %.1f  pitch %.1f  pan %.1f,%.1f\n"
                             "Mode %s   preview %+.2f   committed %+.2f\n"
                             "MMB orbit   Shift+MMB pan   G/S/R modal"
                             % (st["yaw"], st["pitch"], st["panx"], st["pany"],
                                mode_txt, st["preview"], st["committed"])))
    if st["focus"]:
        canvas.create_rectangle(4, 4, w - 4, h - 4, outline=FOCUS_COLOR,
                                width=2)


def update_title() -> None:
    parts = [
        BASE_TITLE,
        "M:" + st["mode"],
        "Y:%d" % round(st["yaw"]),
        "P:%d" % round(st["pitch"]),
        "X:%d,%d" % (round(st["panx"]), round(st["pany"])),
        "RN:%d" % st["rotate_moves"],
        "MN:%d" % st["middle_moves"],
        "GN:%d" % round(st["gap_max"] * 1000.0),
        "XF:%.2f" % st["committed"],
        "PV:%.2f" % st["preview"],
        "AX:" + (st["axis"] or "-"),
        "F:%d" % st["focus"],
        "K:%d" % st["keys"],
        "IG:%d" % st["ignored"],
        "SV:%d" % st["saves"],
        "CN:%d" % st["cancels"],
        "CM:%d" % st["commits"],
    ]
    root.title("|".join(parts))


def update_panel() -> None:
    obj_yaw, obj_off, obj_scale = current_object()
    panel_state.config(text=(
        "mode      : %s\n"
        "view yaw  : %8.2f\n"
        "view pitch: %8.2f\n"
        "pan       : %8.2f, %.2f\n"
        "obj yaw   : %8.2f\n"
        "obj offset: %8.2f\n"
        "obj scale : %8.3f\n"
        "preview   : %+8.2f\n"
        "committed : %+8.2f\n"
        "axis      : %s\n"
        "numeric   : %s\n"
        "middle    : down=%d moves=%d up=%d\n"
        "max gap   : %.1f ms\n"
        "keys      : %d  ignored=%d\n"
        "saves     : %d  cancels=%d  commits=%d"
        % (st["mode"], st["yaw"], st["pitch"], st["panx"], st["pany"],
           obj_yaw, obj_off, obj_scale, st["preview"], st["committed"],
           st["axis"] or "-", st["numeric"] or "-",
           st["mdown"], st["middle_moves"], st["mup"],
           st["gap_max"] * 1000.0, st["keys"], st["ignored"],
           st["saves"], st["cancels"], st["commits"])))
    panel_log.config(text="last: " + (st["last_event"] or "-"))


def refresh() -> None:
    redraw()
    update_title()
    update_panel()


def reset_modal() -> None:
    st["mode"] = "idle"
    st["axis"] = ""
    st["numeric"] = ""
    st["preview"] = 0.0


def commit_modal(source: str) -> None:
    if st["mode"] == "idle":
        return
    pv = st["preview"]
    if st["mode"] == "rotate":
        st["obj_yaw"] += pv
    elif st["mode"] == "grab":
        st["obj_offset"] += pv
    elif st["mode"] == "scale":
        st["obj_scale"] = max(0.05, st["obj_scale"] * (1.0 + pv / 100.0))
    st["committed"] = pv
    st["commits"] += 1
    st["last_event"] = "commit %s %+.2f by %s" % (st["mode"], pv, source)
    log_event("commit", mode=st["mode"], value=pv, source=source,
              axis=st["axis"], numeric=st["numeric"])
    reset_modal()


def apply_numeric_commit() -> bool:
    if not st["numeric"]:
        return False
    try:
        value = float(st["numeric"])
    except ValueError:
        return False
    if st["mode"] == "rotate":
        st["preview"] = value
    elif st["mode"] == "grab":
        st["preview"] = value
    elif st["mode"] == "scale":
        st["preview"] = value
    return True


# ---------------------------------------------------------------------------
# 鼠标：中键旋转 / Shift+中键平移
# ---------------------------------------------------------------------------

def on_enter(_event=None) -> None:
    st["inside"] = True
    st["last_event"] = "pointer enter viewport"


def on_leave(_event=None) -> None:
    st["inside"] = False
    st["last_event"] = "pointer leave viewport"


def on_middle_press(event) -> None:
    st["focus"] = 1
    st["mdown"] += 1
    st["last_x"] = float(event.x)
    st["last_y"] = float(event.y)
    st["start_x"] = float(event.x)
    st["start_y"] = float(event.y)
    st["last_motion_t"] = time.perf_counter()
    st["mode"] = "pan" if (event.state & 0x0001) else "orbit"
    st["last_event"] = "MMB down mode=" + st["mode"]
    log_event("middle_down", x=event.x, y=event.y, mode=st["mode"],
              shift=bool(event.state & 0x0001))
    root.focus_force()
    refresh()


def on_middle_motion(event) -> None:
    if st["mode"] not in ("orbit", "pan"):
        return
    now = time.perf_counter()
    gap = now - st["last_motion_t"]
    st["last_motion_t"] = now
    if gap > st["gap_max"]:
        st["gap_max"] = gap
    dx = float(event.x) - st["last_x"]
    dy = float(event.y) - st["last_y"]
    st["last_x"] = float(event.x)
    st["last_y"] = float(event.y)
    st["middle_moves"] += 1
    if st["mode"] == "orbit":
        st["yaw"] += dx * 0.55
        st["pitch"] = max(-89.0, min(89.0, st["pitch"] + dy * 0.45))
        st["rotate_moves"] += 1
    else:
        st["panx"] += dx
        st["pany"] += dy
        st["pan_moves"] += 1
    st["last_event"] = "MMB move dx=%.1f dy=%.1f gap=%.1fms" % (
        dx, dy, gap * 1000.0)
    log_event("middle_move", x=event.x, y=event.y, dx=dx, dy=dy,
              gap_ms=round(gap * 1000.0, 3), mode=st["mode"])
    refresh()


def on_middle_release(event) -> None:
    st["mup"] += 1
    st["last_event"] = "MMB up mode=" + st["mode"]
    log_event("middle_up", x=event.x, y=event.y, mode=st["mode"])
    st["mode"] = "idle"
    refresh()


def on_left_click(event) -> None:
    if st["mode"] != "idle":
        commit_modal("click")
    else:
        st["focus"] = 1
        st["last_event"] = "LMB focus"
        log_event("left_click", x=event.x, y=event.y, mode=st["mode"])
    root.focus_force()
    refresh()


def on_pointer_motion(event) -> None:
    """无按键移动：模态操作的活动量来自这里（Blender G/S/R 语义）。"""
    if st["mode"] == "idle":
        # 空闲时也跟踪指针，模态启动的基准点必须是「按键那一刻」的位置。
        st["last_x"] = float(event.x)
        st["last_y"] = float(event.y)
        return
    dx_total = float(event.x) - st["start_x"]
    if st["mode"] == "rotate":
        st["preview"] = dx_total * 0.55
    elif st["mode"] == "grab":
        st["preview"] = dx_total * 0.05
    elif st["mode"] == "scale":
        st["preview"] = dx_total * 0.10
    st["last_event"] = "modal motion dx=%.1f preview=%+.2f" % (
        dx_total, st["preview"])
    log_event("modal_motion", x=event.x, y=event.y, dx=dx_total,
              mode=st["mode"], preview=round(st["preview"], 3))
    refresh()


# ---------------------------------------------------------------------------
# 键盘：G/S/R 模态 + 数字输入 + Ctrl+S
# ---------------------------------------------------------------------------

def on_key(event) -> str:
    ks = event.keysym
    ch = event.char or ""
    st["keys"] += 1
    st["last_key"] = ks
    # 全局快捷键：不依赖鼠标区域（Blender 的 Ctrl+S 也是全局）
    if (event.state & 0x0004) and ks.lower() == "s":
        st["saves"] += 1
        st["last_event"] = "Ctrl+S save"
        log_event("key", keysym=ks, char=ch, mode=st["mode"],
                  inside=st["inside"], action="save")
        refresh()
        return "break"

    if not st["inside"]:
        st["ignored"] += 1
        st["last_event"] = "ignored key %r (pointer outside viewport)" % ks
        log_event("key", keysym=ks, char=ch, mode=st["mode"],
                  inside=False, action="ignored")
        refresh()
        return "break"

    if ks == "Escape":
        if st["mode"] != "idle":
            st["cancels"] += 1
            st["last_event"] = "Esc cancel " + st["mode"]
            log_event("key", keysym=ks, char=ch, mode=st["mode"],
                      inside=True, action="cancel")
            reset_modal()
            refresh()
            return "break"

    if st["mode"] == "idle":
        low = ks.lower()
        if low in ("g", "s", "r"):
            st["mode"] = {"g": "grab", "s": "scale", "r": "rotate"}[low]
            st["axis"] = ""
            st["numeric"] = ""
            st["preview"] = 0.0
            st["committed"] = 0.0
            st["start_x"] = float(canvas.winfo_pointerx()
                                  - canvas.winfo_rootx())
            st["start_y"] = float(canvas.winfo_pointery()
                                  - canvas.winfo_rooty())
            st["last_event"] = "modal start " + st["mode"]
            log_event("key", keysym=ks, char=ch, mode=st["mode"],
                      inside=True, action="modal_start")
            refresh()
            return "break"
    else:
        low = ks.lower()
        if low in ("x", "y", "z"):
            st["axis"] = low
            st["last_event"] = "axis " + low
            log_event("key", keysym=ks, char=ch, mode=st["mode"],
                      inside=True, action="axis", axis=low)
            refresh()
            return "break"
        if ch.isdigit() or ch in (".", "-", "+"):
            if len(st["numeric"]) < 12:
                st["numeric"] += ch
            st["last_event"] = "numeric " + st["numeric"]
            log_event("key", keysym=ks, char=ch, mode=st["mode"],
                      inside=True, action="numeric", numeric=st["numeric"])
            refresh()
            return "break"
        if ks == "BackSpace":
            st["numeric"] = st["numeric"][:-1]
            st["last_event"] = "numeric " + (st["numeric"] or "-")
            log_event("key", keysym=ks, char=ch, mode=st["mode"],
                      inside=True, action="backspace")
            refresh()
            return "break"
        if ks in ("Return", "KP_Enter"):
            if apply_numeric_commit():
                commit_modal("enter")
            else:
                commit_modal("enter")
            refresh()
            return "break"

    log_event("key", keysym=ks, char=ch, mode=st["mode"],
              inside=st["inside"], action="other")
    st["last_event"] = "key %r mode=%s" % (ks, st["mode"])
    refresh()
    return None


canvas.bind("<Enter>", on_enter)
canvas.bind("<Leave>", on_leave)
canvas.bind("<ButtonPress-2>", on_middle_press)
canvas.bind("<B2-Motion>", on_middle_motion)
canvas.bind("<ButtonRelease-2>", on_middle_release)
canvas.bind("<ButtonPress-1>", on_left_click)
canvas.bind("<Motion>", on_pointer_motion)
root.bind_all("<KeyPress>", on_key)


def widget_box(widget) -> list:
    return [int(widget.winfo_rootx()), int(widget.winfo_rooty()),
            int(widget.winfo_width()), int(widget.winfo_height())]


def publish_ready() -> None:
    root.update_idletasks()
    hwnd = ctypes.windll.user32.GetAncestor(root.winfo_id(), 2)  # GA_ROOT
    print("READY " + json.dumps({
        "hwnd": int(hwnd), "title": root.title(),
        "canvas": widget_box(canvas), "panel": widget_box(panel),
        "log": str(LOG_PATH),
    }, ensure_ascii=False), flush=True)


root.after(500, publish_ready)
refresh()
root.mainloop()
