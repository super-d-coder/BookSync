/* 前端共用工具。没有构建、没有框架 —— 改完刷新就生效。
   只依赖后端 /api/v1。 */

const API = '/api/v1';

async function api(path, opts = {}) {
  const r = await fetch(API + path, opts);
  const ct = r.headers.get('content-type') || '';
  const body = ct.includes('json') ? await r.json().catch(() => null) : null;
  if (!r.ok) {
    const msg = (body && (body.detail || body.message)) || `${r.status} ${r.statusText}`;
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
  }
  return body;
}

/* 2026-10-29T01:04:10 -> 10-29 01:04 */
function fmtTime(iso) {
  if (!iso) return '';
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : iso;
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

let _toastTimer = null;
function toast(msg, ms = 2400) {
  let t = document.getElementById('toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    t.className = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add('on');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.classList.remove('on'), ms);
}

/* 状态 -> {文字, 样式} */
function statusOf(item) {
  if (item.status === 'done') {
    return item.reviewed
      ? { text: '已处理', cls: 'ok' }
      : { text: '未处理', cls: 'warn' };
  }
  if (item.status === 'queued') return { text: '待识别', cls: 'idle' };
  if (item.status === 'running') return { text: '识别中', cls: 'idle' };
  if (item.status === 'rejected') return { text: '已打回', cls: 'bad' };
  if (item.status === 'failed') return { text: '失败', cls: 'bad' };
  if (item.status === 'superseded') return { text: '已被重拍', cls: 'idle' };
  return { text: item.status, cls: 'idle' };
}

/* 「48 段 · 24 本 · 2 本不全」——三段含义不同，不能混成"几本" */
function booksSummary(item) {
  if (item.status !== 'done') return '—';
  const bad = item.n_with_call_no - item.n_complete;
  const parts = [`${item.n_with_call_no} 本`];
  if (bad > 0) parts.push(`<span style="color:var(--warn)">${bad} 本不全</span>`);
  const frag = item.n_readings - item.n_with_call_no;
  if (frag > 0) parts.push(`<span style="color:var(--text-3)">${frag} 段碎片</span>`);
  return parts.join(' · ');
}
