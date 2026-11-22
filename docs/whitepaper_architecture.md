# MoRay-Tutor 架构与性能白皮书

> **双端项目**：GhostTutor（教学端） × moray-ghost（桌面 Agent 引擎，本文主体）
> 生成时间：2026-11-22 17:08 · 版本 v0.19.0 · 引擎定位：本地 VLM、全审计、物理级安全护城河
>
> 数据来源标注纪律：【登记】= 历史实测战报（与 README 战报区同源，出处为各版本
> git 提交）；【实测】= 本脚本现场采集（代码统计 / 审计账本解析）。两类数据绝不混淆。

---

## 1. 总览【实测 + 登记】

| 指标 | 数值 | 来源 |
| :--- | ---: | :--- |
| Python 源文件 | **170** 个 | 实测 |
| Python 代码行 | **47,769** 行 | 实测 |
| 测试套件 | **19** 套（`scripts/test_*.py` 共 43 个） | 登记 + 实测 |
| 测试用例（登记战报合计） | **612+** | 登记 |
| 安全拦截事件（审计账本） | 150 次，全部零输入 | 实测 |
| 并行比（三窗并发扫描） | **0.35**（wall 5.58s vs 串行 15.95s） | 登记 |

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
| v0.5 | `test_v050_platform.py` | **33/33** | 平台抽象 / 任务队列（单 worker 退路） |
| v0.6 | `test_v06_actionlog.py` | **9/9** | 动作日志全链路入账 |
| v0.7 | `test_v07_redline.py` | **40/40** | 三道红线门禁（窗口/键盘/能力令牌） |
| v0.7.1 | `test_v071_security.py` | **37/37** | 生产输入源过滤 / 全局急停 / 单实例 |
| v0.7.2 | `test_v072_extreme.py` | **40/40** | 动作硬超时 / Fail-Safe / 长跑资源 |
| v0.7.2 | `test_breaker_r3.py` | **16/16** | 动作频率熔断（AI 死循环防护） |
| v0.12 | `test_v12_gui_rag.py` | **44/44** | GUI RAG 选号 + Ghost Guard 动态高危词 |
| v0.14 | `test_v14_dpi.py` | **20/20** | DPI 感知 / 多显示器 0px 误差 |
| v0.14 | `test_v14_stress.py` | **9/9** | 长跑资源（审计截图 mtime 修剪） |
| v0.15 | `test_v15_system1.py` | **47/47** | System1 反射脑本地弹窗消解 |
| v0.15 | `test_v15_skills.py` | **28/28** | 行为克隆技能库（录制/标注/回放门禁） |
| v0.15 | `test_v15_platforms.py` | **21/21** | 平台抽象契约（Windows 真身 + 骨架） |
| v0.15 | `封板 smoke` | **14/14** | 封板回归冒烟 |
| v0.16 | `test_v16_industrial_draw.py` | **65/65** | 工业级绘图（多段抬笔/原语/画纸检测） |
| v0.17 | `test_v17_concurrent_virtual.py` | **42/42** | 并发调度 + 虚拟输入通道（矩阵 442/442） |
| v0.18 | `test_v18_chapter_export.py` | **42/42** | 网课采集 / GhostTutor 契约落盘反读 |
| v0.19 | `test_v19_subtitle_chain.py` | **34/34** | 隐私红线 + 状态等待 + 字幕全链路 OCR |
| v0.19 | `test_v19_security_layers.py` | **55/55** | 安全三层防护（物理黑名单/只读模式/审计） |
| v0.19 | `test_v19_concurrent_scan.py` | **16/16** | 三开并发扫描极限（OCR+投递互不覆盖） |

**合计：612 用例 / 19 套件，全部 PASS。**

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
| 403 | `PROTECTED_WINDOW` | 标题命中 GHOST_PROTECTED_TITLES（微信/支付宝/银行/密码…），零输入拒绝 |
| 403 | `PRIVATE_WINDOW_FORBIDDEN` | 真实账号窗口（莫光良/肖悦），零输入 + 绝不前台激活 |
| 403 | `READ_ONLY_MODE` | 只读模式开启时一切输入动作拦截，screenshot/analyze 照常 |
| 403 | `HIGH_RISK_WINDOW` | cmd/PowerShell/UAC 宿主等高危窗口黑名单 |
| 403 | `HIGH_RISK_INPUT` | 系统级热键（win 系/ctrl+alt+del）与破坏性文本 |
| 403 | `CAPABILITY_DENIED` | 未携带能力令牌或进程不在 allowed_windows |
| 403 | `SOURCE_DENIED` | 生产环境：动作不在带 Token 的合法调用链上 |
| 403 | `FATAL_UAC_ELEVATION` | UAC 提权弹窗：物理释放输入 + 审计 + 拒绝 |
| 409 | `PENDING_APPROVAL` | Ghost Guard OCR 命中高危词，等待人工审批令牌 |
| 409 | `FAIL_SAFE_TRIGGERED` | 鼠标落入 Fail-Safe 角落，动作级中止 |
| 429 | `RATE_CIRCUIT_BREAK` | 动作频率熔断，服务强制冻结 |
| 408 | `ACTION_TIMEOUT / WAIT_TIMEOUT` | 硬超时 / wait_before 未就绪（零输入拒绝） |

### 4.3 审计账本【实测】

> **账本规模【实测】**：9043 行审计事件、
> 24 条 trace 链，时间跨度 2026-10-26T10:55:44 ~ 2026-11-22T16:45:46。
> 本仓账本中的全部拦截均来自**自测/演示实弹（零物理输入）**——
> 真实账号窗口从未被触碰，这正是防线存在的意义。

**拦截事件明细【实测】**（合计 150 次，全部零输入拒绝）：

| 审计事件 | 次数 |
| :--- | ---: |
| `guard_pending` | 67 |
| `uac_fatal` | 40 |
| `protected_window_block` | 15 |
| `read_only_block` | 14 |
| `system1_refused` | 10 |
| `private_window_block` | 4 |

**4xx/5xx 拒绝分布【实测】**：400×146、403×262、408×34、409×84、429×21、500×55、503×94、504×2

**事件直方图 Top12【实测】**：

| 事件 | 次数 |
| :--- | ---: |
| `action` | 8098 |
| `service_start` | 284 |
| `task_end` | 136 |
| `sweep` | 91 |
| `guard_pending` | 67 |
| `emergency_release` | 55 |
| `guard_approved` | 54 |
| `uac_fatal` | 40 |
| `skill_record_start` | 32 |
| `skill_saved` | 31 |
| `estop_hotkey` | 29 |
| `rate_circuit_break` | 21 |

## 5. 并发性能（细粒度窗口锁 + 虚拟通道）

- **架构**：默认 4 worker 任务池；锁粒度 = root hwnd（不同窗口真并行、
  同窗口严格串行）；虚拟通道 PostMessage 投递不移动物理鼠标、不抢前台；
- **三开并发扫描极限**【登记，ef219d6】：3 个「网课页」同时启动 →
  并行 OCR 提取（三窗文本互不覆盖）+ 并行 virtual 投递 3×3（各窗恰好
  收到自己的 3 次、跨窗串扰 0）→ **并行比 0.35**
  （wall 5.58s vs 串行和 15.95s）；
  审计账本行距推算并行比 **0.36**（3 任务）；
- **v0.17 基线**【登记】：4 路虚拟打字 + 4 路虚拟绘图并发 **4.33s**；
  141/141 物理鼠标采样零扰动；任务池 4 running + 1 queued → 9.0s 全 done。

## 6. 代码规模【实测】

| 目录 | 文件 | 行数 |
| :--- | ---: | ---: |
| `app/` | 60 | 17256 |
| `scripts/` | 103 | 27891 |
| `根目录` | 7 | 2622 |
| **合计** | **170** | **47,769** |

**Top10 模块**：

| 模块 | 行数 |
| :--- | ---: |
| 1. `app/core/vl_driver.py` | 2539 行 |
| 2. `app/core/controller.py` | 1902 行 |
| 3. `scripts/test_v10_draw_doubao.py` | 1329 行 |
| 4. `app/core/virtual_input.py` | 1173 行 |
| 5. `scripts/test_v17_concurrent_virtual.py` | 986 行 |
| 6. `scripts/test_v12_heavy_gui.py` | 966 行 |
| 7. `scripts/test_v16_industrial_draw.py` | 905 行 |
| 8. `test_hell_dynamic_task.py` | 864 行 |
| 9. `app/api/draw_routes.py` | 815 行 |
| 10. `app/platforms/windows.py` | 805 行 |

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
`.venv\Scripts\python.exe scripts\gen_architecture_report.py`。*
