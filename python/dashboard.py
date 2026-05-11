#!/usr/bin/env python3
"""
dashboard.py
------------
Live dashboard for the Duolingo agent.

Run in a separate terminal (from repo root; use ``python3`` if ``python`` is not installed):
    python3 python/dashboard.py

Then open: http://localhost:7700 (or http://<LAN-IP>:7700 from another device on the same network).

The server binds to 0.0.0.0 by default so it listens on all interfaces. To reach it from the
internet you still need either (a) a public IP / port-forward / cloud security-group rule for
the chosen port, or (b) a tunnel (Cloudflare Quick Tunnel, ngrok, etc.) that gives you an HTTPS URL
to paste into Telegram. The dashboard has no login — anyone with the URL can read the live log.

The agent writes events to agent_live.jsonl; this server tails that file
and streams them to the browser via Server-Sent Events (SSE).
"""

import json
import os
import socket
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "7700"))

LOG_FILE = Path(__file__).parent / "agent_live.jsonl"


def _guess_lan_ip() -> str:
    """Best-effort IP to show in startup hints (not used for binding)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "?"

# ── HTML ───────────────────────────────────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Duolingo Agent Live</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{background:#0d1117;color:#e6edf3;font-family:'Courier New',monospace;font-size:13px;display:flex;flex-direction:column;height:100vh;height:100dvh;overflow:hidden;padding-left:env(safe-area-inset-left);padding-right:env(safe-area-inset-right)}

  /* ── header ── */
  #hdr{background:#161b22;border-bottom:1px solid #30363d;padding:10px 16px;padding-top:max(10px, env(safe-area-inset-top));display:flex;align-items:center;gap:12px;flex-shrink:0}
  #hdr h1{font-size:15px;font-weight:700;color:#f0f6fc;min-width:0;flex:1 1 auto}
  #step-badge{background:#21262d;color:#58a6ff;padding:3px 10px;border-radius:12px;font-size:12px;min-width:70px;text-align:center;flex-shrink:0}
  #dot{width:9px;height:9px;border-radius:50%;background:#f85149;box-shadow:0 0 6px #f85149;margin-left:auto;transition:all .3s;flex-shrink:0}
  #dot.live{background:#3fb950;box-shadow:0 0 7px #3fb950}
  #clear-btn{background:#21262d;color:#8b949e;border:1px solid #30363d;border-radius:6px;padding:3px 10px;font-size:12px;cursor:pointer;font-family:inherit;touch-action:manipulation;-webkit-tap-highlight-color:transparent}
  #clear-btn:hover{background:#30363d;color:#e6edf3}

  /* ── body: sidebar + tools + feed ── */
  #body{display:flex;flex:1;min-height:0;overflow:hidden}

  /* Collapsible wrappers: mobile = accordion; desktop = display:contents (invisible to layout) */
  details.dash-collapse{display:block;margin:0;padding:0}
  summary.dash-collapse-summary{list-style:none;cursor:pointer;user-select:none;touch-action:manipulation;-webkit-tap-highlight-color:transparent}
  summary.dash-collapse-summary::-webkit-details-marker{display:none}
  @media (min-width:769px){
    details.dash-collapse{display:contents}
    details.dash-collapse > summary.dash-collapse-summary{display:none !important}
  }

  /* ── sidebar: model reasoning ── */
  #sidebar{width:360px;min-width:360px;background:#161b22;border-right:1px solid #30363d;display:flex;flex-direction:column;overflow:hidden}
  #sidebar h2{padding:10px 14px;font-size:12px;font-weight:600;color:#d2a8ff;border-bottom:1px solid #30363d;letter-spacing:.05em;text-transform:uppercase;flex-shrink:0}
  #thinking{flex:1;overflow-y:auto;padding:12px 14px;white-space:pre-wrap;color:#c5b1ff;line-height:1.6;font-size:11.5px}
  #thinking em{color:#6e7681}

  /* ── tools column ── */
  #tools-col{width:210px;min-width:210px;background:#0d1117;border-right:1px solid #30363d;display:flex;flex-direction:column;overflow:hidden}
  #tools-col h2{padding:10px 14px;font-size:12px;font-weight:600;color:#ffa657;border-bottom:1px solid #30363d;letter-spacing:.05em;text-transform:uppercase;flex-shrink:0}
  #tools-list{flex:1;overflow-y:auto;padding:10px 10px;display:flex;flex-direction:column;gap:5px}
  .tool-item{padding:5px 10px;border-radius:6px;border:1px solid #21262d;background:#161b22;color:#6e7681;font-size:11.5px;transition:all .25s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .tool-item.used{border-color:#e3b341;background:#1a1100;color:#ffa657;font-weight:700;box-shadow:0 0 6px #e3b34155}
  .tool-item .tool-args{display:block;font-size:10px;color:#6e7681;font-weight:400;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
  .tool-item.used .tool-args{color:#c9a227}
  #tools-list em{color:#484f58;font-size:11px;padding:4px 2px}

  /* ── event feed ── */
  #feed{flex:1;overflow-y:auto;padding:8px 10px}

  .ev{padding:5px 10px;margin-bottom:3px;border-radius:6px;border-left:3px solid transparent;line-height:1.5}
  .ts{font-size:10px;color:#484f58;margin-right:10px;display:inline-block;min-width:64px;vertical-align:top}

  .ev-step      {border-color:#1f6feb;background:#051222}
  .ev-step      .lbl{color:#58a6ff;font-weight:700}

  .ev-screenshot{border-color:#30363d;background:#161b22}
  .ev-screenshot .lbl{color:#6e7681}

  .ev-thinking  {border-color:#8957e5;background:#160d2a}
  .ev-thinking  .lbl{color:#d2a8ff;font-weight:600}
  .ev-thinking  #thinking-preview{color:#b392d4;font-style:italic;white-space:pre-wrap;word-break:break-word;display:block;margin-top:4px}
  .ev-thinking .txt{color:#c9d1d9;white-space:pre-wrap;word-break:break-word;font-size:12px;line-height:1.45;margin:4px 0 0}

  .ev-assistant{display:flex;align-items:flex-start;gap:12px;flex-wrap:nowrap;border-color:#388bfd;background:#0c1624}
  .ev-assistant > .ts{flex-shrink:0;margin-top:2px}
  .ev-assistant > .assist-wrap{flex:1;min-width:0}
  .ev-assistant .lbl{color:#79c0ff;font-weight:700}
  .ev-assistant .assist-head{display:flex;align-items:baseline;flex-wrap:wrap;gap:8px 12px;margin-bottom:10px;padding-bottom:8px;border-bottom:1px solid #21262d}
  .ev-assistant .assist-meta{font-size:11px;color:#8b949e;font-weight:500}
  .ev-assistant .assist-message-main{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 16px;margin:0}
  .ev-assistant .assist-prose{color:#e6edf3;font-size:14px;line-height:1.6;white-space:pre-wrap;word-break:break-word;margin:8px 0;padding:0}
  .ev-assistant .assist-fence{margin:12px 0;border:1px solid #30363d;border-radius:8px;overflow:hidden;background:#0d1117}
  .ev-assistant .assist-fence-hdr{font-size:10px;text-transform:uppercase;letter-spacing:.06em;color:#8b949e;padding:6px 10px;background:#21262d;border-bottom:1px solid #30363d}
  .ev-assistant .assist-fence-pre{margin:0;padding:10px 12px;font-size:13px;line-height:1.45;color:#a5d6ff;white-space:pre-wrap;word-break:break-word;font-family:'Courier New',monospace}
  .ev-assistant .assist-hint{font-size:11px;color:#d29922;margin:8px 0 0;padding:8px 10px;background:#1c1300;border-radius:6px;border:1px solid #6e4400;line-height:1.45}
  .ev-assistant ul.assist-tool-digest{list-style:none;margin:0;padding:0}
  .ev-assistant ul.assist-tool-digest li{margin:8px 0;padding:10px 12px;background:#0d1117;border:1px solid #30363d;border-radius:8px;font-size:13px;line-height:1.45}
  .ev-assistant ul.assist-tool-digest code{color:#79c0ff;font-size:13px}
  .ev-assistant .assist-args{color:#8b949e;font-size:12px;display:block;margin-top:4px;white-space:pre-wrap;word-break:break-word}
  .ev-assistant details.meta{margin-top:10px;border:1px dashed #30363d;border-radius:6px;background:#0d1117}
  .ev-assistant details.meta > summary{cursor:pointer;padding:6px 10px;font-size:10px;color:#6e7681;list-style-position:inside;text-transform:uppercase;letter-spacing:.05em}
  .ev-assistant details.meta .txt,
  .ev-assistant details.meta pre{font-size:10px;color:#8b949e;line-height:1.4;white-space:pre-wrap;word-break:break-word;margin:0}
  .assist-muted{color:#6e7681;font-style:italic}

  .ev-tool_result details{margin-top:6px;border:1px solid #238636;border-radius:6px;background:#010a04}
  .ev-tool_result details > summary{cursor:pointer;padding:6px 10px;font-size:11px;color:#56d364}
  .ev-tool_result details .blob-pre{margin:0;padding:8px 10px;max-height:240px;overflow:auto;font-size:10px;color:#aff5b4;white-space:pre-wrap;word-break:break-all}

  .ev-tool_call {border-color:#e3b341;background:#1a1100}
  .ev-tool_call .lbl{color:#ffa657;font-weight:600}
  .ev-tool_call .fn{color:#79c0ff}
  .ev-tool_call .ag{color:#6e7681}

  .ev-tool_result{border-color:#2ea043;background:#08160a}
  .ev-tool_result .lbl{color:#3fb950}
  .ev-tool_result .val{color:#aff5b4}

  .ev-error     {border-color:#da3633;background:#200909}
  .ev-error     .lbl{color:#f85149;font-weight:700}
  .ev-error     .val{color:#ffa198}

  .ev-reset     {border-color:#388bfd;background:#060f1a}
  .ev-reset     .lbl{color:#79c0ff;font-style:italic}

  .ev-autoskip  {border-color:#56d364;background:#041308}
  .ev-autoskip  .lbl{color:#56d364;font-weight:700}

  .ev-stuck     {border-color:#ff7b72;background:#1a0500}
  .ev-stuck     .lbl{color:#ffa198;font-weight:700}

  .ev-unknown   {border-color:#484f58;background:#161b22}
  .thinking-feed-body{color:#b392d4;font-size:12px;line-height:1.45;white-space:pre-wrap;word-break:break-word;margin-top:6px;max-height:180px;overflow-y:auto}

  /* ── mobile / narrow screens ── */
  @media (max-width:768px){
    body{font-size:14px;padding-bottom:env(safe-area-inset-bottom)}
    #hdr{flex-wrap:nowrap;align-items:center;gap:6px 8px;padding:8px 12px;padding-top:max(8px, env(safe-area-inset-top))}
    #hdr h1{font-size:13px;flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin:0}
    #step-badge{font-size:11px;padding:5px 8px;min-width:0;min-height:36px;display:inline-flex;align-items:center;justify-content:center}
    #clear-btn{font-size:12px;padding:6px 10px;min-height:36px;border-radius:8px}
    #dot{margin-left:0}
    #body{flex-direction:column;overflow:hidden;-webkit-overflow-scrolling:touch}
    /* Accordion: title in <summary>; hide duplicate h2 inside panels */
    #sidebar > h2,#tools-col > h2{display:none}
    details.dash-collapse{flex-shrink:0;border-bottom:1px solid #30363d;background:#161b22}
    details#panel-tools.dash-collapse{background:#0d1117}
    summary.dash-collapse-summary{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 14px;font-size:12px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;min-height:44px}
    summary.dash-collapse-summary::after{content:'▸';flex-shrink:0;color:#8b949e;font-size:14px;transition:transform .15s ease}
    details.dash-collapse[open] > summary.dash-collapse-summary::after{transform:rotate(90deg)}
    #panel-reasoning > summary.dash-collapse-summary{color:#d2a8ff}
    #panel-tools > summary.dash-collapse-summary{color:#ffa657}
    #sidebar{width:100%;min-width:0;max-height:none;border-right:none;border-bottom:none;flex-shrink:0}
    #tools-col{width:100%;min-width:0;max-height:none;border-right:none;border-bottom:none;flex-shrink:0}
    details#panel-reasoning.dash-collapse[open] #sidebar{max-height:32vh}
    details#panel-tools.dash-collapse[open] #tools-col{max-height:28vh}
    #thinking{font-size:12.5px}
    #feed{width:100%;min-height:0;flex:1 1 auto;overflow-y:auto;padding:8px 12px;padding-bottom:max(12px, env(safe-area-inset-bottom));-webkit-overflow-scrolling:touch}
    #tools-list{padding:8px 12px}
    .tool-item{white-space:normal;min-height:36px;display:flex;flex-direction:column;justify-content:center}
    .tool-item .tool-args{white-space:pre-wrap;word-break:break-word}
    .ev-assistant{flex-wrap:wrap;gap:8px}
    .ev-assistant > .ts{min-width:0}
    .ev-assistant .assist-message-main{padding:12px 14px}
    .ev-assistant .assist-prose{font-size:15px}
    .ev-assistant .assist-fence-pre{font-size:12px}
    .thinking-feed-body{max-height:140px}
  }

  @media (max-width:768px) and (max-height:500px){
    details#panel-reasoning.dash-collapse[open] #sidebar{max-height:24vh}
    details#panel-tools.dash-collapse[open] #tools-col{max-height:20vh}
  }

  ::-webkit-scrollbar{width:5px}
  ::-webkit-scrollbar-track{background:transparent}
  ::-webkit-scrollbar-thumb{background:#30363d;border-radius:3px}
</style>
</head>
<body>
<div id="hdr">
  <h1>🦜 Duolingo Agent Live</h1>
  <span id="step-badge">Step —</span>
  <button id="clear-btn" onclick="clearFeed()">Clear</button>
  <span id="dot"></span>
</div>
<div id="body">
  <details id="panel-reasoning" class="dash-collapse" open>
    <summary class="dash-collapse-summary">🧠 Model Reasoning</summary>
    <div id="sidebar">
      <h2>🧠 Model Reasoning</h2>
      <div id="thinking"><em>Waiting for model…</em></div>
    </div>
  </details>
  <details id="panel-tools" class="dash-collapse" open>
    <summary class="dash-collapse-summary">🔧 Tools</summary>
    <div id="tools-col">
      <h2>🔧 Tools</h2>
      <div id="tools-list"><em>Waiting for agent…</em></div>
    </div>
  </details>
  <div id="feed"></div>
</div>

<script>
(function syncDashCollapsePanels() {
  const mq = window.matchMedia('(max-width: 768px)');
  const pr = document.getElementById('panel-reasoning');
  const pt = document.getElementById('panel-tools');
  function apply() {
    if (!pr || !pt) return;
    const mobile = mq.matches;
    pr.open = !mobile;
    pt.open = !mobile;
  }
  apply();
  mq.addEventListener('change', apply);
})();

const feed      = document.getElementById('feed');
const thinking  = document.getElementById('thinking');
const toolsList = document.getElementById('tools-list');
const badge     = document.getElementById('step-badge');
const dot       = document.getElementById('dot');
let autoScroll  = true;

// ── Tools panel state ────────────────────────────────────────────────────────
let allTools    = [];   // [{name}] populated by tools_available event
let stepUsed    = {};   // {name: [args_str, ...]} reset on each step

function renderTools() {
  if (!allTools.length) return;
  toolsList.innerHTML = '';
  for (const name of allTools) {
    const el = document.createElement('div');
    el.className = 'tool-item' + (stepUsed[name] ? ' used' : '');
    el.id = 'tool-' + name;
    let inner = esc(name);
    if (stepUsed[name] && stepUsed[name].length) {
      inner += `<span class="tool-args">${esc(stepUsed[name].join(' | '))}</span>`;
    }
    el.innerHTML = inner;
    toolsList.appendChild(el);
  }
}

feed.addEventListener('scroll', () => {
  autoScroll = feed.scrollTop + feed.clientHeight >= feed.scrollHeight - 50;
});

function ts(epoch) {
  return new Date(epoch * 1000).toTimeString().slice(0,8);
}
function esc(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}

/** Turn model copy into HTML: prose keeps newlines; ``` fences ``` become labeled code cards. */
function formatAssistantBody(raw) {
  if (raw == null || raw === '') return '<em class="assist-muted">(empty)</em>';
  const s = String(raw);
  let out = '';
  let pos = 0;
  const re = /```(\w*)\r?\n?([\s\S]*?)```/g;
  let m;
  while ((m = re.exec(s)) !== null) {
    const before = s.slice(pos, m.index);
    if (before.trim()) out += `<div class="assist-prose">${esc(before)}</div>`;
    const lang = (m[1] || '').trim() || 'code';
    const code = m[2].replace(/\r\n/g, '\n').trim();
    const looksLikeTool = /^\s*\w+\s*\([^)]*\)\s*;?\s*$/m.test(code) && code.length < 400;
    const hint = looksLikeTool
      ? '<div class="assist-hint">The model wrote this in markdown instead of using the <strong>native tool API</strong> (see "tool_calls" below when present). Only real tool_calls control the browser.</div>'
      : '';
    out += `<div class="assist-fence"><div class="assist-fence-hdr">Markdown block · ${esc(lang)}</div><pre class="assist-fence-pre">${esc(code)}</pre></div>${hint}`;
    pos = re.lastIndex;
  }
  const after = s.slice(pos);
  if (after.trim()) out += `<div class="assist-prose">${esc(after)}</div>`;
  if (!out) out = `<div class="assist-prose">${esc(s)}</div>`;
  return out;
}

function detailsBlock(title, innerHtml, startOpen, countHint) {
  const hint = countHint ? ` <span style="color:#8b949e;font-weight:400">(${esc(countHint)})</span>` : '';
  const open = startOpen ? ' open' : '';
  return `<details${open}><summary>${esc(title)}${hint}</summary><div style="padding:8px 10px 10px">${innerHtml}</div></details>`;
}

/** Normalise event kind (some browsers / caches once saw odd casing). */
function eventKind(ev) {
  return String(ev && ev.type != null ? ev.type : '').trim().toLowerCase();
}

function etToolResultLike(ev) {
  return Object.prototype.hasOwnProperty.call(ev, 'name') && Object.prototype.hasOwnProperty.call(ev, 'text');
}

/**
 * Model-turn log line from live_logger (has `step` + `content`, not the agent-loop `step` event which uses `n`).
 */
function isAssistantLike(ev) {
  if (!ev || typeof ev !== 'object') return false;
  if (Object.prototype.hasOwnProperty.call(ev, 'n')) return false;
  if (Object.prototype.hasOwnProperty.call(ev, 'args') && Object.prototype.hasOwnProperty.call(ev, 'name')) return false;
  if (Object.prototype.hasOwnProperty.call(ev, 'text') && etToolResultLike(ev)) return false;
  return Object.prototype.hasOwnProperty.call(ev, 'content') && Object.prototype.hasOwnProperty.call(ev, 'step');
}

/** Pretty list when the API sends tool_calls but empty `content` (common for Yandex / OpenAI). */
function formatToolCallsDigest(tc) {
  if (!tc || !Array.isArray(tc) || !tc.length) return '';
  let out = '<ul class="assist-tool-digest">';
  for (const x of tc) {
    const name = esc(x.name || '');
    let raw = x.arguments != null ? String(x.arguments) : '{}';
    let pretty = raw;
    try {
      pretty = JSON.stringify(JSON.parse(raw), null, 2);
    } catch (_) {}
    out += `<li><code>${name}</code><span class="assist-args">${esc(pretty)}</span></li>`;
  }
  out += '</ul>';
  return out;
}

function appendAssistantEvent(el, t, ev) {
  el.className = 'ev ev-assistant';
  const stepLabel = ev.step != null ? ev.step : '?';
  const c = ev.content != null ? String(ev.content) : '';
  const r = ev.reasoning != null ? String(ev.reasoning) : '';
  const tc = ev.tool_calls;
  const hasTc = tc && Array.isArray(tc) && tc.length;
  const showReasoningInMain = !c.trim() && r.trim();
  const showToolsDigestInMain = !c.trim() && !r.trim() && hasTc;

  let inner = `<div class="assist-wrap">`;
  inner += `<div class="assist-head">`;
  inner += `<span class="lbl">💬 Assistant</span>`;
  inner += `<span class="assist-meta">agent step ${esc(String(stepLabel))}</span>`;
  inner += `</div>`;

  if (c.trim()) {
    inner += `<div class="assist-message-main">${formatAssistantBody(c)}</div>`;
  } else if (showReasoningInMain) {
    inner += `<div class="assist-message-main"><p class="assist-muted" style="margin:0 0 10px">No user-visible reply text — reasoning stream only:</p><div class="assist-prose">${esc(r)}</div></div>`;
  } else if (showToolsDigestInMain) {
    inner += `<div class="assist-message-main"><p class="assist-muted" style="margin:0 0 10px">No plain-text reply — the model turn is <strong>tools only</strong> (normal for YandexGPT / OpenAI-style APIs):</p>${formatToolCallsDigest(tc)}</div>`;
  } else {
    inner += `<div class="assist-message-main"><em class="assist-muted">(empty turn: no content, reasoning, or tools in this log line)</em></div>`;
  }

  const metaParts = [];
  if (c.trim() && r.trim()) metaParts.push(`<div class="assist-meta" style="margin-bottom:6px">reasoning</div><pre class="txt">${esc(r)}</pre>`);
  if (c.trim() && hasTc) metaParts.push(`<div class="assist-meta" style="margin:8px 0 4px">tool_calls (raw)</div><pre class="txt">${esc(JSON.stringify(tc, null, 2))}</pre>`);
  if (showReasoningInMain && hasTc) metaParts.push(`<div class="assist-meta" style="margin:8px 0 4px">tool_calls (raw)</div><pre class="txt">${esc(JSON.stringify(tc, null, 2))}</pre>`);

  if (metaParts.length) {
    inner += `<details class="meta"><summary>Technical</summary><div style="padding:8px 10px 10px">${metaParts.join('')}</div></details>`;
  }
  inner += `</div>`;

  el.innerHTML = `${t}${inner}`;
}

function appendEvent(ev) {
  if (!ev || typeof ev !== 'object') return;
  const el = document.createElement('div');
  const t  = `<span class="ts">${ts(ev.ts)}</span>`;

  const et = eventKind(ev);

  if (et === 'tools_available') {
    allTools = ev.names || [];
    stepUsed = {};
    renderTools();
    return; // no feed row

  } else if (isAssistantLike(ev) || et === 'assistant') {
    appendAssistantEvent(el, t, ev);

  } else if (et === 'step') {
    stepUsed = {};
    renderTools();
    badge.textContent = `Step ${ev.n}`;
    el.className = 'ev ev-step';
    const n = ev.n;
    const lbl = (n === 0)
      ? '── Session started ─────────────────────────────'
      : `── Agent step ${n} ───────────────────────────────`;
    el.innerHTML = `${t}<span class="lbl">${lbl}</span>`;

  } else if (et === 'screenshot') {
    el.className = 'ev ev-screenshot';
    el.innerHTML = `${t}<span class="lbl">${esc(ev.status)}</span>`;

  } else if (et === 'thinking_start') {
    thinking.textContent = '';
    el.className = 'ev ev-thinking';
    el.id = 'thinking-feed-row';
    el.innerHTML = `${t}<span class="lbl">🧠 THINKING</span><div id="thinking-preview" class="thinking-feed-body"><em class="assist-muted">streaming…</em></div>`;

  } else if (et === 'thinking_chunk') {
    thinking.textContent += ev.text || '';
    thinking.scrollTop = thinking.scrollHeight;
    const prev = document.getElementById('thinking-preview');
    if (prev) {
      prev.innerHTML = '';
      prev.appendChild(document.createTextNode(thinking.textContent));
    }
    return;

  } else if (et === 'thinking') {
    const full = esc(ev.text || '');
    el.className = 'ev ev-thinking';
    el.innerHTML = `${t}<span class="lbl">🧠 THINKING</span><pre class="txt">${full}</pre>`;
    thinking.textContent = ev.text || '';
    thinking.scrollTop = thinking.scrollHeight;

  } else if (et === 'tool_call') {
    // Highlight in tools panel
    const argStr = Object.keys(ev.args||{}).length
      ? JSON.stringify(ev.args)
      : '';
    if (!stepUsed[ev.name]) stepUsed[ev.name] = [];
    if (argStr) stepUsed[ev.name].push(argStr);
    renderTools();
    const a = esc(JSON.stringify(ev.args||{}));
    el.className = 'ev ev-tool_call';
    el.innerHTML = `${t}<span class="lbl">→</span> <span class="fn">${esc(ev.name)}</span><span class="ag">(${a})</span>`;

  } else if (et === 'tool_result') {
    el.className = 'ev ev-tool_result';
    const txt = ev.text || '';
    const nm = ev.name ? `<span class="fn" style="color:#aff5b4">${esc(ev.name)}</span> ` : '';
    const huge = txt.length > 1200 && /^[A-Za-z0-9+/=\s]+$/.test(txt.slice(0, 120));
    if (huge) {
      el.innerHTML = `${t}<span class="lbl">←</span> ${nm}<span class="val">large payload</span>` +
        detailsBlock('Full tool result (' + txt.length + ' chars, likely base64 image)', `<pre class="blob-pre">${esc(txt)}</pre>`, false, null);
    } else {
      el.innerHTML = `${t}<span class="lbl">←</span> ${nm}<span class="val">${esc(txt)}</span>`;
    }

  } else if (et === 'error') {
    el.className = 'ev ev-error';
    el.innerHTML = `${t}<span class="lbl">⚠ ERROR</span>  <span class="val">${esc(ev.text||'')}</span>`;

  } else if (et === 'reset') {
    el.className = 'ev ev-reset';
    el.innerHTML = `${t}<span class="lbl">↺ new question — exercise context reset</span>`;

  } else if (et === 'autoskip') {
    el.className = 'ev ev-autoskip';
    el.innerHTML = `${t}<span class="lbl">⚡ AUTO-SKIP</span>  ${esc(ev.btn||'')}`;

  } else if (et === 'stuck') {
    el.className = 'ev ev-stuck';
    el.innerHTML = `${t}<span class="lbl">⟳ STUCK — ${esc(ev.reason||'')}</span>`;

  } else {
    el.className = 'ev ev-unknown';
    el.innerHTML = `${t}<span class="lbl" style="color:#8b949e">UNKNOWN EVENT</span> <span class="assist-prose" style="display:block;margin-top:4px">${esc(JSON.stringify(ev, null, 2))}</span>`;
  }

  feed.appendChild(el);
  if (autoScroll) feed.scrollTop = feed.scrollHeight;
}

function clearFeed() {
  feed.innerHTML     = '';
  thinking.innerHTML = '<em>Cleared.</em>';
  badge.textContent  = 'Step —';
  stepUsed           = {};
  renderTools();
}

// ── SSE connection ────────────────────────────────────────────────────────────
function connect() {
  const es = new EventSource('/stream');

  es.onopen = () => {
    dot.className = 'live';
  };
  es.onerror = () => {
    dot.className = '';
    es.close();
    setTimeout(connect, 2000);  // auto-reconnect
  };
  es.onmessage = (e) => {
    try { appendEvent(JSON.parse(e.data)); } catch {}
  };
}
connect();
</script>
</body>
</html>
"""


# ── HTTP handler ───────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        pass  # silence default request log spam

    def handle_error(self):
        pass  # silence noisy socket errors on this handler

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            pass  # browser closed connection early — completely normal

    def do_GET(self):
        if self.path == "/":
            body = HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

            # Make sure the log file exists
            LOG_FILE.touch(exist_ok=True)

            pos = 0
            # Start from the beginning so the browser sees all events from the last run
            try:
                pos = 0
                while True:
                    with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(pos)
                        lines = f.readlines()
                        pos = f.tell()
                    for line in lines:
                        line = line.strip()
                        if not line:
                            continue
                        payload = f"data: {line}\n\n".encode()
                        try:
                            self.wfile.write(payload)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError):
                            return
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                time.sleep(0.5)

        else:
            self.send_response(404)
            self.end_headers()


# ── Entry point ────────────────────────────────────────────────────────────────

class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return  # browser dropped connection — not an error
        super().handle_error(request, client_address)


if __name__ == "__main__":
    LOG_FILE.touch(exist_ok=True)
    host = DASHBOARD_HOST
    port = DASHBOARD_PORT
    server = _QuietServer((host, port), Handler)
    print(f"[dashboard] Listening on {host}:{port}")
    print(f"[dashboard] This machine:  http://127.0.0.1:{port}/")
    if host in ("0.0.0.0", "::"):
        lan = _guess_lan_ip()
        print(f"[dashboard] Same Wi‑Fi/LAN:   http://{lan}:{port}/  (if firewall allows inbound TCP {port})")
    print(f"[dashboard] Watching: {LOG_FILE}")
    print(
        "[dashboard] Internet: open the port in your cloud firewall / router, or run a tunnel "
        "(e.g. `cloudflared tunnel --url http://127.0.0.1:%s`) and share that HTTPS link." % port
    )
    print("[dashboard] Security: no authentication — do not expose on untrusted networks.\n")
    print("[dashboard] Press Ctrl+C to stop.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[dashboard] Stopped.")
