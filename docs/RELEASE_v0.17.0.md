# moray-ghost v0.17.0 Release Notes

**发布日期**：2026-11-06
**主题**：并发调度与虚拟输入通道——从「全局串行单任务」到「多窗口集群 Agent 底座」

---

## 1. 一句话总结

v0.17 把桌面动作的全局串行锁拆成**按 hwnd 的细粒度窗口锁**，任务队列升级为
**默认 4 工作线程的并发池**，并新增 `channel="virtual"` 的 **PostMessage 后台输入**
（不移动物理鼠标、不抢前台），投递后用 **128px 像素/WM_GETTEXT 可观测性校验**，
无效果时**自动降级 physical 并落审计**；physical 默认路径零改动。

---

## 2. 四项交付

### 2.1 细粒度窗口锁（`app/core/action_locks.py`）

- key = `("hwnd", <root hwnd>)`，同一窗口的动作严格串行，不同窗口的动作真正并行；
  子控件 hwnd 统一归一到 `GA_ROOT`，避免「子窗/顶层各拿一把锁」。
- 引用计数注册表：无持有者/等待者立即回收，长时挂机不累积。
- `controller.ACTION_LOCK` 保留为**物理输入锁**：physical/CDP 仍持它（全系统
  只有一套鼠标键盘）；virtual 通道完全不碰。
- `/health` 新增 `action_locks`：`active_now` / `max_concurrent` / `timeouts_total`
  / `held_by_hwnd` / `held_global`。

### 2.2 任务工作池（`app/core/task_queue.py`）

- `GHOST_MAX_CONCURRENT_TASKS`（默认 **4**）个工作线程；队列仍 FIFO 取任务。
- `freeze()` 取消**所有**运行中任务（不再只有一个 `_running_task`）；
  `_take_next` 与 freeze 在同一把 `_qlock` 内完成 queued→running→登记，
  不可能漏掉「已出队未登记」的窗口期。
- `running_view()` 向后兼容（取第一个），新增 `running_views()` / `running_count()`。
- **兼容开关**：`GHOST_MAX_CONCURRENT_TASKS=1` 完全恢复 v0.16 的严格 FIFO 串行；
  v0.5 平台套件在该模式下 33/33。

### 2.3 virtual 虚拟输入通道（`app/core/virtual_input.py`）

`POST /api/ghost/execute_action` 新增：

```json
{"action":"type","text":"后台打字","hwnd":123456,"channel":"virtual",
 "capabilities":{"allowed_windows":["notepad.exe"]}}
```

- `channel`：`physical`（默认）| `virtual`。
- `virtual` 支持：click / double_click / right_click / type / drag / scroll。
  - click 系：`WM_MOUSEMOVE → WM_LBUTTONDOWN → WM_LBUTTONUP`
    （双击加 `WM_LBUTTONDBLCLK`；右键 `WM_RBUTTON*`）。
  - type：`WM_CHAR`（中文/emoji 按 UTF-16 代理对逐单元投递），目标取线程焦点
    文本控件 > 面积最大的 RichEdit/Edit/TextBox > 根窗口。
  - drag：`WM_LBUTTONDOWN → WM_MOUSEMOVE(MK_LBUTTON) → WM_LBUTTONUP`，
    全程投给同一个最深层子控件（画布语义）。
  - scroll：`WM_MOUSEWHEEL`（lParam 为屏幕坐标）。
- **不移动物理鼠标、不抢前台、不碰剪贴板**；`type` 不再要求 x/y，也不再要求
  目标在前台（消息直接投给 hwnd）。
- virtual 必须有 `hwnd`；不支持 `move` / `hotkey` → 400 `VIRTUAL_UNSUPPORTED`。
- 安全门禁一视同仁：UAC FATAL / 窗口黑名单 / 能力令牌 / Ghost Guard /
  Fail-Safe 角 / 硬超时 / 频率熔断 / 审计截图。

### 2.4 可观测性校验 + 自动降级

- 投递后默认校验（`verify=true`）：
  - type 优先 `WM_GETTEXT` 文本比对；
  - 其他动作抓 128px 客户区（`PrintWindow(PW_RENDERFULLCONTENT)`，失败退
    窗口 DC BitBlt）做灰度像素比对；
  - 基线先等画面稳定（`stable_signature`），避免上一笔延迟渲染被误判成本次成功。
- 无可观测变化：
  - `virtual_fallback=true`（默认）→ 自动走 physical；响应
    `channel:"physical"`、`fallback_from_virtual:true`、
    `physical_pointer_used:true`，写 `virtual_fallback` 审计事件；
  - `virtual_fallback=false` → **409 `VIRTUAL_INPUT_UNVERIFIED`**，零物理输入，
    绝不假装成功。
- 响应 `virtual` 字段：`mode`（`postmessage` / `synthetic_pointer`）、
  `messages_posted`、`verify`（`verified`/`method`/`changed_pixels`/`attempts`）。

---

## 3. 本机实弹结论（诚实边界）

| 目标 | virtual 结果 | 说明 |
|---|---|---|
| Win11 记事本（RichEditD2DPT） | ✅ 成功 | WM_CHAR 直达；WM_GETTEXT 回读验证；物理鼠标零位移 |
| 经典 Win32 画布（WM_* 窗口过程） | ✅ 成功 | PostMessage 拖拽真实落墨；128px 像素校验通过 |
| Win11 新版画图（WinUI 内容岛） | ⚠️ 降级 | 忽略 PostMessage/SendMessage/WM_POINTER；409 或 physical 降级（审计可见） |
| 合成笔 `InjectSyntheticPointerInput` | 🧪 实验 | 本机 4 笔仅 1 笔落墨；`GHOST_VIRTUAL_POINTER=false` 默认关闭 |

结论：**「绝不抢占物理鼠标」在传统 Win32 文本/画布上已可用；WinUI 目标必须
走审计降级**。合成笔不拿偶尔成功冒充 100%，默认关闭。

---

## 4. 验收账本

| 套件 | 结果 |
|---|---|
| `scripts/test_v17_concurrent_virtual.py` | **42/42** |
| `scripts/test_v16_industrial_draw.py` | **65/65** |
| `scripts/test_v15_platforms.py` | **21/21** |
| `scripts/test_v15_system1.py` | **47/47** |
| `scripts/test_v15_skills.py` | **28/28** |
| `scripts/test_v14_dpi.py` | **20/20** |
| `scripts/test_v12_gui_rag.py` | **44/44** |
| `scripts/test_v072_extreme.py` | **40/40** |
| `scripts/test_v071_security.py` | **37/37** |
| `scripts/test_v07_redline.py` | **40/40** |
| `scripts/test_v06_actionlog.py` | **9/9** |
| `scripts/test_v050_platform.py`（`GHOST_MAX_CONCURRENT_TASKS=1`） | **33/33** |
| `scripts/test_breaker_r3.py`（默认 4 workers，5 任务并发） | **16/16** |

v0.17 套件 D 段：线程 A 记事本 virtual 打字 ×4 + 线程 B 经典画布 virtual 落墨 ×4，
同时物理鼠标沿屏幕底部移动 **141 次采样，0 次偏离（≤4px）**；服务端
`action_locks.max_concurrent=2`，结束后 `held_by_hwnd={}` 无泄漏。

### 4.1 虚拟通道与并发实测明细（2026-11-06，Windows 11 26200 / 2560×1600）

| 场景 | 实测数据 |
|---|---|
| 记事本 virtual type | 20 字符 → **20 条 WM_CHAR**；WM_GETTEXT **第 1 次轮询命中**（`attempts=1`, `text_before_len=0`, `text_after_len=20`）；物理光标 0 位移 |
| 经典 Win32 画布 virtual drag | 30 点 → **29 段笔迹 + down/up 2 次**；128px 像素校验通过；物理光标 0 位移 |
| Win11 画图 virtual drag（`fallback=false`） | **409 `VIRTUAL_INPUT_UNVERIFIED`**；`changed_pixels=0`；物理光标 0 位移 |
| Win11 画图 virtual drag（默认 fallback） | `channel=physical`、`fallback_from_virtual=true`、`physical_pointer_used=true`；真实落墨；`virtual_fallback` 审计事件落盘 |
| 并发 4 打字 + 4 落墨 | **4.33s** 完成；画布新增 **116 段**；物理鼠标 **141 采样 0 偏离（≤4px）**；`max_concurrent=2`；结束后 `held_by_hwnd={}` |
| 5 任务并发（breaker r3，默认 4 workers） | **4 个同时 running，第 5 个 queued**；**9.0s 全部 done**；状态机无非法组合、无 `INTERNAL_ERROR` |
| v0.16 FIFO 兼容 | `GHOST_MAX_CONCURRENT_TASKS=1` → **v0.5 平台套件 33/33** |
| 合成笔实验通道 | Win11 画图 4 笔仅 1 笔落墨 → `GHOST_VIRTUAL_POINTER=false` 默认关闭 |


---

## 5. 兼容与迁移

- **physical 默认零变化**：不传 `channel` 的旧脚本/宏/任务/SDK 调用行为与
  v0.16 完全一致。
- **任务 FIFO 语义变化**：默认 4 workers 后，不同任务可并发；同一窗口的动作
  仍由窗口锁串行。需要 v0.16 严格串行的部署设
  `GHOST_MAX_CONCURRENT_TASKS=1`。
- **virtual 最小权限**：仍需 `capabilities.allowed_windows` 且必须给 `hwnd`；
  `type` 可省略 x/y。
- **SDK**：`client.action.click(..., channel="virtual", hwnd=...)` /
  `client.action.type(text, hwnd=..., channel="virtual")` 通过 `**kw` 直接可用。
- **实验开关**：`GHOST_VIRTUAL_POINTER=true` 才启用合成笔层；默认关闭。

---

## 6. 已知限制

- Win11 新版画图/部分 Electron/WinUI 控件不接收合成鼠标消息——这是应用层
  事实，不是锁或通道缺陷；用 fallback 或换经典 Win32 目标。
- `PrintWindow` 对挂死窗口没有超时；极端情况下校验可能拖到动作硬超时，
  由现有 408 + 冻结兜底。可对这类目标传 `verify=false`。
- physical 降级会移动真实鼠标并可能把目标带到前台（审计事件
  `virtual_fallback` 明确记录），这是「保证成功」的代价。
- 合成笔层会短暂激活目标窗口；默认关闭，不纳入 SLA。
- **宏录制/重放仍固定 physical**：录制步骤不写 `channel`，宏重放走原有的
  前台门禁与物理输入；`channel="virtual"` 目前适用于直接
  `/execute_action` 和任务里的 `kind="action"` 步骤（任务 payload 原样透传）。
  需要虚拟宏回放时应在主仓侧用任务 action 步骤编排。

---

## 7. 文件清单

新增：
- `app/core/action_locks.py`
- `app/core/virtual_input.py`
- `scripts/test_v17_concurrent_virtual.py`
- `scripts/test_showcase_fat_fish.py`
- `scripts/test_showcase_fat_fish_color.py`
- `docs/assets/fat_fish_drawing.gif`（线稿版）
- `docs/assets/fat_fish_drawing_color.gif`（彩色版）
- `docs/assets/fat_fish_final.png`（彩色最终帧）
- `docs/assets/fat_fish_final_line.png`（线稿最终帧）
- `docs/RELEASE_v0.17.0.md`
- `docs/GITHUB_RELEASE_v0.17.0.md`（可直接粘贴到 GitHub Release 的文案）

修改：
- `app/core/controller.py`（channel 路由 / 窗口锁 / virtual 执行 / 降级审计）
- `app/core/task_queue.py`（工作池 + 多运行任务冻结）
- `app/core/config.py`（v0.17 开关 + VERSION 0.17.0）
- `app/api/routes.py`（ExecuteRequest channel/virtual_fallback/verify + health 观测）
- `app/api/draw_routes.py`（sketch line_epsilon_scale 展示级细节参数）
- `app/core/sketch.py`（line_subpaths eps_scale，默认 0.006 零回归）
- `app/api/dashboard_routes.py`（running_tasks / running_count）
- `app/core/backend.py`（virtual_input 再导出）
- `app/core/icon_grid.py`（去掉盘符绝对路径，E-1 开源标准）
- `sdk/__init__.py`（__version__ 0.17.0）
- `README.md`（v0.17 changelog / API / health 示例）
- `scripts/test_v16_industrial_draw.py` / `scripts/test_v12_gui_rag.py` /
  `scripts/test_v071_security.py`（回归夹具与过期断言修正）

---

## 8. README 首图：Ghost 画彩色 DeepSeek 鲸鱼娘

开源首图来自真实的物理鼠标绘制，不是渲染合成：

- 输入：`data/fat_fish.png` → 裁左侧 1/3 正面视图、去背景细小噪点、保边去纹理
  → `data/fat_fish_face.png`（448×632）。
- 执行：`scripts/test_showcase_fat_fish_color.py` 自建 mspaint（PID/hwnd 差集 +
  TOPMOST/前台防遮挡），先跑 `sketch_from_image` 线稿（120 笔 / 1659 点），
  再按 K-Means 分区做分层填充。
- 分区与配色：画布线稿闭合区 → 连通域 + 距离变换取内部点 → 反投影回原图，
  K-Means（k=10）主导色映射到 Paint 20 色调色板：浅蓝 `#99D9EA`、中蓝
  `#7092BE`、深蓝 `#3F48CC`、奶油肤色 `#EFE4B0`、亮蓝 `#00A2E8`、淡紫
  `#C8BFE7`；白色褶边/围裙保留画布白。
- 安全填充：油漆桶逐区点击；每次填充后局部截图校验 —— 漏色（区外变化
  >5%）、覆盖不足（<50%）、颜色不对 → **Ctrl+Z 自动撤销**（失败再点工具栏
  撤销）；成功 34 区。桶填失败的 14 区在最后用画笔做 **2px 间距密集扫描线**
  填充（涂色书兜底，13 区成功；1 个 361px 小区被路由拒绝留白），随后再跑一次
  线稿压盖，保证黑色描边干净。
- 结果：画布局部录屏合成 `docs/assets/fat_fish_drawing_color.gif`
  （**400×559，73 帧 / 8.3s，2.68 MiB**，<3MB，加速播放）；最终帧
  `docs/assets/fat_fish_final.png`（604×844）；纯线稿版保留为
  `docs/assets/fat_fish_drawing.gif` / `fat_fish_final_line.png`。
- 细节参数：线稿 DP `line_epsilon_scale=0.0025`（默认 0.006，展示级更细），
  `max_strokes=120`、`max_total_points=8000`、`margin=0.05`。
- 清理：只杀本次新增 mspaint PID/子进程；恢复原光标；端口 8030 释放。

README 顶部（徽章下方）放置彩色 GIF，英文说明：

> Watch Ghost physically draw a DeepSeek Whale Girl using native mouse movements!

---

## 9. README 预告片 & GitHub Release

README 第一页已按“好莱坞预告片”结构重排（中英双语）：

1. **视觉暴击**：彩色鲸鱼娘 GIF（400×559 / 2.68 MiB）+ 一句话定位
   “Give your AI hands and eyes.”
2. **Why Moray-Ghost?**：云端延迟 / 坐标幻觉 / 高危操作 / Token 烧钱 / 单任务 /
   抢鼠标 / 单平台——七组痛点逐条对照。
3. **Key Features**：图像复刻、后台虚拟输入、本地 VLM + GUI RAG、Zero-Trust、
   MCP、工业画图、CDP、技能克隆、跨平台抽象。
4. **Demo Reel**：GUI RAG / 浏览器 Guard / CAD 命令流（缩略图链接完整 GIF）。
5. **Test Coverage**：442/442 核心矩阵 + 500+ 全套件 + 红线 100% + 并发/长跑数据；
   完整账本折叠在 `<details>`。
6. **Quick Start**：`start.ps1` 一键 / 手动 venv / SDK 示例。
7. **Architecture**：v0.17 Mermaid（4 worker 池 + per-hwnd 窗口锁 +
   virtual/physical 双通道 + 感知层 + 审计）。
8. **Deep Dive**：原有架构细节 / 安全模型 / API / 队列 / SDK / 目录 / 限制全部保留，
   用显式 HTML anchor 链接。

GitHub Release 文案已写入 `docs/GITHUB_RELEASE_v0.17.0.md`：

- 标题建议：`v0.17.0 - The Industrial GUI Agent Engine (Stable)`
- Choose a tag：`v0.17.0`
- 描述直接粘贴该文件内容（仓库 remote 为 `aliangmo2026/moray-ghost`，URL 已对齐）
- 发布前确认 `v0.17.0` tag 已推送（GitHub Desktop: Repository → Push tags，
  或 `git push origin master --tags`）
