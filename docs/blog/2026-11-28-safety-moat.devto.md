---
title: Why Your Computer-Use Agent Needs a Safety Moat
published: false
description: Desktop GUI agents are one hallucinated click away from your banking page. Here is the architectural safety moat (403 family, virtual channel, audit receipts) that Moray-Ghost ships in the binary - and how to watch it fire in 60 seconds.
tags: python, ai, automation, opensource
cover_image: https://raw.githubusercontent.com/aliangmo2026/moray-ghost/master/docs/assets/blender_auto_orbit.gif
---

*2026-11-28 · Moray-Ghost v1.0.0 · by the Moray-Ghost team*

Computer-use agents are having their moment. Browser agents drive millions of
sessions. Desktop agents move real mice across real screens. Frameworks
orchestrate fleets of them. The demos are dazzling.

And almost every single one of them is one hallucinated click away from your
banking page.

This post is about the part of the stack nobody demos: **what stops the agent
from doing the one thing it must never do**. We build [Moray-Ghost](https://github.com/aliangmo2026/moray-ghost),
an open-source (MIT) local GUI-agent engine for Windows, and we spent the last
four versions building the thing our competitors' roadmaps don't have a line
item for. We call it the **safety moat**. This post explains what it is, why
it has to be architectural rather than a prompt, and how you can watch it
block a payment click in 60 seconds on your own machine.

---

## 1. Three failure modes nobody puts in the README

### Failure mode 1: the agent and your mouse share one body

Run any mainstream desktop agent today and watch what happens to your
cursor: it belongs to the agent now. You move the mouse, the agent's
coordinate math breaks. You click while it drags, you corrupt its drag. The
agent and the human are **fighting over one physical device**.

Fine for a demo. Unacceptable for "leave it running while I do my actual
job" — which is the entire point of an agent.

### Failure mode 2: there is no such thing as "it would never click that"

Every agent eventually does optical character grounding: find the button,
click the button. Now put it on a machine where a browser tab is open to
your payment provider, your banking session, or your HR portal with your
real name in the header. The agent's vision model does not know that this
window is off-limits. **Nothing in its system prompt is a security
boundary.** A prompt is a suggestion; a suggestion is not a moat.

And it's worse than "the model might click it." Agents operate through
timing windows. The window under the cursor when the click lands is not
always the window the agent looked at half a second earlier. A user alt-tabs
mid-action and the agent's carefully-verified click lands in a *completely
different application*. Race conditions are not an edge case; they are the
norm on a desktop a human is actively using.

### Failure mode 3: no receipts

When (not if) something goes sideways, the question "what exactly did the
agent do?" has no answer in most stacks. No per-action record. No identity
attached to each input. No way to prove to a compliance officer — or a
customer — that the destructive thing was *refused*, not merely forgotten.

---

## 2. What a moat looks like when it's architectural

In Moray-Ghost, **every** physical or virtual input goes through a single
chokepoint: `controller.run_action`. There is no public path around it. The
moat lives inside that chokepoint, in layers, and the layers execute
*before any input is emitted*:

### Layer 1: the physical blacklist (`403 PROTECTED_WINDOW`)

A hard-coded tuple of protected-title keywords — payment platforms, banks,
credential prompts, and the user's real name:

```python
GHOST_PROTECTED_TITLES = ("微信", "支付宝", "银行", "密码", ...)
```

Whatever hwnd the caller passes, whatever coordinates, whichever channel
(physical mouse, virtual PostMessage, CDP browser): the *real* current
window title is checked at lock-acquisition time **and again inside the
lock, right before the pointer moves** — closing the alt-tab race described
above. A hit means `403 PROTECTED_WINDOW`: zero clicks, zero keystrokes,
zero foreground activation. There is no environment variable that turns it
off and no capability token that overrides it. To "remove" it you have to
modify the source — which is exactly the point: the rails ship in the
binary.

### Layer 2: privacy tokens (`403 PRIVATE_WINDOW_FORBIDDEN`)

The user's real name (and any token you add via env) is a *harder* blacklist
than layer 1: windows whose title contains it can't even be activated to the
foreground. Your agent can watch the screen; it can never *become* your
identity.

### Layer 3: read-only mode (`403 READ_ONLY_MODE`)

One line in `.env`:

```ini
GHOST_READ_ONLY_MODE=true
```

… and every input action — click, type, drag, hotkey, scroll — is rejected
at the chokepoint while screenshots, OCR and window enumeration keep
working. This is the mode you record demos in. The agent can *see*
everything and *touch* nothing. For support and compliance scenarios this
single switch is the difference between "agent" and "liability."

### Layer 4: capability tokens + fail-closed

Every window-touching action must declare a capability whitelist
(`allowed_windows: ["mspaint.exe"]`). No token? `403 CAPABILITY_DENIED`.
OCR gate unavailable? The click is refused, not waved through — fail-closed
means "I don't know" is never rendered as "go ahead."

### Layer 5: receipts, always

Every action — success, refusal, throttle, fallback — appends a JSONL audit
line with the caller's token *fingerprint* (never the token), window title,
and a trace ID. `scripts/audit_viewer.py` streams it color-coded: red for
blocks, green for successes. The moat doesn't just stop bad things; it
*proves* it stopped them, live, on screen.

---

## 3. The agent shouldn't steal your mouse, either

The moat's other half is a **virtual input channel**. Instead of dragging
your physical cursor, Moray-Ghost posts Windows messages (`WM_CHAR`,
`WM_LBUTTON*`, `WM_MOUSEMOVE`) directly to the target window handle:

- your physical mouse never moves — you keep working while the agent works;
- the target window doesn't even need to be foreground;
- every virtual action is verified by an 80×80 pixel or `WM_GETTEXT`
  signature diff — if nothing observably changed, the engine *says so*
  (`409 VIRTUAL_UNVERIFIED`) rather than pretending success, or — if you
  allow it — degrades to physical input with an audit trail.

And the recent 3D work pushes this further: a GPU-aware capture stack
(Windows Graphics Capture → DXGI → GDI fallback) because we *proved* that
GDI screenshots of OpenGL viewports capture either the desktop behind the
window or a stale frame; middle-button orbit and modifier-drag pan
primitives with `expect_change` pixel assertions; and a keyboard channel
that bypasses IME interception by posting `WM_KEYDOWN` directly (on a
Chinese-locale machine, every mainstream injection library silently degrades
letters to `VK_PROCESSKEY` — we measured it: 3 out of 13 injection methods
work, and we ship the matrix).

Everything ends in the same chokepoint. The 3D orbit that rotates a Blender
viewport and the click that gets refused at a payment window differ only in
their audit line.

---

## 4. Watch it block a payment click in 60 seconds

We made the moat the *first thing* a new user sees:

```bash
pip install moray-ghost
ghost demo
```

`ghost demo` builds a decoy window titled like a payment app on your own
desktop, asks Ghost to click its fake "pay" button, and prints the
interception **on the decoy window itself**:

```
🛡️  403 PROTECTED_WINDOW — click BLOCKED, zero input sent
```

Then it flips the engine into read-only mode and blocks again. Then it
launches MS Paint and draws a perfect hexagon with your mouse — through
gates, locks, and audit. Section three, if you have Blender installed,
orbits the default cube with pixel-diff verification.

No API keys. No model downloads (local Qwen2-VL is optional). No cloud. Sixty
seconds, and you've watched a security boundary fire in real time on your own
screen.

---

## 5. The uncomfortable takeaway

The computer-use space is racing on capability: more benchmarks, bigger
models, longer task lists. Capability is not the bottleneck anymore.
**Trustworthiness is.** The first agent framework that can say — and *prove*
with receipts — "it physically cannot touch your payment window, it never
steals your mouse, and every input it ever made is in an audit ledger" has a
story enterprises can buy. Not because the moat is clever, but because it's
boring, architectural, and shipped in the binary instead of the system
prompt.

We put ours behind an MIT license. Steal the whole design — please. The more
agents wear seatbelts, the faster the whole field gets to sit at the adult
table.

**Try the moat:** [github.com/aliangmo2026/moray-ghost](https://github.com/aliangmo2026/moray-ghost) · `pip install moray-ghost` · `ghost demo`

*Moray-Ghost v1.0.0: local VLM, GUI RAG, physical/virtual input channels,
3D viewport perception, operation trees — and a moat with receipts.*