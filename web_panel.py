import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple


PANEL_VERSION = "2026-12-13-v13"

PANEL_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>NIKKE 爆裂轴助手 · 配置面板</title>
<style>
  :root {
    --bg: #0b101b;
    --card: #121a2b;
    --card2: #182238;
    --border: rgba(255,255,255,0.10);
    --text: #e6edf7;
    --muted: #8fa3bf;
    --b1: #4ade80;
    --b2: #facc15;
    --b3: #f87171;
    --accent: #38bdf8;
    --ok: #34d399;
    --warn: #f59e0b;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 20px; background: var(--bg); color: var(--text);
    font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif;
    line-height: 1.45;
  }
  .wrap { max-width: 1180px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  .topbar {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; padding: 14px 18px; background: var(--card); border: 1px solid var(--border);
    border-radius: 14px;
  }
  .title-box { display: flex; align-items: center; gap: 12px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 8px var(--ok); }
  .dot.off { background: #ef4444; box-shadow: 0 0 8px #ef4444; }
  h1 { font-size: 18px; margin: 0; }
  .sub { font-size: 12px; color: var(--muted); }
  .row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .grid2 { display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; }
  @media (max-width: 960px) { .grid2 { grid-template-columns: 1fr; } }
  .card {
    background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 16px;
    display: flex; flex-direction: column; gap: 12px;
  }
  .card h2 { font-size: 15px; margin: 0; color: #f8fafc; display: flex; align-items: center; justify-content: space-between; }
  button, select, input[type="text"], input[type="number"] {
    background: var(--card2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 10px; font-size: 13px; font-family: inherit;
  }
  button { cursor: pointer; transition: 0.15s; }
  button:hover { border-color: rgba(255,255,255,0.28); background: #202e4a; }
  .btn-primary { background: #0284c7; border-color: #38bdf8; color: #fff; font-weight: 600; }
  .btn-primary:hover { background: #0369a1; }
  .btn-dirty { background: #b45309; border-color: #f59e0b; color: #fff; font-weight: 600; }
  .btn-dirty:hover { background: #92400e; }
  .btn-auto { background: rgba(52,211,153,0.18); border-color: var(--ok); color: var(--ok); font-weight: 600; }
  .btn-remind { background: rgba(56,189,248,0.18); border-color: var(--accent); color: var(--accent); font-weight: 600; }
  .btn-danger { background: rgba(248,113,113,0.14); border-color: rgba(248,113,113,0.45); color: #fca5a5; }
  .slots { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; }
  @media (max-width: 720px) { .slots { grid-template-columns: repeat(2, 1fr); } }
  .slot-card {
    background: var(--card2); border: 1px solid var(--border); border-radius: 10px; padding: 10px;
    display: flex; flex-direction: column; gap: 8px; align-items: center;
  }
  .avatar {
    width: 64px; height: 84px; border-radius: 8px; background: #0d1422; border: 1px dashed rgba(255,255,255,0.18);
    display: flex; align-items: center; justify-content: center; overflow: hidden; color: var(--muted); font-weight: 700;
  }
  .avatar img { width: 100%; height: 100%; object-fit: cover; }
  .slot-card input[type="text"] { width: 100%; text-align: center; padding: 5px; }
  .checks { display: flex; gap: 6px; font-size: 12px; }
  .checks label { display: flex; align-items: center; gap: 2px; cursor: pointer; }
  .rot-box {
    background: var(--card2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px;
    display: flex; flex-direction: column; gap: 8px;
  }
  .rot-head { display: flex; align-items: center; justify-content: space-between; font-size: 13px; font-weight: 600; }
  .badge { padding: 2px 8px; border-radius: 6px; font-size: 12px; font-weight: 700; color: #0f172a; }
  .b-B1 { background: var(--b1); }
  .b-B2 { background: var(--b2); }
  .b-B3 { background: var(--b3); }
  .seq-list { display: flex; flex-wrap: wrap; gap: 6px; min-height: 30px; align-items: center; }
  .step-chip {
    display: inline-flex; align-items: center; gap: 6px; padding: 4px 8px; border-radius: 7px;
    background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); font-size: 12px;
  }
  .step-chip .del { cursor: pointer; color: #fca5a5; font-weight: 700; padding: 0 2px; }
  .add-bar { display: flex; flex-wrap: wrap; gap: 6px; }
  .add-bar button { padding: 3px 8px; font-size: 12px; }
  .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; font-size: 13px; }
  .field { display: flex; flex-direction: column; gap: 4px; }
  .field label { font-size: 12px; color: var(--muted); display: flex; justify-content: space-between; }
  input[type="range"] { width: 100%; accent-color: var(--accent); }
  .status-pills { display: flex; flex-wrap: wrap; gap: 8px; }
  .pill {
    padding: 4px 10px; border-radius: 8px; font-size: 12px;
    background: var(--card2); border: 1px solid var(--border);
  }
  .log-box {
    max-height: 220px; overflow-y: auto; background: #0d1320; border: 1px solid var(--border);
    border-radius: 10px; padding: 8px 10px; font-size: 12px; display: flex; flex-direction: column; gap: 4px;
  }
  .log-item { display: flex; gap: 8px; color: #cbd5e1; }
  .log-time { color: var(--muted); flex-shrink: 0; }
  .toast {
    position: fixed; right: 20px; bottom: 20px; padding: 10px 16px; border-radius: 10px;
    background: #065f46; border: 1px solid var(--ok); color: #ecfdf5; font-size: 13px;
    opacity: 0; pointer-events: none; transition: 0.2s;
  }
  .toast.show { opacity: 1; }
  .footer {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px; padding: 12px 16px; background: var(--card); border: 1px solid var(--border);
    border-radius: 14px; font-size: 12px; color: var(--muted);
  }
  .footer a { color: var(--accent); text-decoration: none; }
  .footer a:hover { text-decoration: underline; }
  .copy-btn { padding: 2px 7px; font-size: 11px; margin-left: 4px; }
  .disclaimer {
    font-size: 11px; color: var(--muted); opacity: 0.82; padding: 0 6px; line-height: 1.5;
  }
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="title-box">
      <div id="connDot" class="dot"></div>
      <div>
        <h1>NIKKE 爆裂轴助手 <span id="verTag" class="sub" style="font-weight:400;margin-left:6px"></span></h1>
        <div class="sub">F8 切模式 · F6 归零 · PgUp/PgDn 调轮 · F7 切预设 · End 退出</div>
      </div>
    </div>
    <div class="row">
      <button id="modeBtn" class="btn-remind" onclick="doAction('toggle_mode')">模式: 纯提醒</button>
      <span id="roundPill" class="pill">第 1 轮</span>
      <button onclick="doAction('prev_round')">上一轮</button>
      <button onclick="doAction('reset_round')">归零第1轮</button>
      <button onclick="doAction('next_round')">下一轮</button>
      <button id="checkUpdBtn" onclick="triggerCheckUpdate()">检查更新</button>
      <button class="btn-danger" onclick="shutdownAssist()">退出助手</button>
    </div>
  </div>

  <div id="updateBanner" class="card" style="display:none;border-color:var(--accent);background:rgba(14,116,144,0.18)">
    <div class="row" style="justify-content:space-between;width:100%">
      <div>
        <b id="updTitle" style="color:#7dd3fc">发现新版本</b>
        <div id="updNotes" class="sub" style="white-space:pre-line;margin-top:4px"></div>
        <div id="updErr" class="sub" style="color:#fca5a5;margin-top:4px;display:none"></div>
      </div>
      <div class="row">
        <button id="autoUpdBtn" class="btn-primary" style="display:none" onclick="startSelfUpdate()">一键更新并重启</button>
        <a id="updLink" href="#" target="_blank" rel="noopener noreferrer" class="btn-primary" style="text-decoration:none;padding:6px 12px;border-radius:8px;font-size:13px">前往下载新版</a>
        <button id="ignoreUpdBtn" onclick="ignoreUpdate()">跳过此版本</button>
      </div>
    </div>
  </div>

  <div class="card">
    <h2>
      <span>配队与 1~5 号位站位</span>
      <div class="row">
        <select id="presetSelect" onchange="onSelectPreset(this.value)"></select>
        <input id="presetNameInput" type="text" placeholder="配队名称" style="width:160px" oninput="markDirty()" />
        <button onclick="newPreset()">新建</button>
        <button onclick="duplicatePreset()">复制</button>
        <button class="btn-danger" onclick="deletePreset()">删除</button>
        <button onclick="exportConfigFile()" title="导出当前配置与全部配队预设">导出配置</button>
        <button onclick="document.getElementById('importCfgFile').click()" title="从旧版 config.json 导入配队预设">导入配置</button>
        <input id="importCfgFile" type="file" accept=".json,application/json" style="display:none" onchange="importConfigFile(this)" />
      </div>
    </h2>
    <div class="slots" id="slotsGrid"></div>
    <div class="row" style="justify-content:space-between">
      <span class="sub">进战斗后会自动抓取底部 5 人头像用于识别（无需手动截图）；换队伍后点右侧刷新头像。</span>
      <button onclick="doAction('reset_portraits')">重新抓取头像</button>
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2>
        <span>爆裂循环轴编排（按轮次循环）</span>
        <div class="row">
          <span class="sub">例：2皇1马点「皇冠、皇冠、马斯特」</span>
          <button class="btn-danger" style="padding:3px 9px;font-size:12px" onclick="clearAllRotations()">清空全部</button>
        </div>
      </h2>
      <div id="rotationsArea" style="display:flex;flex-direction:column;gap:10px"></div>
    </div>

    <div class="card">
      <h2>
        <span>悬浮窗与触发参数</span>
        <button id="saveCfgBtn" class="btn-primary" onclick="saveConfig()">保存配置并热生效</button>
      </h2>
      <div class="form-grid">
        <div class="field">
          <label><span>显示悬浮提醒窗</span></label>
          <select id="ovEnabled" onchange="markDirty()">
            <option value="true">开启</option>
            <option value="false">关闭</option>
          </select>
        </div>
        <div class="field">
          <label><span>爆裂快捷键 (A~G)</span></label>
          <input id="burstKeys" type="text" value="A,S,D,F,G" oninput="markDirty()" />
        </div>
        <div class="field">
          <label><span>水平位置 X</span><span id="ovXVal">0.78</span></label>
          <input id="ovX" type="range" min="0.02" max="0.95" step="0.005" oninput="ovXVal.textContent=this.value;markDirty()" />
        </div>
        <div class="field">
          <label><span>垂直位置 Y</span><span id="ovYVal">0.14</span></label>
          <input id="ovY" type="range" min="0.02" max="0.90" step="0.005" oninput="ovYVal.textContent=this.value;markDirty()" />
        </div>
        <div class="field">
          <label><span>透明度</span><span id="ovOpVal">0.80</span></label>
          <input id="ovOp" type="range" min="0.25" max="1.00" step="0.05" oninput="ovOpVal.textContent=this.value;markDirty()" />
        </div>
        <div class="field">
          <label><span>宽度 / 缩放</span><span id="ovScaleVal">1.0</span></label>
          <div class="row">
            <input id="ovWidth" type="number" min="240" max="520" step="10" style="width:78px" oninput="markDirty()" />
            <input id="ovScale" type="range" min="0.75" max="1.60" step="0.05" style="flex:1" oninput="ovScaleVal.textContent=this.value;markDirty()" />
          </div>
        </div>
        <div class="field">
          <label><span>目标冷却最大等待 (秒)</span></label>
          <input id="cdWaitMax" type="number" min="0.2" max="10" step="0.1" oninput="markDirty()" />
        </div>
        <div class="field">
          <label><span>目标不可用时自动兜底</span></label>
          <select id="fallbackAvail" onchange="markDirty()">
            <option value="true">是（改按首位可用）</option>
            <option value="false">否（锁定等手操）</option>
          </select>
        </div>
        <div class="field">
          <label><span>触发提示音</span></label>
          <select id="beepToggle" onchange="markDirty()">
            <option value="false">静音</option>
            <option value="true">开启提示音</option>
          </select>
        </div>
        <div class="field">
          <label><span>阶段稳定防抖 (ms，0=竞速秒开)</span></label>
          <input id="settleMs" type="number" min="0" max="600" step="10" oninput="markDirty()" />
        </div>
        <div class="field">
          <label><span>关游戏后自动退出</span></label>
          <select id="autoExitToggle" onchange="markDirty()">
            <option value="true">开启（推荐）</option>
            <option value="false">关闭</option>
          </select>
        </div>
        <div class="field">
          <label><span>启动时自动检查更新</span></label>
          <select id="checkUpdatesToggle" onchange="markDirty()">
            <option value="true">开启（推荐）</option>
            <option value="false">关闭</option>
          </select>
        </div>
      </div>
    </div>
  </div>

  <div class="card">
    <h2><span>实时识别状态与最近动作</span><span id="lastActionTxt" class="sub"></span></h2>
    <div class="status-pills" id="livePills"></div>
    <div class="log-box" id="logBox"></div>
  </div>
  <div class="footer">
    <div class="row" style="gap:12px">
      <span>建议与 Bug 反馈：</span>
      <span>QQ <b style="color:var(--text)">2661540317</b><button class="copy-btn" onclick="copyContact('2661540317', 'QQ')">复制</button></span>
      <span>邮箱 <a href="mailto:2661540317@qq.com">2661540317@qq.com</a><button class="copy-btn" onclick="copyContact('2661540317@qq.com', '邮箱')">复制</button></span>
      <a href="https://github.com/sleep-with-stars/nikke-burst-assist/issues" target="_blank" rel="noopener noreferrer">GitHub Issues</a>
    </div>
    <span>遇到识别异常或卡轴时，游戏内按 F9 生成诊断包并附带反馈</span>
  </div>
  <div class="disclaimer">免责声明：本工具不读内存、不注入进程；默认「纯提醒」无输入操作，「自动释放」涉及系统模拟按键，请自行评估游戏规则与冲榜风险，一切后果由使用者自负。</div>
</div>
<div id="toast" class="toast">已保存并生效</div>

<script>
const CLIENT_PANEL_VERSION = "2026-12-13-v13";
let state = null;
let draftCfg = null;
let dirty = false;
let lastSyncedCfgJson = '';
let syncGen = 0;
let thumbs = {};
let prevCheckingUpd = false;

function syncSaveButton() {
  const btn = document.getElementById('saveCfgBtn');
  if (!btn) return;
  if (dirty) {
    btn.className = 'btn-dirty';
    btn.textContent = '有未保存修改 · 点此保存生效';
  } else {
    btn.className = 'btn-primary';
    btn.textContent = '保存配置并热生效';
  }
}

function markDirty() { dirty = true; syncGen++; syncSaveButton(); }
function clearDirty() { dirty = false; syncSaveButton(); }

function updateAvatarElementsOnly() {
  document.querySelectorAll('#slotsGrid .avatar[data-slot]').forEach(av => {
    const k = av.dataset.slot;
    av.innerHTML = '';
    if (thumbs[k]) {
      const img = document.createElement('img');
      img.src = thumbs[k];
      av.appendChild(img);
    } else {
      av.textContent = '#' + k;
    }
  });
}

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  setTimeout(() => el.classList.remove('show'), 1800);
}

async function copyContact(text, label) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement('textarea');
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
    }
    showToast(`已复制${label}：${text}`);
  } catch (e) {
    showToast(`复制失败，请手动复制：${text}`);
  }
}

function getActivePreset() {
  if (!draftCfg) return null;
  return draftCfg.presets.find(p => p.id === draftCfg.active_preset_id) || draftCfg.presets[0];
}

function renderSlotsAndRotations() {
  const preset = getActivePreset();
  if (!preset) return;
  document.getElementById('presetNameInput').value = preset.name || '';

  const sel = document.getElementById('presetSelect');
  sel.innerHTML = '';
  for (const p of draftCfg.presets) {
    const opt = document.createElement('option');
    opt.value = p.id;
    opt.textContent = p.name;
    if (p.id === preset.id) opt.selected = true;
    sel.appendChild(opt);
  }

  const grid = document.getElementById('slotsGrid');
  grid.innerHTML = '';
  for (let i = 1; i <= 5; i++) {
    const k = String(i);
    const s = preset.slots[k] || { name: i + '号位', stages: [] };
    const card = document.createElement('div');
    card.className = 'slot-card';

    const av = document.createElement('div');
    av.className = 'avatar';
    av.dataset.slot = k;
    if (thumbs[k]) {
      const img = document.createElement('img');
      img.src = thumbs[k];
      av.appendChild(img);
    } else {
      av.textContent = '#' + i;
    }

    const nameIn = document.createElement('input');
    nameIn.type = 'text';
    nameIn.dataset.slot = k;
    nameIn.value = s.name || '';
    nameIn.oninput = () => {
      const p = getActivePreset();
      if (!p) return;
      p.slots = p.slots || {};
      p.slots[k] = p.slots[k] || { name: i + '号位', stages: [] };
      p.slots[k].name = nameIn.value;
      markDirty();
      renderRotationsOnly();
    };

    const chk = document.createElement('div');
    chk.className = 'checks';
    for (const st of ['B1', 'B2', 'B3']) {
      const lb = document.createElement('label');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.dataset.slot = k;
      cb.dataset.stage = st;
      cb.checked = (s.stages || []).includes(st);
      cb.onchange = () => {
        const p = getActivePreset();
        if (!p) return;
        p.slots = p.slots || {};
        p.slots[k] = p.slots[k] || { name: i + '号位', stages: [] };
        const arr = new Set(p.slots[k].stages || []);
        if (cb.checked) arr.add(st); else arr.delete(st);
        p.slots[k].stages = ['B1','B2','B3'].filter(x => arr.has(x));
        markDirty();
      };
      lb.appendChild(cb);
      lb.appendChild(document.createTextNode(st));
      chk.appendChild(lb);
    }

    card.appendChild(av);
    card.appendChild(nameIn);
    card.appendChild(chk);
    grid.appendChild(card);
  }
  renderRotationsOnly();
}

function slotLabel(preset, val) {
  if (val === 0) return '任意可用(0)';
  if (val === -1) return '手动跳过(-1)';
  const s = preset.slots[String(val)];
  return `#${val} ${s ? s.name : val + '号位'}`;
}

function clearAllRotations() {
  const p = getActivePreset();
  if (!p) return;
  p.rotations = { B1: [], B2: [], B3: [] };
  markDirty();
  renderRotationsOnly();
}

function renderRotationsOnly() {
  const preset = getActivePreset();
  if (!preset) return;
  const area = document.getElementById('rotationsArea');
  area.innerHTML = '';

  const stageNames = { B1: '爆裂阶段 I', B2: '爆裂阶段 II', B3: '爆裂阶段 III' };
  for (const st of ['B1', 'B2', 'B3']) {
    const box = document.createElement('div');
    box.className = 'rot-box';

    const arr = (preset.rotations && preset.rotations[st]) || [];

    const head = document.createElement('div');
    head.className = 'rot-head';
    head.innerHTML = `<span><span class="badge b-${st}">${st}</span> ${stageNames[st]}</span>`;
    const headRight = document.createElement('div');
    headRight.className = 'row';
    const cycleSpan = document.createElement('span');
    cycleSpan.className = 'sub';
    cycleSpan.textContent = `周期 ${arr.length} 轮`;
    const clrBtn = document.createElement('button');
    clrBtn.className = 'btn-danger';
    clrBtn.style.cssText = 'padding:2px 8px;font-size:11px';
    clrBtn.textContent = '清空';
    clrBtn.disabled = arr.length === 0;
    clrBtn.onclick = () => {
      const p = getActivePreset();
      if (!p) return;
      p.rotations = p.rotations || {};
      p.rotations[st] = [];
      markDirty();
      renderRotationsOnly();
    };
    headRight.appendChild(cycleSpan);
    headRight.appendChild(clrBtn);
    head.appendChild(headRight);
    box.appendChild(head);

    const seqDiv = document.createElement('div');
    seqDiv.className = 'seq-list';
    if (arr.length === 0) {
      seqDiv.innerHTML = '<span class="sub">空（按任意可用释放）</span>';
    } else {
      arr.forEach((val, idx) => {
        const chip = document.createElement('span');
        chip.className = 'step-chip';
        chip.innerHTML = `<b>${idx + 1}.</b> ${slotLabel(preset, val)} `;
        const del = document.createElement('span');
        del.className = 'del';
        del.textContent = '×';
        del.onclick = () => {
          const p = getActivePreset();
          if (!p) return;
          p.rotations = p.rotations || {};
          p.rotations[st] = p.rotations[st] || [];
          p.rotations[st].splice(idx, 1);
          markDirty();
          renderRotationsOnly();
        };
        chip.appendChild(del);
        seqDiv.appendChild(chip);
      });
    }
    box.appendChild(seqDiv);

    const addBar = document.createElement('div');
    addBar.className = 'add-bar';
    for (let i = 1; i <= 5; i++) {
      const s = preset.slots[String(i)] || { name: i + '号', stages: [] };
      const btn = document.createElement('button');
      btn.textContent = `+ #${i} ${s.name}`;
      btn.onclick = () => {
        const p = getActivePreset();
        if (!p) return;
        p.rotations = p.rotations || {};
        p.rotations[st] = p.rotations[st] || [];
        p.rotations[st].push(i);
        markDirty();
        renderRotationsOnly();
      };
      addBar.appendChild(btn);
    }
    const bAny = document.createElement('button');
    bAny.textContent = '+ 任意可用';
    bAny.onclick = () => {
      const p = getActivePreset();
      if (!p) return;
      p.rotations = p.rotations || {};
      p.rotations[st] = p.rotations[st] || [];
      p.rotations[st].push(0);
      markDirty();
      renderRotationsOnly();
    };
    const bSkip = document.createElement('button');
    bSkip.textContent = '+ 手动跳过';
    bSkip.onclick = () => {
      const p = getActivePreset();
      if (!p) return;
      p.rotations = p.rotations || {};
      p.rotations[st] = p.rotations[st] || [];
      p.rotations[st].push(-1);
      markDirty();
      renderRotationsOnly();
    };
    addBar.appendChild(bAny);
    addBar.appendChild(bSkip);
    box.appendChild(addBar);

    area.appendChild(box);
  }
}

function renderParamsForm() {
  if (!draftCfg) return;
  const ov = draftCfg.overlay || {};
  document.getElementById('ovEnabled').value = String(ov.enabled !== false);
  document.getElementById('burstKeys').value = (draftCfg.burst_keys || ['A','S','D','F','G']).join(',');
  document.getElementById('ovX').value = ov.x_norm ?? 0.785;
  document.getElementById('ovXVal').textContent = ov.x_norm ?? 0.785;
  document.getElementById('ovY').value = ov.y_norm ?? 0.145;
  document.getElementById('ovYVal').textContent = ov.y_norm ?? 0.145;
  document.getElementById('ovOp').value = ov.opacity ?? 0.80;
  document.getElementById('ovOpVal').textContent = ov.opacity ?? 0.80;
  document.getElementById('ovWidth').value = ov.width ?? 310;
  document.getElementById('ovScale').value = ov.scale ?? 1.0;
  document.getElementById('ovScaleVal').textContent = ov.scale ?? 1.0;
  document.getElementById('cdWaitMax').value = draftCfg.cd_wait_max_s ?? 2.0;
  document.getElementById('fallbackAvail').value = String(draftCfg.fallback_if_unavailable !== false);
  document.getElementById('beepToggle').value = String(Boolean(draftCfg.beep));
  document.getElementById('settleMs').value = draftCfg.stage_settle_ms ?? 0;
  document.getElementById('autoExitToggle').value = String(draftCfg.auto_exit_with_game !== false);
  document.getElementById('checkUpdatesToggle').value = String(draftCfg.check_updates !== false);
}

function collectFormIntoDraft() {
  const preset = getActivePreset();
  if (preset) {
    const nm = document.getElementById('presetNameInput').value.trim();
    if (nm) preset.name = nm;
    preset.slots = preset.slots || {};
    for (let i = 1; i <= 5; i++) {
      const k = String(i);
      const nameEl = document.querySelector(`#slotsGrid input[type="text"][data-slot="${k}"]`);
      const stages = [];
      for (const st of ['B1', 'B2', 'B3']) {
        const cbEl = document.querySelector(`#slotsGrid input[type="checkbox"][data-slot="${k}"][data-stage="${st}"]`);
        if (cbEl && cbEl.checked) stages.push(st);
      }
      preset.slots[k] = {
        name: nameEl ? (nameEl.value.trim() || (i + '号位')) : ((preset.slots[k] && preset.slots[k].name) || (i + '号位')),
        stages,
      };
    }
  }
  draftCfg.overlay = {
    enabled: document.getElementById('ovEnabled').value === 'true',
    x_norm: parseFloat(document.getElementById('ovX').value),
    y_norm: parseFloat(document.getElementById('ovY').value),
    opacity: parseFloat(document.getElementById('ovOp').value),
    width: parseInt(document.getElementById('ovWidth').value, 10) || 310,
    scale: parseFloat(document.getElementById('ovScale').value) || 1.0,
  };
  draftCfg.burst_keys = document.getElementById('burstKeys').value
    .split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
  draftCfg.cd_wait_max_s = parseFloat(document.getElementById('cdWaitMax').value) || 2.0;
  draftCfg.fallback_if_unavailable = document.getElementById('fallbackAvail').value === 'true';
  draftCfg.beep = document.getElementById('beepToggle').value === 'true';
  const settleVal = parseInt(document.getElementById('settleMs').value, 10);
  draftCfg.stage_settle_ms = Number.isNaN(settleVal) ? 0 : Math.max(0, settleVal);
  draftCfg.auto_exit_with_game = document.getElementById('autoExitToggle').value === 'true';
  draftCfg.check_updates = document.getElementById('checkUpdatesToggle').value === 'true';
}

async function saveConfig() {
  if (!draftCfg) return;
  syncGen++;
  collectFormIntoDraft();
  const payload = JSON.parse(JSON.stringify(draftCfg));
  delete payload.mode;
  const res = await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (data.ok) {
    clearDirty();
    syncGen++;
    draftCfg = data.config;
    lastSyncedCfgJson = JSON.stringify(data.config);
    renderSlotsAndRotations();
    renderParamsForm();
    showToast('配置已保存并热生效');
  }
}

async function doAction(action, extra = {}) {
  if (document.activeElement && typeof document.activeElement.blur === 'function') {
    document.activeElement.blur();
  }
  syncGen++;
  const res = await fetch('/api/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, ...extra }),
  });
  const data = await res.json();
  syncGen++;
  if (action === 'select_preset') clearDirty();
  if (action === 'reset_portraits' || action === 'select_preset') {
    thumbs = {};
    updateAvatarElementsOnly();
  }
  await pollState(true);
  if (data.ok) showToast('操作成功');
}

async function shutdownAssist() {
  try {
    await fetch('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'shutdown' }),
    });
  } catch (e) {}
  document.getElementById('connDot').className = 'dot off';
  showToast('助手已安全关闭');
}

async function triggerCheckUpdate() {
  const btn = document.getElementById('checkUpdBtn');
  if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
  await fetch('/api/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'check_update' }),
  });
  await pollState(true);
}

async function ignoreUpdate() {
  const ver = state && state.update_info ? (state.update_info.latest_version || '') : '';
  await fetch('/api/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'ignore_update', version: ver }),
  });
  await pollState(true);
  showToast('已跳过版本 ' + ver);
}

async function startSelfUpdate() {
  const btn = document.getElementById('autoUpdBtn');
  if (btn) { btn.disabled = true; btn.textContent = '准备下载...'; }
  await fetch('/api/action', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'start_update' }),
  });
  await pollState(true);
}

function exportConfigFile() {
  if (!draftCfg) return;
  collectFormIntoDraft();
  const blob = new Blob([JSON.stringify(draftCfg, null, 2)], { type: 'application/json;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'config.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  showToast('已导出 config.json');
}

async function importConfigFile(inputEl) {
  const file = inputEl && inputEl.files && inputEl.files[0];
  if (!file) return;
  try {
    const txt = await file.text();
    const parsed = JSON.parse(txt);
    if (!parsed || typeof parsed !== 'object' || !Array.isArray(parsed.presets)) {
      showToast('无效的 config.json（缺少 presets）');
      return;
    }
    syncGen++;
    const importPayload = JSON.parse(JSON.stringify(parsed));
    delete importPayload.mode;
    const res = await fetch('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(importPayload),
    });
    const data = await res.json();
    if (data.ok) {
      clearDirty();
      syncGen++;
      draftCfg = data.config;
      lastSyncedCfgJson = JSON.stringify(data.config);
      renderSlotsAndRotations();
      renderParamsForm();
      showToast('已导入配置并热生效');
    }
  } catch (e) {
    showToast('导入失败：JSON 格式错误');
  } finally {
    inputEl.value = '';
  }
}

function onSelectPreset(id) {
  doAction('select_preset', { preset_id: id });
}

function newPreset() {
  const id = 'preset_' + Date.now();
  draftCfg.presets.push({
    id,
    name: '新配队',
    slots: {
      '1': { name: '1号位', stages: ['B1'] },
      '2': { name: '2号位', stages: ['B2'] },
      '3': { name: '3号位', stages: ['B3'] },
      '4': { name: '4号位', stages: ['B3'] },
      '5': { name: '5号位', stages: [] },
    },
    rotations: { B1: [1], B2: [2], B3: [3, 4] },
  });
  draftCfg.active_preset_id = id;
  markDirty();
  renderSlotsAndRotations();
}

function duplicatePreset() {
  const cur = getActivePreset();
  if (!cur) return;
  const copy = JSON.parse(JSON.stringify(cur));
  copy.id = 'preset_' + Date.now();
  copy.name = cur.name + ' 副本';
  draftCfg.presets.push(copy);
  draftCfg.active_preset_id = copy.id;
  markDirty();
  renderSlotsAndRotations();
}

function deletePreset() {
  if (!draftCfg || draftCfg.presets.length <= 1) {
    showToast('至少保留一个配队预设');
    return;
  }
  const curId = draftCfg.active_preset_id;
  draftCfg.presets = draftCfg.presets.filter(p => p.id !== curId);
  draftCfg.active_preset_id = draftCfg.presets[0].id;
  markDirty();
  renderSlotsAndRotations();
}

function updateLiveUI(s) {
  const mb = document.getElementById('modeBtn');
  if (s.mode === 'auto') {
    mb.textContent = '模式: 自动释放';
    mb.className = 'btn-auto';
  } else {
    mb.textContent = '模式: 纯提醒';
    mb.className = 'btn-remind';
  }
  document.getElementById('roundPill').textContent = `第 ${s.round_num} 轮`;
  document.getElementById('lastActionTxt').textContent = s.last_action_text || '';

  const pills = document.getElementById('livePills');
  const cardsTxt = (s.live_cards || []).map(c => `[${c.key}] ${c.matched_name}${c.on_cd ? '(CD)' : ''}`).join('  ') || '无弹窗';
  const ws = s.window_status || {};
  let winTxt = '未检测到';
  if (ws.found && Array.isArray(ws.rect) && ws.rect.length === 4) {
    winTxt = `已连接 (${ws.rect[2]}x${ws.rect[3]})`;
    if (ws.occluded) winTxt += ' (头像区被遮挡)';
  }
  let portraitTxt = '学习中';
  if (s.portraits_ready && s.portraits_verified) {
    portraitTxt = '5/5 已校验';
  } else if (s.portraits_ready) {
    portraitTxt = '5/5 兜底(待血条校验)';
  }
  const backendPill = ws.backend ? `<span class="pill">截屏: ${ws.backend} (${ws.vis_ms ?? 0}ms)</span>` : '';
  pills.innerHTML = `
    <span class="pill">游戏窗口: ${winTxt}</span>
    ${backendPill}
    <span class="pill">战斗: ${s.in_combat ? '局内' : (s.paused_preserve ? `暂停/暂离(保留第${s.round_num}轮)` : '待机')}</span>
    <span class="pill">阶段: ${s.stage}</span>
    <span class="pill">头像识别: ${portraitTxt}</span>
    <span class="pill">弹窗槽位: ${cardsTxt}</span>
  `;

  const lb = document.getElementById('logBox');
  lb.innerHTML = (s.event_log || []).map(e => `<div class="log-item"><span class="log-time">${e.time}</span><span>${e.text}</span></div>`).join('');

  // Update release banner & check button state
  const u = s.update_info || {};
  const vt = document.getElementById('verTag');
  if (vt && u.current_version) vt.textContent = u.current_version;
  const cbtn = document.getElementById('checkUpdBtn');
  if (cbtn) {
    cbtn.disabled = Boolean(u.checking);
    cbtn.textContent = u.checking ? '检查中…' : '检查更新';
  }
  if (prevCheckingUpd && !u.checking) {
    if (u.error) {
      showToast('检查更新失败：' + u.error);
    } else if (u.has_update) {
      showToast('发现新版本 ' + u.latest_version);
    } else if (u.checked) {
      showToast('当前已是最新版本 ' + (u.latest_version || u.current_version || ''));
    }
  }
  prevCheckingUpd = Boolean(u.checking);

  const banner = document.getElementById('updateBanner');
  if (banner) {
    const showBanner = Boolean(u.has_update && u.latest_version && u.latest_version !== u.ignored_version);
    banner.style.display = showBanner ? 'flex' : 'none';
    if (showBanner) {
      document.getElementById('updTitle').textContent = `发现新版本 ${u.latest_version}（当前 ${u.current_version || ''}）`;
      document.getElementById('updNotes').textContent = u.notes || '点击右侧一键更新，或前往 GitHub Releases 手动下载新版。';
      const linkEl = document.getElementById('updLink');
      linkEl.href = u.release_url || 'https://github.com/sleep-with-stars/nikke-burst-assist/releases/latest';
      const autoBtn = document.getElementById('autoUpdBtn');
      const ignBtn = document.getElementById('ignoreUpdBtn');
      const errEl = document.getElementById('updErr');
      const canAuto = Boolean(u.can_self_update && u.download_url);
      if (autoBtn) {
        autoBtn.style.display = canAuto ? 'inline-block' : 'none';
        autoBtn.disabled = Boolean(u.updating);
        autoBtn.textContent = u.updating ? (u.update_stage || `更新中 ${u.update_progress || 0}%`) : '一键更新并重启';
      }
      if (linkEl) {
        linkEl.textContent = canAuto ? '手动下载' : '前往下载新版';
        linkEl.className = canAuto ? '' : 'btn-primary';
        linkEl.style.cssText = canAuto
          ? 'text-decoration:none;padding:6px 12px;border-radius:8px;font-size:13px;background:var(--card2);border:1px solid var(--border);color:var(--text)'
          : 'text-decoration:none;padding:6px 12px;border-radius:8px;font-size:13px';
      }
      if (ignBtn) ignBtn.disabled = Boolean(u.updating);
      if (errEl) {
        if (u.update_error) {
          errEl.style.display = 'block';
          errEl.textContent = '自动更新失败：' + u.update_error + '（可点右侧手动下载）';
        } else {
          errEl.style.display = 'none';
        }
      }
    }
  }

  // Update avatar previews unconditionally without disturbing dirty form inputs
  const newThumbs = s.thumbnails || {};
  if (JSON.stringify(newThumbs) !== JSON.stringify(thumbs)) {
    thumbs = newThumbs;
    updateAvatarElementsOnly();
  }
}

async function pollState(forceSync = false) {
  const myGen = syncGen;
  try {
    const res = await fetch('/api/state');
    state = await res.json();
    if (state.panel_version && state.panel_version !== CLIENT_PANEL_VERSION && !dirty) {
      location.reload();
      return;
    }
    document.getElementById('connDot').className = 'dot';
    const incomingJson = JSON.stringify(state.config);
    if (myGen === syncGen && (!draftCfg || (!dirty && (forceSync || incomingJson !== lastSyncedCfgJson)))) {
      lastSyncedCfgJson = incomingJson;
      draftCfg = JSON.parse(incomingJson);
      thumbs = state.thumbnails || {};
      renderSlotsAndRotations();
      renderParamsForm();
    } else if (draftCfg && state.mode) {
      draftCfg.mode = state.mode;
    }
    updateLiveUI(state);
  } catch (err) {
    document.getElementById('connDot').className = 'dot off';
  }
}

pollState(true);
setInterval(() => pollState(false), 700);
</script>
</body>
</html>
"""


def save_config_atomic(cfg_path: Path, cfg: Dict[str, Any]):
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, cfg_path)


def render_panel_html() -> str:
    return PANEL_HTML


class WebPanelServer:
    """Local 127.0.0.1 HTTP configuration and live status server."""

    def __init__(
        self,
        engine,
        cfg_path: Path,
        port: int = 18642,
        reset_portraits_cb: Optional[Callable[[], None]] = None,
        shutdown_cb: Optional[Callable[[], None]] = None,
        check_update_cb: Optional[Callable[[], None]] = None,
        ignore_update_cb: Optional[Callable[[str], None]] = None,
        start_update_cb: Optional[Callable[[], None]] = None,
    ):
        self.engine = engine
        self.cfg_path = cfg_path
        self.reset_portraits_cb = reset_portraits_cb
        self.shutdown_cb = shutdown_cb
        self.check_update_cb = check_update_cb
        self.ignore_update_cb = ignore_update_cb
        self.start_update_cb = start_update_cb
        self.server, self.port = self._bind_server(port)
        self._thread: Optional[threading.Thread] = None

    def _bind_server(self, start_port: int) -> Tuple[ThreadingHTTPServer, int]:
        handler_cls = self._make_handler()
        if start_port == 0:
            srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            return srv, int(srv.server_address[1])

        last_exc: Optional[Exception] = None
        for offset in range(11):
            p = start_port + offset
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", p), handler_cls)
                return srv, int(srv.server_address[1])
            except OSError as exc:
                last_exc = exc
        raise last_exc or RuntimeError("Failed to bind WebPanelServer port")

    def _make_handler(self):
        panel_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_bytes(self, code: int, body: bytes, content_type: str):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, code: int, obj: Any):
                self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

            def _read_json(self) -> Dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                return json.loads(raw.decode("utf-8"))

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path == "/":
                    self._send_bytes(200, render_panel_html().encode("utf-8"), "text/html; charset=utf-8")
                elif path == "/api/state":
                    snap = panel_ref.engine.get_snapshot()
                    snap["panel_version"] = PANEL_VERSION
                    self._send_json(200, snap)
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                path = self.path.split("?", 1)[0]
                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/config":
                    updated = panel_ref.engine.apply_config(data, allow_mode_change=False)
                    save_config_atomic(panel_ref.cfg_path, updated)
                    if panel_ref.reset_portraits_cb and panel_ref.engine.consume_portrait_reset():
                        panel_ref.reset_portraits_cb()
                    self._send_json(200, {"ok": True, "config": updated})
                    return

                if path == "/api/action":
                    act = str(data.get("action", ""))
                    if act == "toggle_mode":
                        panel_ref.engine.toggle_mode(source="面板")
                        save_config_atomic(panel_ref.cfg_path, panel_ref.engine.get_snapshot()["config"])
                    elif act == "set_mode":
                        panel_ref.engine.set_mode(str(data.get("mode", "remind")), source="面板")
                        save_config_atomic(panel_ref.cfg_path, panel_ref.engine.get_snapshot()["config"])
                    elif act == "next_round":
                        panel_ref.engine.adjust_round(1)
                    elif act == "prev_round":
                        panel_ref.engine.adjust_round(-1)
                    elif act == "reset_round":
                        panel_ref.engine.reset_round()
                    elif act == "select_preset":
                        panel_ref.engine.select_preset(str(data.get("preset_id", "")))
                        save_config_atomic(panel_ref.cfg_path, panel_ref.engine.get_snapshot()["config"])
                        panel_ref.engine.request_portrait_reset()
                    elif act == "reset_portraits":
                        panel_ref.engine.request_portrait_reset()
                    elif act == "shutdown":
                        if panel_ref.shutdown_cb is not None:
                            panel_ref.shutdown_cb()
                    elif act == "check_update":
                        if panel_ref.check_update_cb is not None:
                            panel_ref.check_update_cb()
                    elif act == "ignore_update":
                        if panel_ref.ignore_update_cb is not None:
                            panel_ref.ignore_update_cb(str(data.get("version", "")))
                    elif act == "start_update":
                        if panel_ref.start_update_cb is not None:
                            panel_ref.start_update_cb()
                    else:
                        self._send_json(400, {"ok": False, "error": f"unknown action: {act}"})
                        return
                    self._send_json(200, {"ok": True})
                    return

                self._send_json(404, {"ok": False, "error": "not found"})

        return Handler

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self):
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
