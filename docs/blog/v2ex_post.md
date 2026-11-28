# V2EX 发帖文案（分享创造节点 → /go/programmer 或 /go/python）

> 标题（选一）：
> 1. 【分享】我做了一个本地优先的 GUI Agent 引擎：AI 能画 CAD、转 Blender 视角，但物理上碰不了你的支付宝窗口
> 2. 开源了一年才明白：Computer-Use Agent 的竞争力不是"能做什么"，而是"绝不碰什么"
> 3. Moray-Ghost v1.0.0：本地 VLM + 安全护城河的 Windows GUI Agent，MIT 开源

---

## 正文

分享一个我做了一年的开源项目：**Moray-Ghost** —— 一个本地优先的 Windows GUI Agent 引擎，刚刚发了 v1.0.0（MIT）。

GitHub：https://github.com/aliangmo2026/moray-ghost

**先说三个多数 agent 没解决的问题：**

1. **抢鼠标**。主流桌面 agent 一跑起来，你的鼠标就是它的了。Ghost 的 `channel=virtual` 用 PostMessage 直投目标窗口：物理鼠标零位移、不抢前台，你可以在它干活的同时继续干你的活。
2. **误触支付/银行窗口**。Agent 的视觉模型不知道哪个窗口不能碰。Ghost 把"微信/支付宝/银行/密码 + 用户真名"做成**硬编码物理黑名单**：无论 API 传什么 hwnd、走物理还是虚拟通道，锁前锁内各复核一次真实窗口标题，命中即 `403 PROTECTED_WINDOW`——零点击、零输入、零前台激活，且没有环境变量可以关掉。坐标在锁内还会再核一次（防 Alt-Tab 竞态把点击送进别的应用）。
3. **没有审计**。Ghost 的每次输入（成功/拒绝/降级/节流）都落 JSONL 审计账（token 指纹，不落原文），有实时可视化审计台。

**能力面**（全部真机验证过）：

- 本地 VLM（Qwen2-VL 2B/7B GGUF）+ GUI RAG：OCR+CV+win32 元素表 → VLM 只回 `target_id`，0 坐标幻觉；歧义直接 409 拒绝
- 3D 视口操控：GPU 感知截图（WGC→DXGI→GDI 三级后端）、中键 orbit、像素差断言——用 LibreOffice 画了工业法兰盘、用 Blender 4.5 键入了完整阵列工作流（README 有 GIF）
- IME 免疫的虚拟键盘（绕过 `VK_PROCESSKEY 229`，实测矩阵 3/13 只有这条路通）
- 官方 MCP Server：Cursor / Claude Desktop 即插即用
- 并发：4 worker 任务池 + 按 hwnd 窗口锁，不同窗口真并行

**60 秒体验**（无 API key、无云端、无模型下载）：

```
pip install moray-ghost
ghost demo
```

`ghost demo` 会在你屏幕上：① 自建一个"支付窗口"靶窗然后现场把对它的点击拦成 403（拦截图直接印在窗口上）；② 拉起画图让鼠标自己画六边形；③ 装了 Blender 就顺带转一圈 3D 视口。全程审计落盘，`ghost doctor` 体检环境。

**技术边界（诚实）**：Windows-only（macOS/Linux 是诚实占位）；本地 VLM 需要 4GB+ 显存跑 2B 档（7B 需要 8G+）；不含浏览器外的云端模型编排。

求 star、求 issue、求骂。安全设计文档在 [CHANGELOG 同级的博客文章](https://github.com/aliangmo2026/moray-ghost/blob/master/docs/blog/2026-11-28-safety-moat.md)（英文版，可直接转 Medium/Dev.to）。

---

**发帖注意事项（主仓参考，不进正文）**：
- 节点建议：`/go/programmer`（主）、`/go/python`、`/go/ai`、`/go/opensource` 二选一分开发
- 帖内嵌 `docs/assets/blender_auto_orbit.gif`（Markdown 直接 `![](https://raw.githubusercontent.com/aliangmo2026/moray-ghost/master/docs/assets/blender_auto_orbit.gif)`）
- V2EX 对"求 star"字样反感——正文里改成"觉得有意思的话点个 star 就是最大鼓励"更稳
- 回复区提前准备两条 FAQ：① 为什么 Windows-only（答：macOS 的辅助功能 API 是另一套工程，骨架已留）；② 和 Open Interpreter 的区别（答：OI 是终端代码执行，Ghost 是窗口级物理输入 + 安全审计）
