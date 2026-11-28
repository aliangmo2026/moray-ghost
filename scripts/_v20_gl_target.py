"""v0.20 自建 OpenGL 硬件加速视口靶窗（Blender 渲染/事件模型的最接近替身）。

Tk Canvas 是 GDI 软件绘制；真实 3D 软件是 OpenGL/DirectX 视口，二者在
「画面能否被 BitBlt/PrintWindow 截到」「键盘是否走 WM_KEYDOWN」「UIA 是否
有控件树」上完全不同。本靶窗用 pygame + PyOpenGL 创建一个双缓冲 OpenGL
窗口，画线框立方体，并复刻：

- 中键拖拽旋转 / Shift+中键平移；
- G/S/R 模态 + 鼠标移动 + 左键/Enter 确认 + 数字输入；
- 指针在视口外时快捷键忽略（区域上下文）；
- 窗口标题输出确定性状态（M/Y/P/XF/CM/K/...）。

窗口标题：moray-v20-gl-<stem>|M:...|Y:...|P:...|X:...|XF:...|CM:...|K:...
就绪输出：READY {"hwnd":..., "client":[x,y,w,h], "renderer":..., "vendor":...}

用法：python _v20_gl_target.py <stem> [jsonl_path]
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass

STEM = sys.argv[1] if len(sys.argv) > 1 else "t"
BASE_TITLE = "moray-v20-gl-" + STEM
LOG_PATH = Path(sys.argv[2]) if len(sys.argv) > 2 else \
    Path(tempfile.gettempdir()) / ("moray_v20_gl_" + STEM + ".jsonl")

WIN_W, WIN_H = 960, 720
os.environ.setdefault("SDL_VIDEO_WINDOW_POS", "120,80")
os.environ.setdefault("SDL_VIDEO_CENTERED", "0")

import pygame  # noqa: E402
from OpenGL.GL import (  # noqa: E402
    GL_COLOR_BUFFER_BIT, GL_DEPTH_BUFFER_BIT, GL_DEPTH_TEST, GL_LINES,
    GL_MODELVIEW, GL_PROJECTION, glBegin, glClear, glClearColor,
    glColor3f, glDisable, glEnable, glEnd, glLoadIdentity, glMatrixMode,
    glPopMatrix, glPushMatrix, glRotatef, glScalef, glTranslatef,
    glVertex3f, glViewport,
)
from OpenGL.GLU import gluPerspective  # noqa: E402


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
    "yaw": 32.0, "pitch": -22.0, "panx": 0.0, "pany": 0.0,
    "obj_yaw": 0.0, "obj_offset": 0.0, "obj_scale": 1.0,
    "mode": "idle", "axis": "", "numeric": "", "preview": 0.0,
    "committed": 0.0, "focus": 0,
    "last_x": 0, "last_y": 0, "start_x": 0, "start_y": 0,
    "gap_max": 0.0, "last_motion_t": 0.0,
    "middle_moves": 0, "rotate_moves": 0, "pan_moves": 0,
    "keys": 0, "ignored": 0, "saves": 0, "cancels": 0, "commits": 0,
    "inside": True, "last_event": "",
}

CUBE_VERTS = [
    (-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
    (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1),
]
CUBE_EDGES = [
    (0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
    (0, 4), (1, 5), (2, 6), (3, 7),
]

pygame.init()
pygame.display.set_caption(BASE_TITLE)
screen = pygame.display.set_mode((WIN_W, WIN_H), pygame.OPENGL | pygame.DOUBLEBUF)
wm = pygame.display.get_wm_info()
HWND = int(wm.get("window") or 0)

# 固定窗口位置（SDL_VIDEO_WINDOW_POS 有时被 WM 忽略，这里再钉一次）
ctypes.windll.user32.SetWindowPos(HWND, 0, 120, 80, WIN_W, WIN_H, 0x0040)

vendor = ""
renderer = "unknown"
try:
    from OpenGL.GL import glGetString, GL_VENDOR, GL_RENDERER  # noqa: E402
    vendor = (glGetString(GL_VENDOR) or b"").decode("utf-8", "replace")
    renderer = (glGetString(GL_RENDERER) or b"").decode("utf-8", "replace")
except Exception:  # noqa: BLE001
    renderer = "unknown"

glEnable(GL_DEPTH_TEST)
glClearColor(0.043, 0.059, 0.086, 1.0)


def client_box() -> list:
    rect = wt.RECT()
    ctypes.windll.user32.GetClientRect(HWND, ctypes.byref(rect))
    pt = wt.POINT(0, 0)
    ctypes.windll.user32.ClientToScreen(HWND, ctypes.byref(pt))
    return [int(pt.x), int(pt.y), int(rect.right), int(rect.bottom)]


def update_title() -> None:
    parts = [
        BASE_TITLE, "M:" + st["mode"],
        "Y:%d" % round(st["yaw"]), "P:%d" % round(st["pitch"]),
        "X:%d,%d" % (round(st["panx"]), round(st["pany"])),
        "RN:%d" % st["rotate_moves"], "MN:%d" % st["middle_moves"],
        "GN:%d" % round(st["gap_max"] * 1000.0),
        "XF:%.2f" % st["committed"], "PV:%.2f" % st["preview"],
        "AX:" + (st["axis"] or "-"), "F:%d" % st["focus"],
        "K:%d" % st["keys"], "IG:%d" % st["ignored"],
        "SV:%d" % st["saves"], "CN:%d" % st["cancels"],
        "CM:%d" % st["commits"],
    ]
    pygame.display.set_caption("|".join(parts))


def reset_modal() -> None:
    st["mode"] = "idle"
    st["axis"] = ""
    st["numeric"] = ""
    st["preview"] = 0.0


def current_object():
    pv = st["preview"] if st["mode"] != "idle" else 0.0
    yaw, off, scl = st["obj_yaw"], st["obj_offset"], st["obj_scale"]
    if st["mode"] == "rotate":
        yaw += pv
    elif st["mode"] == "grab":
        off += pv
    elif st["mode"] == "scale":
        scl *= max(0.05, 1.0 + pv / 100.0)
    return yaw, off, scl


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
    st["last_event"] = "commit %s %+.2f" % (st["mode"], pv)
    log_event("commit", mode=st["mode"], value=pv, source=source,
              axis=st["axis"], numeric=st["numeric"])
    reset_modal()


def draw_scene() -> None:
    w, h = screen.get_size()
    glViewport(0, 0, w, h)
    glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)
    glMatrixMode(GL_PROJECTION)
    glLoadIdentity()
    gluPerspective(45.0, max(1e-3, w / float(h)), 0.1, 100.0)
    glMatrixMode(GL_MODELVIEW)
    glLoadIdentity()
    glTranslatef(st["panx"] / 180.0, -st["pany"] / 180.0, -7.0)
    glRotatef(st["pitch"], 1.0, 0.0, 0.0)
    glRotatef(st["yaw"], 0.0, 1.0, 0.0)

    # 地面网格
    glBegin(GL_LINES)
    for i in range(-4, 5):
        t = i * 0.8
        glColor3f(0.10, 0.13, 0.18)
        glVertex3f(t, -1.8, -3.2)
        glVertex3f(t, -1.8, 3.2)
        glVertex3f(-3.2, -1.8, t)
        glVertex3f(3.2, -1.8, t)
    glEnd()

    # 坐标轴
    glBegin(GL_LINES)
    glColor3f(0.88, 0.42, 0.46)
    glVertex3f(0, 0, 0)
    glVertex3f(2.2, 0, 0)
    glColor3f(0.60, 0.76, 0.47)
    glVertex3f(0, 0, 0)
    glVertex3f(0, 2.2, 0)
    glColor3f(0.38, 0.69, 0.94)
    glVertex3f(0, 0, 0)
    glVertex3f(0, 0, 2.2)
    glEnd()

    # 物体
    obj_yaw, obj_off, obj_scale = current_object()
    glPushMatrix()
    glTranslatef(obj_off, 0.0, 0.0)
    glRotatef(obj_yaw, 0.0, 1.0, 0.0)
    glScalef(obj_scale, obj_scale, obj_scale)
    glColor3f(0.55, 0.88, 1.0)
    glBegin(GL_LINES)
    for i, j in CUBE_EDGES:
        glVertex3f(*CUBE_VERTS[i])
        glVertex3f(*CUBE_VERTS[j])
    glEnd()
    glPopMatrix()


def inside_viewport(pos) -> bool:
    x, y = int(pos[0]), int(pos[1])
    return 0 <= x < WIN_W and 0 <= y < WIN_H


def on_middle_down(pos) -> None:
    st["focus"] = 1
    st["start_x"], st["start_y"] = int(pos[0]), int(pos[1])
    st["last_x"], st["last_y"] = int(pos[0]), int(pos[1])
    st["last_motion_t"] = time.perf_counter()
    shift = bool(pygame.key.get_mods() & pygame.KMOD_SHIFT)
    st["mode"] = "pan" if shift else "orbit"
    log_event("middle_down", x=int(pos[0]), y=int(pos[1]), mode=st["mode"],
              shift=shift)
    st["last_event"] = "MMB down " + st["mode"]


def on_middle_motion(pos) -> None:
    if st["mode"] not in ("orbit", "pan"):
        return
    now = time.perf_counter()
    gap = now - st["last_motion_t"]
    st["last_motion_t"] = now
    st["gap_max"] = max(st["gap_max"], gap)
    dx = int(pos[0]) - st["last_x"]
    dy = int(pos[1]) - st["last_y"]
    st["last_x"], st["last_y"] = int(pos[0]), int(pos[1])
    st["middle_moves"] += 1
    if st["mode"] == "orbit":
        st["yaw"] += dx * 0.55
        st["pitch"] = max(-89.0, min(89.0, st["pitch"] + dy * 0.45))
        st["rotate_moves"] += 1
    else:
        st["panx"] += dx
        st["pany"] += dy
        st["pan_moves"] += 1
    log_event("middle_move", x=int(pos[0]), y=int(pos[1]), dx=dx, dy=dy,
              gap_ms=round(gap * 1000.0, 3), mode=st["mode"])


def on_middle_up(pos) -> None:
    log_event("middle_up", x=int(pos[0]), y=int(pos[1]), mode=st["mode"])
    st["last_event"] = "MMB up"
    st["mode"] = "idle"


def on_pointer_motion(pos) -> None:
    st["inside"] = inside_viewport(pos)
    if st["mode"] == "idle":
        st["last_x"], st["last_y"] = int(pos[0]), int(pos[1])
        return
    dx_total = int(pos[0]) - st["start_x"]
    if st["mode"] == "rotate":
        st["preview"] = dx_total * 0.55
    elif st["mode"] == "grab":
        st["preview"] = dx_total * 0.05
    elif st["mode"] == "scale":
        st["preview"] = dx_total * 0.10
    log_event("modal_motion", x=int(pos[0]), y=int(pos[1]), dx=dx_total,
              mode=st["mode"], preview=round(st["preview"], 3))


def on_key(key: int, mod: int, unicode_ch: str) -> None:
    st["keys"] += 1
    name = pygame.key.name(key)
    if (mod & pygame.KMOD_CTRL) and key == pygame.K_s:
        st["saves"] += 1
        log_event("key", key=name, mode=st["mode"], action="save")
        return
    if not st["inside"]:
        st["ignored"] += 1
        log_event("key", key=name, mode=st["mode"], inside=False,
                  action="ignored")
        return
    if key == pygame.K_ESCAPE and st["mode"] != "idle":
        st["cancels"] += 1
        log_event("key", key=name, mode=st["mode"], action="cancel")
        reset_modal()
        return
    if st["mode"] == "idle":
        if key in (pygame.K_g, pygame.K_s, pygame.K_r):
            st["mode"] = {pygame.K_g: "grab", pygame.K_s: "scale",
                          pygame.K_r: "rotate"}[key]
            st["axis"] = ""
            st["numeric"] = ""
            st["preview"] = 0.0
            st["committed"] = 0.0
            st["start_x"] = st["last_x"]
            st["start_y"] = st["last_y"]
            log_event("key", key=name, mode=st["mode"], action="modal_start")
            st["last_event"] = "modal start " + st["mode"]
            return
    else:
        if key in (pygame.K_x, pygame.K_y, pygame.K_z):
            st["axis"] = name
            log_event("key", key=name, mode=st["mode"], action="axis",
                      axis=name)
            return
        if unicode_ch and (unicode_ch.isdigit() or unicode_ch in ".-+"):
            if len(st["numeric"]) < 12:
                st["numeric"] += unicode_ch
            log_event("key", key=name, mode=st["mode"], action="numeric",
                      numeric=st["numeric"])
            return
        if key == pygame.K_BACKSPACE:
            st["numeric"] = st["numeric"][:-1]
            return
        if key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            if st["numeric"]:
                try:
                    st["preview"] = float(st["numeric"])
                except ValueError:
                    pass
            commit_modal("enter")
            return
    log_event("key", key=name, mode=st["mode"], inside=st["inside"],
              action="other")


def main() -> int:
    clock = pygame.time.Clock()
    running = True
    frames = 0
    ready_sent = False
    last_title = 0.0
    while running:
        now = time.perf_counter()
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                running = False
            elif event.type == pygame.MOUSEBUTTONDOWN:
                if event.button == 2:
                    on_middle_down(event.pos)
                elif event.button == 1:
                    if st["mode"] != "idle":
                        commit_modal("click")
                    else:
                        st["focus"] = 1
                        log_event("left_click", x=event.pos[0],
                                  y=event.pos[1], mode=st["mode"])
            elif event.type == pygame.MOUSEBUTTONUP:
                if event.button == 2:
                    on_middle_up(event.pos)
            elif event.type == pygame.MOUSEMOTION:
                if event.buttons[1]:
                    on_middle_motion(event.pos)
                else:
                    on_pointer_motion(event.pos)
            elif event.type == pygame.KEYDOWN:
                on_key(event.key, pygame.key.get_mods(), event.unicode)

        draw_scene()
        pygame.display.flip()
        frames += 1
        if now - last_title >= 0.08:
            update_title()
            last_title = now
        if not ready_sent and frames >= 3:
            ready_sent = True
            print("READY " + json.dumps({
                "hwnd": HWND, "client": client_box(),
                "vendor": vendor, "renderer": renderer,
                "log": str(LOG_PATH),
            }, ensure_ascii=False), flush=True)
        clock.tick(60)
    pygame.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
