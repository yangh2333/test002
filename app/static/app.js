'use strict';

const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));

const STATUS = {
  queued: { text: '排队中', cls: 'running' },
  preparing: { text: '预处理', cls: 'running' },
  transcribing: { text: '转写中', cls: 'running' },
  summarizing: { text: '生成纪要', cls: 'running' },
  done: { text: '已完成', cls: 'done' },
  failed: { text: '失败', cls: 'failed' },
  canceled: { text: '已取消', cls: 'canceled' },
};
const RUNNING = ['queued', 'preparing', 'transcribing', 'summarizing'];

const state = {
  jobs: [],
  jobSig: '',
  current: null,
  config: null,
  presets: { asr: [], llm: [] },
  view: 'empty',
  showTs: true,
  editing: false,
  pendingFile: null,
  pendingPath: '',
  busy: false,
};

/* ---------------- 基础工具 ---------------- */
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('application/json') ? await res.json().catch(() => null) : await res.text();
  if (!res.ok) {
    const msg = (data && data.detail) || (typeof data === 'string' && data) || ('请求失败 ' + res.status);
    throw new Error(msg);
  }
  return data;
}

let toastTimer = null;
function toast(msg, isError) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'toast show' + (isError ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, isError ? 4200 : 2600);
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtHMS(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function fmtDuration(sec) {
  sec = Math.round(Number(sec) || 0);
  if (!sec) return '—';
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return `${h} 小时 ${m} 分`;
  if (m) return `${m} 分 ${s} 秒`;
  return `${s} 秒`;
}

function fmtSize(bytes) {
  const n = Number(bytes) || 0;
  if (!n) return '';
  if (n > 1024 * 1024 * 1024) return (n / 1024 / 1024 / 1024).toFixed(2) + ' GB';
  if (n > 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
  return Math.max(1, Math.round(n / 1024)) + ' KB';
}

function elapsedText(job) {
  if (!job || !job.started_at) return '';
  const start = new Date(job.started_at).getTime();
  if (isNaN(start)) return '';
  const end = job.finished_at ? new Date(job.finished_at).getTime() : Date.now();
  const sec = Math.max(0, Math.round((end - start) / 1000));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const txt = h ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
                : `${m}:${String(s).padStart(2, '0')}`;
  return (job.finished_at ? '耗时 ' : '已用时 ') + txt;
}

function baseName(p) {
  if (!p) return '';
  return String(p).split(/[\\/]/).pop();
}

function showView(name) {
  state.view = name;
  const map = { empty: 'viewEmpty', new: 'viewNew', job: 'viewJob', settings: 'viewSettings' };
  Object.keys(map).forEach(k => $('#' + map[k]).classList.toggle('hidden', k !== name));
  $('#main').scrollTop = 0;
}

/* ---------------- 任务列表 ---------------- */
function renderJobList() {
  const box = $('#jobList');
  $('#jobCount').textContent = state.jobs.length;
  if (!state.jobs.length) {
    box.innerHTML = '<div style="padding:14px 8px;font-size:12.5px;color:var(--faint)">还没有任务记录</div>';
    return;
  }
  box.innerHTML = state.jobs.map(j => {
    const st = STATUS[j.status] || STATUS.queued;
    const dotCls = RUNNING.includes(j.status) ? 'running' : st.cls;
    const active = state.current && state.current.id === j.id ? ' active' : '';
    const sub = [fmtDuration(j.duration), (j.created_at || '').slice(5, 16).replace('T', ' ')].filter(Boolean).join(' · ');
    return `<button class="job-item${active}" data-id="${j.id}">
      <div class="job-item-top"><span class="dot ${dotCls}"></span>
        <span class="job-item-title">${esc(j.title)}</span></div>
      <div class="job-item-sub">${esc(sub)}</div>
    </button>`;
  }).join('');
  $$('.job-item', box).forEach(el => {
    el.addEventListener('click', () => openJob(el.dataset.id));
  });
}

function updateActiveJobItem() {
  $$('.job-item').forEach(el => {
    el.classList.toggle('active', !!state.current && el.dataset.id === state.current.id);
  });
}

/* ---------------- 任务详情 ---------------- */
async function openJob(id) {
  try {
    const job = await api('/api/jobs/' + id);
    state.current = job;
    state.editing = false;
    showView('job');
    renderJob();
    updateActiveJobItem();
    localStorage.setItem('huiji.current', job.id);
  } catch (e) {
    toast(e.message, true);
  }
}

function renderJob() {
  const job = state.current;
  if (!job) return;
  const st = STATUS[job.status] || STATUS.queued;

  document.title = (job.title || '任务') + ' · 录音纪要助手';
  $('#jobTitle').textContent = job.title || '未命名录音';

  const metaParts = [];
  if (job.duration) metaParts.push('时长 ' + fmtDuration(job.duration));
  if (job.recorded_at) metaParts.push('录音时间 ' + job.recorded_at);
  if (job.chunks_total) metaParts.push(job.chunks_total + ' 个分片');
  if (job.word_count) metaParts.push(job.word_count + ' 字');
  $('#jobMeta').innerHTML = metaParts.map(p => `<span>${esc(p)}</span>`).join('');

  renderStatus(job);

  $('#btnDelete').hidden = false;
  $('#btnRetry').hidden = !(job.status === 'failed' || job.status === 'canceled');
  $('#btnCancel').hidden = !RUNNING.includes(job.status);

  renderSummary(job);
  renderTranscript(job);
}

function renderStatus(job) {
  const st = STATUS[job.status] || STATUS.queued;
  const badge = $('#statusBadge');
  badge.textContent = st.text;
  badge.className = 'badge ' + (job.status === 'done' ? 'done' : job.status === 'failed' ? 'failed' : st.cls);
  $('#stageText').textContent = job.stage || '';
  const pct = Math.round(job.progress || 0);
  $('#pctText').textContent = (job.status === 'done' ? 100 : pct) + '%';
  $('#progressBar').style.width = (job.status === 'done' ? 100 : pct) + '%';

  const parts = [];
  if (job.chunks_total) parts.push(`分片 ${job.chunks_done || 0}/${job.chunks_total}`);
  if (job.size) parts.push(fmtSize(job.size));
  $('#chunkText').textContent = parts.join(' · ');
  $('#elapsedText').textContent = elapsedText(job);

  const err = $('#jobError');
  err.hidden = !job.error;
  err.textContent = job.error || '';

  const warn = $('#jobWarn');
  warn.hidden = !job.summary_error;
  warn.textContent = job.summary_error || '';
}

function renderSummary(job) {
  const body = $('#summaryBody');
  const hint = $('#summaryHint');
  const btn = $('#btnSummary');
  const running = RUNNING.includes(job.status);
  const hasText = !!(job.transcript || (job.segments || []).length);

  btn.disabled = running || !hasText;
  btn.textContent = job.summary ? '重新生成' : '生成纪要';

  if (job.summary) {
    body.className = 'markdown';
    body.innerHTML = mdToHtml(job.summary);
    hint.textContent = '由大模型根据转写文本生成，请核对关键数字与人名';
    $('#btnCopySummary').hidden = false;
  } else if (job.summary_error) {
    body.className = '';
    body.innerHTML = `<div class="placeholder"><b>纪要尚未生成</b>${esc(job.summary_error)}</div>`;
    hint.textContent = '';
    $('#btnCopySummary').hidden = true;
  } else if (running) {
    body.className = '';
    body.innerHTML = `<div class="placeholder"><b>正在处理中</b>${esc(job.stage || '请稍候')}，转写完成后会自动生成纪要</div>`;
    hint.textContent = '';
    $('#btnCopySummary').hidden = true;
  } else {
    body.className = '';
    body.innerHTML = `<div class="placeholder"><b>还没有会议纪要</b>可点击右上方「生成纪要」，或先在「转写文本」中校对内容</div>`;
    hint.textContent = '';
    $('#btnCopySummary').hidden = true;
  }
}

function renderTranscript(job) {
  const body = $('#transcriptBody');
  const editWrap = $('#transcriptEdit');
  const stats = $('#transcriptStats');
  const segs = job.segments || [];
  const text = job.transcript || '';
  const words = text.replace(/\s/g, '').length;

  stats.textContent = text
    ? `${words} 字 · ${segs.length} 段${job.edited ? ' · 已人工修改' : ''}`
    : '暂无转写文本';

  body.hidden = state.editing;
  editWrap.hidden = !state.editing;
  $('#btnEdit').disabled = !text;
  $('#chkTs').disabled = !segs.length || !!job.edited;
  $('#chkTs').checked = state.showTs;
  $('#chkTs').closest('label').style.opacity = (!segs.length || job.edited) ? .45 : 1;

  if (state.editing) {
    $('#editArea').value = text;
    $('#editArea').style.height = '52vh';
    return;
  }

  if (!text) {
    body.innerHTML = `<div class="placeholder"><b>暂无转写文本</b>${job.status === 'failed' ? '任务失败，可查看上方错误信息后重试' : '任务完成后会在这里显示'}</div>`;
    return;
  }
  if (state.showTs && segs.length && !job.edited) {
    body.innerHTML = segs.map(s =>
      `<div class="ts-line"><span class="ts">${fmtHMS(s.start)}</span><span class="ts-text">${esc(s.text)}</span></div>`
    ).join('');
  } else {
    body.innerHTML = `<div class="plain-text">${esc(text)}</div>`;
  }
}

/* ---------------- 轮询 ---------------- */
let ticking = false;
async function tick() {
  if (ticking || document.hidden) return;
  ticking = true;
  try {
    const data = await api('/api/jobs');
    const sig = JSON.stringify(data.jobs.map(j => [j.id, j.status, j.progress, j.title, j.stage]));
    if (sig !== state.jobSig) {
      state.jobSig = sig;
      state.jobs = data.jobs;
      renderJobList();
    }
    const cur = state.current;
    if (cur && RUNNING.includes(cur.status)) {
      const light = await api(`/api/jobs/${cur.id}?light=1`);
      const changed = light.status !== cur.status;
      Object.assign(cur, light);
      if (changed) {
        if (state.editing) {
          renderStatus(cur);
        } else {
          const full = await api('/api/jobs/' + cur.id);
          if (state.current && state.current.id === full.id) {
            state.current = full;
            renderJob();
          }
        }
      } else {
        renderStatus(cur);
      }
    }
  } catch (e) {
    /* 忽略轮询错误 */
  } finally {
    ticking = false;
  }
}

/* ---------------- 新建任务 ---------------- */
function setChosenPath(path) {
  state.pendingFile = null;
  state.pendingPath = path || '';
  $('#inputPath').value = state.pendingPath;
  $('#fileInput').value = '';
  if (!state.pendingPath) {
    $('#chosenCard').hidden = true;
    return;
  }
  $('#chosenName').textContent = baseName(state.pendingPath);
  $('#chosenMeta').textContent = '本机文件 · ' + state.pendingPath;
  $('#chosenCard').hidden = false;
}

function setChosenFile(file) {
  state.pendingFile = file;
  state.pendingPath = '';
  $('#inputPath').value = '';
  $('#chosenName').textContent = file.name;
  $('#chosenMeta').textContent = `浏览器上传 · ${fmtSize(file.size)}`;
  $('#chosenCard').hidden = false;
}

function clearChosen() {
  state.pendingFile = null;
  state.pendingPath = '';
  $('#inputPath').value = '';
  $('#fileInput').value = '';
  $('#chosenCard').hidden = true;
}

async function pickLocalFile() {
  try {
    const res = await api('/api/pick-file', { method: 'POST' });
    if (res.path) setChosenPath(res.path);
  } catch (e) {
    toast('无法打开文件选择框，请直接粘贴文件路径', true);
  }
}

function uploadJob(file, fields) {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('title', fields.title || '');
    fd.append('language', fields.language || 'zh');
    fd.append('chunk_seconds', fields.chunk_seconds || '600');
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/jobs');
    const wrap = $('#uploadWrap');
    wrap.hidden = false;
    xhr.upload.onprogress = e => {
      if (!e.lengthComputable) return;
      const p = Math.round(e.loaded / e.total * 100);
      $('#uploadBar').style.width = p + '%';
      $('#uploadText').textContent = `上传中 ${p}%（${fmtSize(e.loaded)} / ${fmtSize(e.total)}）`;
    };
    xhr.onload = () => {
      wrap.hidden = true;
      $('#uploadBar').style.width = '0%';
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error((data && data.detail) || '上传失败 ' + xhr.status));
    };
    xhr.onerror = () => {
      wrap.hidden = true;
      reject(new Error('上传失败，请检查服务是否在运行'));
    };
    $('#uploadText').textContent = '上传中…';
    xhr.send(fd);
  });
}

async function startJob() {
  if (state.busy) return;
  if (!state.config || !state.config.asr.has_key) {
    toast('请先在「设置」中填写语音识别 API Key', true);
    showSettings();
    return;
  }
  const title = $('#inputTitle').value.trim();
  const language = $('#inputLang').value;
  const chunk = $('#inputChunk').value;
  const path = $('#inputPath').value.trim() || state.pendingPath;

  if (!state.pendingFile && !path) {
    toast('请先选择音频文件，或粘贴文件路径', true);
    return;
  }

  state.busy = true;
  $('#btnStart').disabled = true;
  try {
    let job;
    if (state.pendingFile) {
      const res = await uploadJob(state.pendingFile, { title, language, chunk_seconds: chunk });
      job = res.job;
    } else {
      const fd = new FormData();
      fd.append('path', path);
      fd.append('title', title);
      fd.append('language', language);
      fd.append('chunk_seconds', chunk);
      const res = await api('/api/jobs', { method: 'POST', body: fd });
      job = res.job;
    }
    clearChosen();
    $('#inputTitle').value = '';
    toast('任务已创建，开始处理');
    await refreshJobs();
    await openJob(job.id);
  } catch (e) {
    toast(e.message, true);
  } finally {
    state.busy = false;
    $('#btnStart').disabled = false;
  }
}

async function refreshJobs() {
  const data = await api('/api/jobs');
  state.jobs = data.jobs;
  state.jobSig = JSON.stringify(data.jobs.map(j => [j.id, j.status, j.progress, j.title, j.stage]));
  renderJobList();
}

/* ---------------- 设置 ---------------- */
function fillPresetSelect(sel, presets, current) {
  sel.innerHTML = presets.map(p => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join('');
  const wire = current.wire_api || 'chat';
  const match = presets.find(p => p.base_url === current.base_url && p.model === current.model
    && (!p.wire_api || p.wire_api === wire));
  sel.value = match ? match.name : (presets[presets.length - 1] || {}).name;
}

function loadConfigIntoForm() {
  if (!state.config) return;
  const asr = state.config.asr, llm = state.config.llm;
  fillPresetSelect($('#asrPreset'), state.presets.asr, asr);
  fillPresetSelect($('#llmPreset'), state.presets.llm, llm);

  $('#asrBase').value = asr.base_url || '';
  $('#asrModel').value = asr.model || '';
  $('#asrLang').value = asr.language || 'zh';
  $('#asrConcurrency').value = asr.concurrency || 3;
  $('#asrChunk').value = asr.chunk_seconds || 600;
  $('#asrKey').value = '';
  $('#asrKey').placeholder = asr.has_key ? '已保存，留空表示不修改' : 'sk-...';
  $('#asrKeyState').textContent = asr.has_key ? '已保存' : '未设置';

  $('#llmBase').value = llm.base_url || '';
  $('#llmModel').value = llm.model || '';
  $('#llmWire').value = llm.wire_api || 'chat';
  $('#llmTemp').value = llm.temperature != null ? llm.temperature : 0.3;
  $('#llmWindow').value = llm.window_chars || 6000;
  $('#llmConcurrency').value = llm.concurrency || 2;
  $('#llmKey').value = '';
  $('#llmKey').placeholder = llm.has_key ? '已保存，留空表示不修改' : 'sk-...';
  $('#llmKeyState').textContent = llm.has_key ? '已保存' : '未设置';
}

function bindPreset(selId, baseId, modelId, wireId) {
  $('#' + selId).addEventListener('change', () => {
    const preset = state.presets[selId === 'asrPreset' ? 'asr' : 'llm']
      .find(p => p.name === $('#' + selId).value);
    if (!preset) return;
    if (preset.base_url) {
      $('#' + baseId).value = preset.base_url;
      $('#' + modelId).value = preset.model;
    } else if (preset.model) {
      $('#' + modelId).value = preset.model;
    }
    if (wireId && preset.wire_api) $('#' + wireId).value = preset.wire_api;
  });
}

async function saveConfig(silent) {
  const body = {
    asr: {
      base_url: $('#asrBase').value.trim(),
      model: $('#asrModel').value.trim(),
      language: $('#asrLang').value,
      concurrency: Number($('#asrConcurrency').value) || 3,
      chunk_seconds: Number($('#asrChunk').value) || 600,
    },
    llm: {
      base_url: $('#llmBase').value.trim(),
      model: $('#llmModel').value.trim(),
      wire_api: $('#llmWire').value,
      temperature: Number($('#llmTemp').value) || 0.3,
      window_chars: Number($('#llmWindow').value) || 6000,
      concurrency: Number($('#llmConcurrency').value) || 2,
    },
  };
  const asrKey = $('#asrKey').value.trim();
  if (asrKey) body.asr.api_key = asrKey;
  const llmKey = $('#llmKey').value.trim();
  if (llmKey) body.llm.api_key = llmKey;

  const res = await api('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  state.config = res.config;
  state.presets = res.presets;
  loadConfigIntoForm();
  if (!silent) toast('设置已保存');
}

async function clearKey(section) {
  if (!confirm('确定清除已保存的 API Key 吗？')) return;
  const res = await api('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ [section]: { clear_key: true } }),
  });
  state.config = res.config;
  state.presets = res.presets;
  loadConfigIntoForm();
  toast('已清除');
}

function showSettings() {
  showView('settings');
  loadConfigIntoForm();
}

/* ---------------- Markdown ---------------- */
function inlineMd(s) {
  let t = esc(s);
  t = t.replace(/`([^`]+)`/g, '<code>$1</code>');
  t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/(^|[^*\\])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  t = t.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return t;
}

function splitRow(line) {
  return line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(s => s.trim());
}

function mdToHtml(md) {
  const lines = String(md || '').replace(/\r/g, '').split('\n');
  const out = [];
  let i = 0;
  let list = null;

  const flushList = () => {
    if (!list) return;
    out.push(`<${list.type}>${list.items.map(x => `<li>${inlineMd(x)}</li>`).join('')}</${list.type}>`);
    list = null;
  };

  while (i < lines.length) {
    const line = lines[i];

    if (/^\s*$/.test(line)) { flushList(); i++; continue; }

    if (/^\s*```/.test(line)) {
      flushList();
      const buf = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++;
      out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`);
      continue;
    }

    if (/^\s*\|/.test(line) && /^[\s:|-]*-{2,}[\s:|-]*$/.test((lines[i + 1] || '').trim())) {
      flushList();
      const head = splitRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) { rows.push(splitRow(lines[i])); i++; }
      out.push('<div class="tbl"><table><thead><tr>' +
        head.map(h => `<th>${inlineMd(h)}</th>`).join('') + '</tr></thead><tbody>' +
        rows.map(r => '<tr>' + r.map(c => `<td>${inlineMd(c)}</td>`).join('') + '</tr>').join('') +
        '</tbody></table></div>');
      continue;
    }

    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (h) { flushList(); const lv = Math.min(h[1].length, 4); out.push(`<h${lv}>${inlineMd(h[2])}</h${lv}>`); i++; continue; }

    if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) { flushList(); out.push('<hr>'); i++; continue; }

    if (/^\s*>\s?/.test(line)) {
      flushList();
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ''));
        i++;
      }
      out.push(`<blockquote>${buf.map(inlineMd).join('<br>')}</blockquote>`);
      continue;
    }

    const li = /^\s*([-*+]|\d+\.)\s+(.*)$/.exec(line);
    if (li) {
      const type = /\d/.test(li[1]) ? 'ol' : 'ul';
      if (!list || list.type !== type) { flushList(); list = { type, items: [] }; }
      list.items.push(li[2]);
      i++;
      continue;
    }

    flushList();
    const para = [line];
    i++;
    while (i < lines.length && !/^\s*$/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i]) &&
           !/^\s*([-*+]|\d+\.)\s+/.test(lines[i]) && !/^\s*\|/.test(lines[i]) &&
           !/^\s*```/.test(lines[i]) && !/^\s*>\s?/.test(lines[i])) {
      para.push(lines[i]);
      i++;
    }
    out.push(`<p>${para.map(inlineMd).join('<br>')}</p>`);
  }
  flushList();
  return out.join('\n');
}

/* ---------------- 事件绑定 ---------------- */
function bindEvents() {
  $('#btnNew').addEventListener('click', () => { showView('new'); clearChosen(); });
  $('#btnEmptyNew').addEventListener('click', () => showView('new'));
  $('#btnEmptySettings').addEventListener('click', showSettings);
  $('#btnSettings').addEventListener('click', showSettings);
  $('#btnPickLocal').addEventListener('click', pickLocalFile);
  $('#btnPickUpload').addEventListener('click', () => $('#fileInput').click());
  $('#fileInput').addEventListener('change', e => {
    const f = e.target.files && e.target.files[0];
    if (f) setChosenFile(f);
  });
  $('#btnClearChosen').addEventListener('click', clearChosen);
  $('#btnStart').addEventListener('click', startJob);
  $('#inputPath').addEventListener('input', e => {
    state.pendingPath = e.target.value.trim();
    state.pendingFile = null;
    if (state.pendingPath) {
      $('#chosenName').textContent = baseName(state.pendingPath);
      $('#chosenMeta').textContent = '本机文件 · ' + state.pendingPath;
      $('#chosenCard').hidden = false;
    } else {
      $('#chosenCard').hidden = true;
    }
  });

  const dz = $('#dropzone');
  ['dragenter', 'dragover'].forEach(ev => dz.addEventListener(ev, e => {
    e.preventDefault(); dz.classList.add('over');
  }));
  ['dragleave', 'drop'].forEach(ev => dz.addEventListener(ev, e => {
    e.preventDefault(); dz.classList.remove('over');
  }));
  dz.addEventListener('drop', e => {
    const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (f) setChosenFile(f);
  });

  $$('.tab').forEach(t => t.addEventListener('click', () => {
    const tab = t.dataset.tab;
    $$('.tab').forEach(x => x.classList.toggle('active', x === t));
    $('#paneSummary').classList.toggle('hidden', tab !== 'summary');
    $('#paneTranscript').classList.toggle('hidden', tab !== 'transcript');
  }));

  $('#chkTs').addEventListener('change', e => {
    state.showTs = e.target.checked;
    if (state.current) renderTranscript(state.current);
  });

  $('#btnEdit').addEventListener('click', () => {
    state.editing = true;
    if (state.current) renderTranscript(state.current);
  });
  $('#btnCancelEdit').addEventListener('click', () => {
    state.editing = false;
    if (state.current) renderTranscript(state.current);
  });
  $('#btnSaveText').addEventListener('click', async () => {
    if (!state.current) return;
    try {
      await api(`/api/jobs/${state.current.id}/transcript`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: $('#editArea').value }),
      });
      state.editing = false;
      const job = await api('/api/jobs/' + state.current.id);
      state.current = job;
      renderJob();
      toast('文本已保存，可重新生成纪要');
    } catch (e) { toast(e.message, true); }
  });

  $('#btnSummary').addEventListener('click', async () => {
    if (!state.current) return;
    $('#btnSummary').disabled = true;
    try {
      await api(`/api/jobs/${state.current.id}/summarize`, { method: 'POST' });
      toast('已加入生成队列');
      const job = await api('/api/jobs/' + state.current.id);
      state.current = job;
      renderJob();
      await refreshJobs();
    } catch (e) {
      toast(e.message, true);
      $('#btnSummary').disabled = false;
    }
  });

  $('#btnRetry').addEventListener('click', async () => {
    if (!state.current) return;
    try {
      await api(`/api/jobs/${state.current.id}/retry`, { method: 'POST' });
      toast('已重新开始');
      await openJob(state.current.id);
      await refreshJobs();
    } catch (e) { toast(e.message, true); }
  });

  $('#btnCancel').addEventListener('click', async () => {
    if (!state.current) return;
    if (!confirm('确定取消当前任务吗？已转写的分片会被保留。')) return;
    try {
      await api(`/api/jobs/${state.current.id}/cancel`, { method: 'POST' });
      toast('已请求取消，等待当前分片结束');
    } catch (e) { toast(e.message, true); }
  });

  $('#btnDelete').addEventListener('click', async () => {
    if (!state.current) return;
    if (!confirm('删除任务会同时删除本机保存的转写文本与纪要，确定删除吗？')) return;
    try {
      await api('/api/jobs/' + state.current.id, { method: 'DELETE' });
      state.current = null;
      state.editing = false;
      localStorage.removeItem('huiji.current');
      await refreshJobs();
      document.title = '录音纪要助手';
      $('#jobTitle').textContent = '—';
      if (state.jobs.length) await openJob(state.jobs[0].id);
      else showView('empty');
      toast('已删除');
    } catch (e) { toast(e.message, true); }
  });

  $('#exportMenu').addEventListener('click', e => {
    const btn = e.target.closest('[data-export]');
    if (!btn || !state.current) return;
    window.location.href = `/api/jobs/${state.current.id}/export?format=${btn.dataset.export}`;
    $('#exportMenu').removeAttribute('open');
  });

  $('#btnCopySummary').addEventListener('click', () => copyText(state.current ? state.current.summary : ''));
  $('#btnCopyText').addEventListener('click', () => copyText(state.current ? state.current.transcript : ''));

  $('#btnSaveConfig').addEventListener('click', async () => {
    try { await saveConfig(); } catch (e) { toast(e.message, true); }
  });
  $('#asrKeyClear').addEventListener('click', () => clearKey('asr').catch(e => toast(e.message, true)));
  $('#llmKeyClear').addEventListener('click', () => clearKey('llm').catch(e => toast(e.message, true)));
  $('#btnOpenData').addEventListener('click', async () => {
    try { await api('/api/open-folder', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); }
    catch (e) { toast(e.message, true); }
  });
  $('#btnQuit').addEventListener('click', async () => {
    if (!confirm('退出后需要重新双击程序启动，确定退出吗？')) return;
    try {
      await api('/api/quit', { method: 'POST' });
      document.body.innerHTML = '<div style="display:flex;height:100vh;align-items:center;justify-content:center;font-size:15px;color:#6f7683">程序已退出，可以关闭此页面</div>';
    } catch (e) { toast(e.message, true); }
  });

  $$('[data-test]').forEach(btn => btn.addEventListener('click', async () => {
    const target = btn.dataset.test;
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = '测试中…';
    try {
      await saveConfig(true);
      const res = await api('/api/config/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target }),
      });
      toast(res.message, !res.ok);
    } catch (e) {
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }));

  bindPreset('asrPreset', 'asrBase', 'asrModel');
  bindPreset('llmPreset', 'llmBase', 'llmModel', 'llmWire');

  document.addEventListener('dragover', e => e.preventDefault());
  document.addEventListener('drop', e => e.preventDefault());
}

async function copyText(text) {
  if (!text) { toast('没有可复制的内容', true); return; }
  try {
    await navigator.clipboard.writeText(text);
    toast('已复制到剪贴板');
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
    toast('已复制到剪贴板');
  }
}

/* ---------------- 启动 ---------------- */
async function init() {
  bindEvents();
  try {
    const data = await api('/api/state');
    state.config = data.config;
    state.presets = data.presets;
    state.jobs = data.jobs;
    $('#verLabel').textContent = 'v' + data.version;
    $('#dataDirText').textContent = '数据目录：' + data.data_dir;
    renderJobList();
    loadConfigIntoForm();

    const lastId = localStorage.getItem('huiji.current');
    if (lastId && state.jobs.some(j => j.id === lastId)) {
      await openJob(lastId);
    } else if (state.jobs.length) {
      await openJob(state.jobs[0].id);
    } else if (!state.config.asr.has_key) {
      showSettings();
      toast('首次使用：请先填写语音识别与大模型的 API Key');
    } else {
      showView('empty');
    }
  } catch (e) {
    toast('无法连接本地服务：' + e.message, true);
  }
  setInterval(tick, 1400);
}

init();
