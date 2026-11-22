"""《MoRay-Tutor 架构与性能白皮书》生成器（v0.19）。

比赛 PPT 核心素材：把 v0.5 → v0.19 的测试战报、代码规模、安全拦截数据、
并发性能数据汇总成一份 Markdown 白皮书（docs/whitepaper_architecture.md）。

数据来源分两类，白皮书内逐节标注，绝不混淆：
- 【登记】历史实测战报（各 test_v*.py 的 PASS 数，与 README 战报区同源，
  最终出处 = 各版本的 git 提交）；
- 【实测】本脚本现场采集：代码行数统计 + data/ghost_audit.jsonl 审计账本
  解析（拦截事件/trace 链/并发行距推算）。

纯标准库实现；只读（除写出白皮书本身），零输入、零窗口。

运行：
    .venv\\Scripts\\python.exe scripts\\gen_architecture_report.py
    .venv\\Scripts\\python.exe scripts\\gen_architecture_report.py --out docs\\whitepaper_architecture.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = ROOT / "docs" / "whitepaper_architecture.md"
AUDIT_PATH = ROOT / "data" / "ghost_audit.jsonl"

# ---------------------------------------------------------------------------
# 【登记】历史实测战报（与 README「测试战报」区同源；出处 = 各版本 git 提交）
# ---------------------------------------------------------------------------

TEST_REGISTRY: List[Dict[str, str]] = [
    {"ver": "v0.5",  "suite": "test_v050_platform.py",              "n": "33",  "scope": "平台抽象 / 任务队列（单 worker 退路）"},
    {"ver": "v0.6",  "suite": "test_v06_actionlog.py",              "n": "9",   "scope": "动作日志全链路入账"},
    {"ver": "v0.7",  "suite": "test_v07_redline.py",                "n": "40",  "scope": "三道红线门禁（窗口/键盘/能力令牌）"},
    {"ver": "v0.7.1", "suite": "test_v071_security.py",             "n": "37",  "scope": "生产输入源过滤 / 全局急停 / 单实例"},
    {"ver": "v0.7.2", "suite": "test_v072_extreme.py",              "n": "40",  "scope": "动作硬超时 / Fail-Safe / 长跑资源"},
    {"ver": "v0.7.2", "suite": "test_breaker_r3.py",                "n": "16",  "scope": "动作频率熔断（AI 死循环防护）"},
    {"ver": "v0.12", "suite": "test_v12_gui_rag.py",                "n": "44",  "scope": "GUI RAG 选号 + Ghost Guard 动态高危词"},
    {"ver": "v0.14", "suite": "test_v14_dpi.py",                    "n": "20",  "scope": "DPI 感知 / 多显示器 0px 误差"},
    {"ver": "v0.14", "suite": "test_v14_stress.py",                 "n": "9",   "scope": "长跑资源（审计截图 mtime 修剪）"},
    {"ver": "v0.15", "suite": "test_v15_system1.py",                "n": "47",  "scope": "System1 反射脑本地弹窗消解"},
    {"ver": "v0.15", "suite": "test_v15_skills.py",                 "n": "28",  "scope": "行为克隆技能库（录制/标注/回放门禁）"},
    {"ver": "v0.15", "suite": "test_v15_platforms.py",              "n": "21",  "scope": "平台抽象契约（Windows 真身 + 骨架）"},
    {"ver": "v0.15", "suite": "封板 smoke",                          "n": "14",  "scope": "封板回归冒烟"},
    {"ver": "v0.16", "suite": "test_v16_industrial_draw.py",        "n": "65",  "scope": "工业级绘图（多段抬笔/原语/画纸检测）"},
    {"ver": "v0.17", "suite": "test_v17_concurrent_virtual.py",     "n": "42",  "scope": "并发调度 + 虚拟输入通道（矩阵 442/442）"},
    {"ver": "v0.18", "suite": "test_v18_chapter_export.py",         "n": "42",  "scope": "网课采集 / GhostTutor 契约落盘反读"},
    {"ver": "v0.19", "suite": "test_v19_subtitle_chain.py",         "n": "34",  "scope": "隐私红线 + 状态等待 + 字幕全链路 OCR"},
    {"ver": "v0.19", "suite": "test_v19_security_layers.py",        "n": "55",  "scope": "安全三层防护（物理黑名单/只读模式/审计）"},
    {"ver": "v0.19", "suite": "test_v19_concurrent_scan.py",        "n": "16",  "scope": "三开并发扫描极限（OCR+投递互不覆盖）"},
]

# 【登记】并发扫描实测（ef219d6，2026-11-22；audit 推算为辅证）
CONC_REGISTRY = {
    "tasks": 3, "clicks_each": 3,
    "wall_s": 5.58, "sum_s": 15.95, "ratio": 0.35,
    "ocr_keywords": ("信息化装备", "零信任", "大模型智能体"),
}

# 【登记】安全语义错误码表（controller / browser_driver 实装）
ERROR_CODES = [
    ("403", "PROTECTED_WINDOW", "标题命中 GHOST_PROTECTED_TITLES（微信/支付宝/银行/密码…），零输入拒绝"),
    ("403", "PRIVATE_WINDOW_FORBIDDEN", "真实账号窗口（莫光良/肖悦），零输入 + 绝不前台激活"),
    ("403", "READ_ONLY_MODE", "只读模式开启时一切输入动作拦截，screenshot/analyze 照常"),
    ("403", "HIGH_RISK_WINDOW", "cmd/PowerShell/UAC 宿主等高危窗口黑名单"),
    ("403", "HIGH_RISK_INPUT", "系统级热键（win 系/ctrl+alt+del）与破坏性文本"),
    ("403", "CAPABILITY_DENIED", "未携带能力令牌或进程不在 allowed_windows"),
    ("403", "SOURCE_DENIED", "生产环境：动作不在带 Token 的合法调用链上"),
    ("403", "FATAL_UAC_ELEVATION", "UAC 提权弹窗：物理释放输入 + 审计 + 拒绝"),
    ("409", "PENDING_APPROVAL", "Ghost Guard OCR 命中高危词，等待人工审批令牌"),
    ("409", "FAIL_SAFE_TRIGGERED", "鼠标落入 Fail-Safe 角落，动作级中止"),
    ("429", "RATE_CIRCUIT_BREAK", "动作频率熔断，服务强制冻结"),
    ("408", "ACTION_TIMEOUT / WAIT_TIMEOUT", "硬超时 / wait_before 未就绪（零输入拒绝）"),
]


# ---------------------------------------------------------------------------
# 【实测】现场采集
# ---------------------------------------------------------------------------

def collect_loc() -> Dict[str, Any]:
    """代码规模：.py 文件数 / 行数，按目录分组 + Top 模块。"""
    groups: Dict[str, List[Path]] = {}
    for base, label in (
            (ROOT / "app", "app/"), (ROOT / "scripts", "scripts/"),
            (ROOT / "tests", "tests/")):
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            groups.setdefault(label, []).append(p)
    root_files = [p for p in ROOT.glob("*.py") if p.is_file()]
    if root_files:
        groups["根目录"] = root_files

    per_group: Dict[str, Tuple[int, int]] = {}
    top_modules: List[Tuple[int, str]] = []
    total_files = total_lines = 0
    for label, files in sorted(groups.items()):
        f_cnt = l_cnt = 0
        for p in files:
            try:
                n = len(p.read_text(encoding="utf-8", errors="replace")
                        .splitlines())
            except OSError:
                n = 0
            f_cnt += 1
            l_cnt += n
            top_modules.append((n, p.relative_to(ROOT).as_posix()))
        per_group[label] = (f_cnt, l_cnt)
        total_files += f_cnt
        total_lines += l_cnt
    top_modules.sort(reverse=True)
    return {"total_files": total_files, "total_lines": total_lines,
            "per_group": per_group, "top": top_modules[:10]}


def collect_test_scripts() -> int:
    return len(list((ROOT / "scripts").glob("test_*.py")))


def collect_audit() -> Optional[Dict[str, Any]]:
    """审计账本解析：事件直方图 / 拦截统计 / trace 链 / 时间跨度。"""
    if not AUDIT_PATH.is_file():
        return None
    events: Counter = Counter()
    statuses: Counter = Counter()
    blocks: Counter = Counter()
    traces: set = set()
    first_ts = last_ts = ""
    total = 0
    try:
        with open(AUDIT_PATH, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                total += 1
                ev = str(row.get("event") or "?")
                events[ev] += 1
                ts = str(row.get("ts") or "")
                if ts:
                    if not first_ts:
                        first_ts = ts
                    last_ts = ts
                tid = row.get("trace_id")
                if tid:
                    traces.add(str(tid))
                if ev in ("protected_window_block", "private_window_block",
                          "read_only_block", "uac_fatal", "guard_pending",
                          "guard_unavailable", "system1_refused"):
                    blocks[ev] += 1
                st = row.get("status")
                if isinstance(st, int) and st >= 400:
                    statuses[st] += 1
    except OSError:
        return None
    return {"total": total, "events": events, "blocks": blocks,
            "statuses": statuses, "traces": len(traces),
            "first_ts": first_ts, "last_ts": last_ts}


def collect_concurrency(audit: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """并发扫描数据：审计 trace 行距推算（辅证）+ 登记值。"""
    out: Dict[str, Any] = dict(CONC_REGISTRY)
    out["source"] = "登记值（commit ef219d6 实测）"
    out["audit_ratio"] = None
    if audit:
        spans: Dict[str, Dict[str, List[float]]] = {}
        # 按行解析（再来一遍但只取 tr-conc 的 action 行；文件不大，可接受）
        try:
            with open(AUDIT_PATH, "r", encoding="utf-8",
                      errors="replace") as fh:
                for line in fh:
                    if "tr-conc-" not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("event") != "action" or row.get("status") != 200:
                        continue
                    tid = str(row.get("trace_id") or "")
                    parts = tid.split("-")
                    if len(parts) < 4:
                        continue
                    token = parts[3]
                    ts = datetime.fromisoformat(str(row.get("ts")))
                    g = spans.setdefault(token, {})
                    g.setdefault(parts[2], []).append(ts.timestamp())
        except (OSError, ValueError):
            spans = {}
        if spans:
            # 取最近一次运行（ts 最大者）
            token = max(spans, key=lambda t: max(
                max(v) for v in spans[t].values()))
            g = spans[token]
            if len(g) >= 2:
                starts = [min(v) for v in g.values()]
                ends = [max(v) for v in g.values()]
                wall = max(ends) - min(starts)
                total = sum(max(v) - min(v) for v in g.values())
                if total > 0:
                    out["audit_ratio"] = round(wall / total, 2)
                    out["audit_tasks"] = len(g)
                    out["source"] = ("登记值（ef219d6）+ 审计账本行距推算"
                                     " ratio={:.2f}".format(out["audit_ratio"]))
    return out


# ---------------------------------------------------------------------------
# 白皮书拼装
# ---------------------------------------------------------------------------

def build_report(loc: Dict[str, Any], audit: Optional[Dict[str, Any]],
                 conc: Dict[str, Any], n_test_scripts: int,
                 generated_at: str) -> str:
    total_cases = sum(int(r["n"]) for r in TEST_REGISTRY)
    reg_lines = "\n".join(
        "| {} | `{}` | **{}/{}** | {} |".format(
            r["ver"], r["suite"], r["n"], r["n"], r["scope"])
        for r in TEST_REGISTRY)

    loc_group_lines = "\n".join(
        "| `{}` | {} | {} |".format(g, f, l)
        for g, (f, l) in loc["per_group"].items())
    top_lines = "\n".join(
        "| {}. `{}` | {} 行 |".format(i + 1, name, n)
        for i, (n, name) in enumerate(loc["top"]))

    if audit:
        span = "{} ~ {}".format(audit["first_ts"][:19],
                                audit["last_ts"][:19])
        ev_lines = "\n".join(
            "| `{}` | {} |".format(ev, n)
            for ev, n in audit["events"].most_common(12))
        block_total = sum(audit["blocks"].values())
        block_lines = "\n".join(
            "| `{}` | {} |".format(ev, n)
            for ev, n in audit["blocks"].most_common())
        st_lines = "、".join("{}×{}".format(k, v)
                             for k, v in sorted(audit["statuses"].items()))
        audit_section = f"""> **账本规模【实测】**：{audit["total"]} 行审计事件、
> {audit["traces"]} 条 trace 链，时间跨度 {span}。
> 本仓账本中的全部拦截均来自**自测/演示实弹（零物理输入）**——
> 真实账号窗口从未被触碰，这正是防线存在的意义。

**拦截事件明细【实测】**（合计 {block_total} 次，全部零输入拒绝）：

| 审计事件 | 次数 |
| :--- | ---: |
{block_lines}

**4xx/5xx 拒绝分布【实测】**：{st_lines or "（无）"}

**事件直方图 Top12【实测】**：

| 事件 | 次数 |
| :--- | ---: |
{ev_lines}"""
    else:
        audit_section = "> 审计账本不存在（服务从未在本机运行）——跳过实测拦截统计。"

    ar = conc["audit_ratio"]
    audit_conc_note = ("审计账本行距推算并行比 **{:.2f}**（{} 任务）"
                       .format(ar, conc.get("audit_tasks", "?"))
                       if ar is not None else "审计账本无 tr-conc 行（未在本机跑过并发测试）")

    return f"""# MoRay-Tutor 架构与性能白皮书

> **双端项目**：GhostTutor（教学端） × moray-ghost（桌面 Agent 引擎，本文主体）
> 生成时间：{generated_at} · 版本 v0.19.0 · 引擎定位：本地 VLM、全审计、物理级安全护城河
>
> 数据来源标注纪律：【登记】= 历史实测战报（与 README 战报区同源，出处为各版本
> git 提交）；【实测】= 本脚本现场采集（代码统计 / 审计账本解析）。两类数据绝不混淆。

---

## 1. 总览【实测 + 登记】

| 指标 | 数值 | 来源 |
| :--- | ---: | :--- |
| Python 源文件 | **{loc["total_files"]}** 个 | 实测 |
| Python 代码行 | **{loc["total_lines"]:,}** 行 | 实测 |
| 测试套件 | **{len(TEST_REGISTRY)}** 套（`scripts/test_*.py` 共 {n_test_scripts} 个） | 登记 + 实测 |
| 测试用例（登记战报合计） | **{total_cases}+** | 登记 |
| 安全拦截事件（审计账本） | {sum(audit["blocks"].values()) if audit else 0} 次，全部零输入 | 实测 |
| 并行比（三窗并发扫描） | **{conc["ratio"]}**（wall {conc["wall_s"]}s vs 串行 {conc["sum_s"]}s） | 登记 |

## 2. 版本演进时间线【登记】

| 版本 | 主题 | 战报 |
| :--- | :--- | :--- |
| v0.5 | 平台抽象 / 任务队列 / MCP 基座 | 33/33 |
| v0.6 | 动作日志 / CDP 浏览器通道 | 9/9 |
| v0.7 | 三道红线门禁（窗口/键盘/能力令牌） | 40/40 |
| v0.7.1 | 生产输入源过滤 / 全局急停 / 单实例 | 37/37 |
| v0.7.2 | 动作硬超时 / 频率熔断 / 独立看门狗 | 40/40 + 16/16 |
| v0.12 | GUI RAG 选号 + Ghost Guard 动态高危词 | 44/44 |
| v0.14 | DPI 感知 / 多显示器 / 长跑资源 | 20/20 + 9/9 |
| v0.15 | System1 反射脑 / 技能库 / 平台契约 | 47+28+21+14 |
| v0.16 | 工业级绘图引擎 | 65/65 |
| v0.17 | 并发调度 + 虚拟输入通道（回归矩阵） | 42/42 → **442/442** |
| v0.18 | 网课采集 / GhostTutor 契约（capture_hash） | 42/42 |
| v0.19 | **安全三层防护** / 状态等待 / 节流 / 追踪 / 并发极限 | 34+55+16 |

## 3. 测试战报总表【登记】

| 版本 | 套件 | 战报 | 覆盖面 |
| :--- | :--- | :--- | :--- |
{reg_lines}

**合计：{total_cases} 用例 / {len(TEST_REGISTRY)} 套件，全部 PASS。**

## 4. 安全护城河（比赛最大亮点）

### 4.1 三层防线（v0.19）

1. **物理级黑名单**（`window_locator.GHOST_PROTECTED_TITLES`，硬编码无开关）：
   莫光良 / 肖悦 / 微信 / 支付宝 / 银行 / 密码——无论 API 传什么 hwnd，
   物理/虚拟/CDP 三通道锁前+锁内双复核真实标题，命中即拒绝，零输入；
2. **只读模式**（`GHOST_READ_ONLY_MODE`）：一切输入动作 `403 READ_ONLY_MODE`
   一刀拦截，screenshot / analyze / OCR 照常——演示「看屏幕」环节的绝对保险；
3. **可视化审计**（`audit_viewer.py` + 全屏 ACCESS DENIED 警报）：红=拦截 /
   绿=成功 / 黄=告警 + 实时记分牌；拦截发生时全屏「⚠ ACCESS DENIED ⚠」
   （点击穿透、绝不抢焦点、~2s 淡出）——评委肉眼可见防御发生了。

### 4.2 语义化错误码表【登记】

| 状态码 | 错误 | 语义 |
| :--- | :--- | :--- |
{chr(10).join("| {} | `{}` | {} |".format(c, e, d) for c, e, d in ERROR_CODES)}

### 4.3 审计账本【实测】

{audit_section}

## 5. 并发性能（细粒度窗口锁 + 虚拟通道）

- **架构**：默认 4 worker 任务池；锁粒度 = root hwnd（不同窗口真并行、
  同窗口严格串行）；虚拟通道 PostMessage 投递不移动物理鼠标、不抢前台；
- **三开并发扫描极限**【登记，ef219d6】：3 个「网课页」同时启动 →
  并行 OCR 提取（三窗文本互不覆盖）+ 并行 virtual 投递 3×3（各窗恰好
  收到自己的 3 次、跨窗串扰 0）→ **并行比 {conc["ratio"]}**
  （wall {conc["wall_s"]}s vs 串行和 {conc["sum_s"]}s）；
  {audit_conc_note}；
- **v0.17 基线**【登记】：4 路虚拟打字 + 4 路虚拟绘图并发 **4.33s**；
  141/141 物理鼠标采样零扰动；任务池 4 running + 1 queued → 9.0s 全 done。

## 6. 代码规模【实测】

| 目录 | 文件 | 行数 |
| :--- | ---: | ---: |
{loc_group_lines}
| **合计** | **{loc["total_files"]}** | **{loc["total_lines"]:,}** |

**Top10 模块**：

| 模块 | 行数 |
| :--- | ---: |
{top_lines}

## 7. 工程纪律（红线即代码）

- **测试零物理输入**：所有交互测试只用 Popen 自建靶窗（Win32/Tk），virtual
  通道或零输入拒绝，物理鼠标从不为测试而动；
- **审计无盲点**：唯一动桌面咽喉 `controller.run_action`，每次动作前后全分辨率
  截图 + JSONL 账本（token 指纹不落原文），HTTP 层 access.log 互相印证；
- **Fail-Safe 常开**：四角保护 + 硬超时强制释放 + 频率熔断冻结，全部无开关硬编码；
- **诚实降级**：无可观测变化绝不谎报成功（409 VIRTUAL_INPUT_UNVERIFIED），
  非幂等步骤永不自动重试；
- **拒绝行为伪装**：随机延迟/轨迹抖动/打错字等风控规避类需求一律不实现——
  护城河是可观测、可审计、可恢复，不是"像人"。

---

*本白皮书由 `scripts/gen_architecture_report.py` 自动生成；再生成命令：
`.venv\\Scripts\\python.exe scripts\\gen_architecture_report.py`。*
"""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="MoRay-Tutor 架构与性能白皮书生成器")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    loc = collect_loc()
    audit = collect_audit()
    conc = collect_concurrency(audit)
    n_test_scripts = collect_test_scripts()
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    report = build_report(loc, audit, conc, n_test_scripts, generated_at)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report, encoding="utf-8")
    total_cases = sum(int(r["n"]) for r in TEST_REGISTRY)
    print("== 白皮书已生成 -> {}（{} 字符）".format(out_path, len(report)))
    print("   代码：{} 文件 / {:,} 行 | 登记用例：{}+ / {} 套件 | "
          "审计事件：{} | 拦截：{}".format(
              loc["total_files"], loc["total_lines"], total_cases,
              len(TEST_REGISTRY),
              audit["total"] if audit else 0,
              sum(audit["blocks"].values()) if audit else 0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
