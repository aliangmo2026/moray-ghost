"""v0.19 安全三层防护自测：物理级黑名单 + 只读模式 + 可视化审计。

覆盖（全部**零物理输入**：门禁在零输入前拒绝 / virtual 投递自建 Tk 靶窗）：
  A 物理级黑名单纯函数：GHOST_PROTECTED_TITLES 硬编码值 + 全部关键词命中
  B controller 门禁：锁前（run_action）+ 锁内（_gate_target_window）→
    403 PROTECTED_WINDOW + protected_window_block 审计（trace_id 同链）
  C 真实 Tk 靶窗（win32 GetWindowText 实弹）：无论 API 传什么 hwnd，
    标题含受保护关键词 → 拒绝；隐私红线优先级（肖悦 → PRIVATE_WINDOW_FORBIDDEN）；
    /window/list 标注 protected
  D 只读模式：env 解析三态 + 一切输入动作 403 READ_ONLY_MODE + CDP 写拦截 +
    screenshot 能力照常 + 解除后 virtual type 可投递
  E audit_viewer：分类/渲染纯函数 + CLI 冒烟（临时 JSONL）

运行：
    .venv\\Scripts\\python.exe scripts\\test_v19_security_layers.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 只读模式是 .env 全局姿态（true）；本测试需要验证"解除后可投递"的反向路径，
# 在 config 导入前显式钉住 false，用 config.READ_ONLY_MODE 属性在进程内切换姿态。
os.environ["GHOST_READ_ONLY_MODE"] = "false"

# DPI 顺序红线（抓屏/窗口坐标之前）
from app.core import dpi_awareness  # noqa: F401,E402

import psutil  # noqa: E402

from app.core import audit_sink, browser_driver, config, controller  # noqa: E402
from app.core import safety_gate, screen_mss, tracing  # noqa: E402
from app.core import window_locator  # noqa: E402

RESULTS: List[bool] = []
FIXTURE = ROOT / "scripts" / "_v19_security_target.py"
AUDIT_PATH = config.AUDIT_PATH
VIEWER = ROOT / "scripts" / "audit_viewer.py"


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append(bool(ok))
    print("[{}] {}{}".format("PASS" if ok else "FAIL", name,
                             ("  | " + detail) if detail else ""), flush=True)
    return bool(ok)


def _audit_rows() -> List[Dict[str, Any]]:
    try:
        with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except ValueError:
            continue
    return out


def _force_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


# ---------------------------------------------------------------------------
# A 物理级黑名单（纯函数，无窗口操作）
# ---------------------------------------------------------------------------

def part_a_blacklist() -> None:
    print("\n-- A 物理级黑名单（纯函数） --")
    check("A1 主仓钦定硬编码值一字不差",
          tuple(window_locator.GHOST_PROTECTED_TITLES)
          == ("莫光良", "肖悦", "微信", "支付宝", "银行", "密码"),
          repr(window_locator.GHOST_PROTECTED_TITLES))
    for tok in ("莫光良", "肖悦", "微信", "支付宝", "银行", "密码"):
        check("A2 命中 {!r}".format(tok),
              window_locator.protected_title_token("演示 - {} - 靶窗".format(tok))
              == tok)
    check("A3 非黑名单英文词放行 + 「密码」子串命中",
          window_locator.protected_title_token("Bank") is None
          and window_locator.protected_title_token("密码：123") == "密码")
    check("A4 正常靶窗标题放行",
          window_locator.protected_title_token("Ghost v19 安全靶窗 · abc123")
          is None)
    check("A5 空标题放行", window_locator.protected_title_token("") is None
          and window_locator.protected_title_token(None) is None)
    gate = safety_gate.redline_window(
        {"title": "XX银行网上银行 - 转账", "process": "bank.exe"})
    check("A6 redline_window 兜底返回受保护拒绝理由",
          bool(gate) and "protected-window" in str(gate), str(gate)[:90])
    gate2 = safety_gate.redline_window(
        {"title": "Ghost v19 安全靶窗", "process": "python.exe"})
    check("A7 正常窗口门禁放行", gate2 is None, str(gate2))


# ---------------------------------------------------------------------------
# B controller 门禁（锁前 + 锁内；monkeypatch window_info，镜像 v19 B2）
# ---------------------------------------------------------------------------

def part_b_controller_gates() -> None:
    print("\n-- B controller 物理级门禁（锁前 + 锁内） --")
    orig = safety_gate.window_info
    hit_rows: List[Dict[str, Any]] = []
    try:
        for tok in ("微信", "支付宝", "银行", "密码"):
            title = "{} - {}中心".format(tok, tok)
            safety_gate.window_info = lambda hwnd, _t=title: {
                "hwnd": int(hwnd), "pid": 4242,
                "process": "protected-app.exe", "title": _t}
            trace = "tr-v19-sec-{}".format(tok)
            err: Optional[BaseException] = None
            with tracing.use(trace):
                try:
                    controller.run_action({
                        "action": "click", "x": 100, "y": 100, "hwnd": 424242,
                        "channel": "virtual",
                        "capabilities": {"allowed_windows": ["protected-app.exe"]},
                        "trace_id": trace})
                except BaseException as exc:  # noqa: BLE001
                    err = exc
            check("B1 {} 锁前 → 403 PROTECTED_WINDOW".format(tok),
                  isinstance(err, controller.ProtectedWindowError)
                  and err.error == "PROTECTED_WINDOW"
                  and getattr(err, "status", 0) == 403,
                  type(err).__name__ + ": " + str(err)[:90])
            rows = [r for r in _audit_rows()
                    if r.get("event") == "protected_window_block"
                    and r.get("trace_id") == trace]
            hit_rows.extend(rows)
            check("B2 {} protected_window_block 审计同链".format(tok),
                  bool(rows) and tok in str(rows[-1].get("title")),
                  str(rows[-1:])[:150])

        # 锁内复核（moveTo 之前零输入）：同一窗口标题在动作间隙被换掉也不放过
        safety_gate.window_info = lambda hwnd: {
            "hwnd": int(hwnd), "pid": 4242, "process": "protected-app.exe",
            "title": "密码:请输入支付密码"}
        err2: Optional[BaseException] = None
        with tracing.use("tr-v19-sec-lockinner"):
            try:
                controller._gate_target_window(
                    "click", {"allowed_windows": ["protected-app.exe"]},
                    424242, 1, "jpeg", 70, "lock-inner: ", None)
            except BaseException as exc:  # noqa: BLE001
                err2 = exc
        check("B3 锁内复核 → PROTECTED_WINDOW（零输入前拒绝）",
              isinstance(err2, controller.ProtectedWindowError)
              and str(err2).startswith("lock-inner: "),
              type(err2).__name__ + ": " + str(err2)[:90])
    finally:
        safety_gate.window_info = orig
    check("B4 拒绝理由含黑名单令牌与零输入声明",
          bool(hit_rows) and "zero input" in str(hit_rows[-1].get("detail")),
          str(hit_rows[-1].get("detail"))[:120])


# ---------------------------------------------------------------------------
# C 真实 Tk 靶窗（win32 实弹）+ /window/list 标注
# ---------------------------------------------------------------------------

def _start_fixture(title: str, geometry: str = "560x240+120+120") -> tuple:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, str(FIXTURE), "--title", title,
         "--geometry", geometry],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", env=env,
        cwd=str(ROOT))
    lines: "queue.Queue[str]" = queue.Queue()

    def _reader() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                lines.put(line.rstrip("\r\n"))
        finally:
            lines.put("__EOF__")

    threading.Thread(target=_reader, name="v19-sec-fixture",
                     daemon=True).start()
    return proc, lines


def _await_ready(lines: "queue.Queue[str]", timeout: float = 20.0
                 ) -> tuple:
    hwnd: Optional[int] = None
    title = ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=max(0.1, deadline - time.monotonic()))
        except queue.Empty:
            break
        if line.startswith("READY "):
            hwnd = int(line.split()[1])
        elif line.startswith("TITLE "):
            title = line[6:]
        if hwnd and title:
            break
    return hwnd, title


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            try:
                child.kill()
            except Exception:  # noqa: BLE001
                pass
        parent.kill()
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
    try:
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def part_c_real_window() -> tuple:
    """返回 (中性靶窗 hwnd, 未杀的中性靶窗进程)；进程由 main() 统一回收。"""
    print("\n-- C 真实 Tk 靶窗（win32 标题实弹，零输入） --")
    proc_p: Optional[subprocess.Popen] = None
    proc_n: Optional[subprocess.Popen] = None
    hwnd: Optional[int] = None
    neutral: Optional[int] = None
    try:
        proc_p, lines_p = _start_fixture(
            "微信支付 - 自建演示靶窗 v19sec")
        hwnd, title = _await_ready(lines_p)
        check("C1 受保护标题靶窗启动", bool(hwnd) and "微信" in title,
              "hwnd={} title={!r}".format(hwnd, title))
        if hwnd:
            check("C2 /window/list 标注 protected=True 且 private=False",
                  any(w.get("hwnd") == hwnd and w.get("protected") is True
                      and w.get("private") is False
                      for w in window_locator.list_windows()),
                  "枚举 {} 行".format(len(window_locator.list_windows())))
            trace = "tr-v19-sec-real"
            err: Optional[BaseException] = None
            with tracing.use(trace):
                try:
                    controller.run_action({
                        "action": "click", "x": 280, "y": 120, "hwnd": hwnd,
                        "channel": "virtual",
                        "capabilities": {"allowed_windows": ["python.exe"]},
                        "trace_id": trace})
                except BaseException as exc:  # noqa: BLE001
                    err = exc
            check("C3 无论 API 传什么 hwnd：真实标题命中 → 403 PROTECTED_WINDOW",
                  isinstance(err, controller.ProtectedWindowError),
                  type(err).__name__ + ": " + str(err)[:100])
            rows = [r for r in _audit_rows()
                    if r.get("event") == "protected_window_block"
                    and r.get("trace_id") == trace and r.get("hwnd") == hwnd]
            check("C4 审计含真实 hwnd 与窗口标题", bool(rows),
                  str(rows[-1:])[:150])
            check("C5 靶窗进程未被误伤（零输入实弹后仍存活）",
                  proc_p.poll() is None, "exitcode={!r}".format(proc_p.poll()))

        proc_n, lines_n = _start_fixture("Ghost v19 安全靶窗 · v19sec")
        neutral, ntitle = _await_ready(lines_n)
        check("C6 中性标题靶窗启动", bool(neutral) and bool(ntitle),
              "hwnd={} title={!r}".format(neutral, ntitle))
        if neutral:
            check("C7 /window/list 对中性窗口不标注 protected",
                  any(w.get("hwnd") == neutral and w.get("protected") is False
                      for w in window_locator.list_windows()))

        # 隐私红线优先级：账号名窗口报 PRIVATE_WINDOW_FORBIDDEN（更具体语义）
        proc_acc, lines_acc = _start_fixture("肖悦-网课自建靶窗 v19sec")
        hwnd_acc, _t2 = _await_ready(lines_acc)
        try:
            if hwnd_acc:
                err_acc: Optional[BaseException] = None
                try:
                    controller.run_action({
                        "action": "click", "x": 280, "y": 120,
                        "hwnd": hwnd_acc, "channel": "virtual",
                        "capabilities": {"allowed_windows": ["python.exe"]},
                        "trace_id": "tr-v19-sec-private"})
                except BaseException as exc:  # noqa: BLE001
                    err_acc = exc
                check("C8 账号名窗口 → PRIVATE_WINDOW_FORBIDDEN（优先于受保护层）",
                      isinstance(err_acc, controller.PrivateWindowForbiddenError),
                      type(err_acc).__name__ + ": " + str(err_acc)[:90])
        finally:
            _kill_tree(proc_acc)
    finally:
        if proc_p is not None:
            _kill_tree(proc_p)
        # proc_n（中性靶窗）留给 part_d 的 D11 投递验证，由 main() 统一回收
    return neutral, proc_n


# ---------------------------------------------------------------------------
# D 只读模式
# ---------------------------------------------------------------------------

def _probe_env(value: str) -> bool:
    """子进程探针：显式环境变量 → config.READ_ONLY_MODE（env 优先于 .env）。"""
    env = dict(os.environ)
    env["GHOST_READ_ONLY_MODE"] = value
    env["PYTHONIOENCODING"] = "utf-8"
    out = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, r'" + str(ROOT) + "'); "
         "from app.core import config; print(int(config.READ_ONLY_MODE))"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(ROOT), timeout=60)
    return out.returncode == 0 and out.stdout.strip().endswith("1")


def _probe_env_unset() -> bool:
    """子进程探针：不设 env → 读 .env 姿态（当前 .env 已置 true）。"""
    env = dict(os.environ)
    env.pop("GHOST_READ_ONLY_MODE", None)
    env["PYTHONIOENCODING"] = "utf-8"
    out = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, r'" + str(ROOT) + "'); "
         "from app.core import config; print(int(config.READ_ONLY_MODE))"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(ROOT), timeout=60)
    return out.returncode == 0 and out.stdout.strip().endswith("1")


def part_d_read_only(neutral: Optional[int]) -> None:
    print("\n-- D 只读模式（GHOST_READ_ONLY_MODE） --")
    check("D1 env=true → config 只读开启", _probe_env("true"))
    check("D2 env=false → 进程变量优先于 .env（测试逃生口成立）",
          not _probe_env("false"))
    check("D3 .env 姿态=只读开启（演示保护 posture 已生效）",
          _probe_env_unset())

    saved = config.READ_ONLY_MODE
    try:
        config.READ_ONLY_MODE = True
        caps = {"allowed_windows": ["python.exe"]}
        blocked_events = 0
        for action, payload in (
                ("click", {"action": "click", "x": 10, "y": 10,
                           "channel": "virtual", "hwnd": neutral or 1,
                           "capabilities": caps}),
                ("type", {"action": "type", "text": "hello", "x": 10, "y": 10,
                          "channel": "virtual", "hwnd": neutral or 1,
                          "capabilities": caps}),
                ("drag", {"action": "drag", "x": 10, "y": 10, "x2": 60, "y2": 60,
                          "channel": "virtual", "hwnd": neutral or 1,
                          "capabilities": caps}),
                ("hotkey", {"action": "hotkey", "text": "ctrl+s", "x": 10,
                            "y": 10, "channel": "virtual",
                            "hwnd": neutral or 1, "capabilities": caps}),
                ("scroll", {"action": "scroll", "dy": 120, "x": 10, "y": 10,
                            "channel": "virtual", "hwnd": neutral or 1,
                            "capabilities": caps}),
                ("move", {"action": "move", "x": 10, "y": 10})):
            err: Optional[BaseException] = None
            try:
                controller.run_action(dict(payload, trace_id="tr-v19-ro"))
            except BaseException as exc:  # noqa: BLE001
                err = exc
            ok = (isinstance(err, controller.ReadOnlyModeError)
                  and err.error == "READ_ONLY_MODE"
                  and getattr(err, "status", 0) == 403)
            blocked_events += int(bool([r for r in _audit_rows()
                                        if r.get("event") == "read_only_block"
                                        and r.get("trace_id") == "tr-v19-ro"
                                        and r.get("action") == action]))
            check("D4 {} → 403 READ_ONLY_MODE（零输入）".format(action), ok,
                  type(err).__name__ + ": " + str(err)[:80])

        rows = [r for r in _audit_rows()
                if r.get("event") == "read_only_block"
                and r.get("trace_id") == "tr-v19-ro"]
        check("D5 每次拦截均写 read_only_block 审计",
              len(rows) >= 6 and blocked_events >= 6,
              "审计 {} 行 / 归位 {} 事件".format(len(rows), blocked_events))

        # 只读模式不影响只读能力：screenshot 不是输入动作（仍报 400 语义），
        # 抓屏引擎照常工作（/screenshot 与 analyze_screen 的底座）
        err_shot: Optional[BaseException] = None
        try:
            controller.run_action({"action": "screenshot"})
        except BaseException as exc:  # noqa: BLE001
            err_shot = exc
        check("D6 screenshot 不是 run_action 输入动作（400 语义，非只读拦截）",
              isinstance(err_shot, controller.SafetyError)
              and "unsupported action" in str(err_shot),
              type(err_shot).__name__ + ": " + str(err_shot)[:80])
        img, _origin = screen_mss.grab(1)
        check("D7 抓屏引擎照常工作（screenshot/analyze 底座不受限）",
              img is not None, "size={}".format(getattr(img, "size", None)))

        # CDP 通道：写操作拦截，只读 ops 放行（镜像 v19 B6/B7 夹具）
        class _Page:
            url = "https://example.com/demo"

            def title(self):
                return "自建演示页"

        class _ProtectedPage:
            url = "https://pay.example.com/demo"

            def title(self):
                return "支付宝 - 演示页"

        class _Driver(browser_driver._Driver):
            def __init__(self, page):
                self._page = page

            def pick_page(self, tab):
                return self._page

            def shot_b64(self, page):
                return "ZmFrZQ=="

        driver = _Driver(_Page())
        err_cdp: Optional[BaseException] = None
        try:
            driver._run_op_once("fill", {"selector": "x", "text": "y"})
        except BaseException as exc:  # noqa: BLE001
            err_cdp = exc
        check("D8 CDP 写操作 → 403 READ_ONLY_MODE",
              isinstance(err_cdp, browser_driver.BrowserError)
              and err_cdp.status == 403
              and err_cdp.error == "READ_ONLY_MODE",
              str(err_cdp)[:110])
        shot = driver._run_op_once("screenshot", {})
        check("D9 CDP 只读 screenshot 仍放行",
              shot.get("image_b64") == "ZmFrZQ==", str(shot)[:80])

        # 受保护黑名单在 CDP 通道同样生效（只读模式解除后验证，避免语义混淆）
        config.READ_ONLY_MODE = False
        driver_pay = _Driver(_ProtectedPage())
        err_prot: Optional[BaseException] = None
        try:
            driver_pay._run_op_once("click", {"selector": "x"})
        except BaseException as exc:  # noqa: BLE001
            err_prot = exc
        check("D10 CDP 写操作对受保护标题 tab → 403 PROTECTED_WINDOW",
              isinstance(err_prot, browser_driver.BrowserError)
              and err_prot.status == 403
              and err_prot.error == "PROTECTED_WINDOW",
              str(err_prot)[:110])

        # 解除只读：virtual type 投递自建中性靶窗（verify=false，零物理输入）
        if neutral:
            err_ok: Optional[BaseException] = None
            result: Dict[str, Any] = {}
            try:
                result = controller.run_action({
                    "action": "type", "text": "v19sec", "hwnd": neutral,
                    "channel": "virtual", "verify": False,
                    "virtual_fallback": False,
                    "capabilities": caps,
                    "trace_id": "tr-v19-ro-off"})
            except BaseException as exc:  # noqa: BLE001
                err_ok = exc
            check("D11 解除只读后 virtual type 可投递（零物理输入）",
                  err_ok is None and result.get("ok") is True
                  and result.get("channel") == "virtual",
                  (type(err_ok).__name__ + ": " + str(err_ok)[:80])
                  if err_ok else str(result.get("virtual"))[:110])
    finally:
        config.READ_ONLY_MODE = saved


# ---------------------------------------------------------------------------
# E audit_viewer
# ---------------------------------------------------------------------------

def _load_viewer():
    spec = importlib.util.spec_from_file_location("audit_viewer", VIEWER)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def part_e_viewer() -> None:
    print("\n-- E audit_viewer 分类与 CLI --")
    viewer = _load_viewer()
    red, _ = viewer.classify({"event": "protected_window_block"})
    check("E1 protected_window_block → 红", red == "red")
    red2, _ = viewer.classify({"event": "action", "ok": False, "status": 403})
    check("E2 status=403 → 红", red2 == "red")
    red3, _ = viewer.classify({"event": "read_only_block"})
    check("E3 read_only_block → 红", red3 == "red")
    green, _ = viewer.classify({"event": "action", "ok": True, "status": 200})
    check("E4 status=200 → 绿", green == "green")
    yellow, _ = viewer.classify({"event": "virtual_fallback"})
    check("E5 virtual_fallback → 黄", yellow == "yellow")
    dim, _ = viewer.classify({"event": "wait_state"})
    check("E6 信息事件 → 暗灰", dim == "dim")
    text = viewer.render_row({"ts": "2026-11-22T10:00:00.000",
                              "event": "protected_window_block",
                              "action": "click", "title": "微信 - 支付",
                              "trace_id": "tr-v19-sec-x"})
    check("E7 渲染含事件/动作/标题",
          ("protected_window_block" in text and "click" in text
           and "微信" in text), text[:120])

    # CLI 冒烟：临时 JSONL → --no-follow --plain
    with tempfile.TemporaryDirectory(prefix="v19sec-viewer-") as tmp:
        fake = Path(tmp) / "ghost_audit.jsonl"
        rows = [
            {"ts": "2026-11-22T10:00:00.000", "event": "protected_window_block",
             "action": "click", "title": "微信支付 - 靶窗", "status": 403},
            {"ts": "2026-11-22T10:00:01.000", "event": "action", "ok": True,
             "status": 200, "action": "type"},
            {"ts": "2026-11-22T10:00:02.000", "event": "virtual_fallback",
             "action": "click"},
            "not-a-json-line",
        ]
        fake.write_text("\n".join(
            r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
            for r in rows) + "\n", encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        out = subprocess.run(
            [sys.executable, "-I", str(VIEWER), "--file", str(fake),
             "--no-follow", "--plain", "--lines", "10"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, cwd=str(ROOT), timeout=60)
        combined = (out.stdout or "") + (out.stderr or "")
        check("E8 CLI 冒烟退出码 0", out.returncode == 0,
              "rc={} {}".format(out.returncode, combined[-160:]))
        check("E9 CLI 输出含拦截/成功与记分牌",
              "protected_window_block" in combined
              and "200" in combined and "拦截" in combined,
              combined[:180].replace("\n", " ⏎ "))


def main(argv: Optional[List[str]] = None) -> int:
    _force_utf8()
    print("== v0.19 安全三层防护自测（零物理输入） ==")
    neutral: Optional[int] = None
    proc_n: Optional[subprocess.Popen] = None
    try:
        part_a_blacklist()
        part_b_controller_gates()
        neutral, proc_n = part_c_real_window()
        part_d_read_only(neutral)
        part_e_viewer()
    finally:
        if proc_n is not None:
            _kill_tree(proc_n)
    total = len(RESULTS)
    passed = sum(1 for r in RESULTS if r)
    print("\n== 结果：{}/{} PASS ==".format(passed, total))
    try:
        audit_sink.write("v19_security_layers", ok=bool(passed == total),
                         passed=passed, total=total)
    except Exception:  # noqa: BLE001
        pass
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
