'use strict';
/* AutoGit 화면. 프레임워크 없이 순수 JS. 저장소 이름·커밋 메시지 같은 외부 입력은 반드시 html`` 템플릿으로만 출력한다(자동 이스케이프). */

/* ============================================================ 유틸 */
const $ = (sel, root = document) => root.querySelector(sel);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
class Raw { constructor(s) { this.s = s; } }
const raw = s => new Raw(s);
const val = v => v instanceof Raw ? v.s : Array.isArray(v) ? v.map(val).join('') : (v === false || v == null) ? '' : esc(v);
const html = (strs, ...vals) => new Raw(strs.reduce((o, s, i) => o + s + (i < vals.length ? val(vals[i]) : ''), ''));
/** 요소의 내용을 통째로 바꾼다(화면을 처음 만들 때). */
const setHtml = (el, r) => { el.innerHTML = r instanceof Raw ? r.s : esc(r); el.__html = undefined; };

/** 새 HTML 에 맞춰 기존 DOM 을 '바뀐 부분만' 고친다. innerHTML 로 통째로 교체하면 누르고 있던 버튼·스크롤 위치·텍스트 선택이
 *  사라지고, 마우스를 누른 사이에 갱신(확인 중에는 0.5초마다)이 오면 클릭이 유실된다. 같은 위치의 같은 노드는 그대로 둔다. */
function morph(oldParent, newParent) {
  const kids = Array.from(newParent.childNodes);
  kids.forEach((n, i) => {
    const o = oldParent.childNodes[i];
    if (!o) { oldParent.appendChild(n.cloneNode(true)); return; }
    if (o.nodeType !== n.nodeType || o.nodeName !== n.nodeName) { oldParent.replaceChild(n.cloneNode(true), o); return; }
    if (n.nodeType !== 1) { if (o.nodeValue !== n.nodeValue) o.nodeValue = n.nodeValue; return; }
    for (const a of Array.from(n.attributes)) if (o.getAttribute(a.name) !== a.value) o.setAttribute(a.name, a.value);
    for (const a of Array.from(o.attributes)) if (!n.hasAttribute(a.name)) o.removeAttribute(a.name);
    morph(o, n);
  });
  while (oldParent.childNodes.length > kids.length) oldParent.removeChild(oldParent.lastChild);
}
/** 반복 갱신용 setHtml. 내용이 같으면 아무것도 안 하고, 다르면 바뀐 부분만 고친다. 자식에 별도로 patchHtml 하는 요소에는 쓰지 말 것. */
function patchHtml(el, r) {
  const s = r instanceof Raw ? r.s : esc(r);
  if (el.__html === s) return;
  const t = document.createElement('template');
  t.innerHTML = s;
  morph(el, t.content);
  el.__html = s;
}

const ICONS = {
  down: '<path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 20h14"/>',
  up: '<path d="M12 20V9m0 0-4.5 4.5M12 9l4.5 4.5M5 4h14"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  branch: '<circle cx="6" cy="5.5" r="2.2"/><circle cx="6" cy="18.5" r="2.2"/><circle cx="18" cy="8.5" r="2.2"/><path d="M6 7.7v8.6M18 10.7c0 4.3-5.5 3.8-11 6.3"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13 7l4 4"/>',
  folder: '<path d="M3.5 7.5A1.5 1.5 0 0 1 5 6h4l2 2h8a1.5 1.5 0 0 1 1.5 1.5v8A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5z"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  sliders: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.2"/><circle cx="8" cy="17" r="2.2"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6"/>',
  more: '<circle cx="5" cy="12" r="1.3" fill="currentColor"/><circle cx="12" cy="12" r="1.3" fill="currentColor"/><circle cx="19" cy="12" r="1.3" fill="currentColor"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  ext: '<path d="M14 5h5v5M19 5l-8 8M18 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h4"/>',
  term: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 10l3 2-3 2M12.5 15H17"/>',
  code: '<path d="M8 8l-4 4 4 4M16 8l4 4-4 4M13.5 5l-3 14"/>',
  warn: '<path d="M12 4.5l9 15.5H3z"/><path d="M12 10v4.5M12 17.2v.3"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5M12 16v.4"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 7.8v.4"/>',
  undo: '<path d="M9 5L4 10l5 5"/><path d="M4 10h10a6 6 0 0 1 0 12h-4"/>',
  bell: '<path d="M6 16.5V11a6 6 0 1 1 12 0v5.5l1.5 2h-15z"/><path d="M10 21a2 2 0 0 0 4 0"/>',
  chevD: '<path d="M6 9.5l6 6 6-6"/>',
  chevR: '<path d="M9.5 6l6 6-6 6"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  sparkle: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM18.5 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z"/>',
  commit: '<circle cx="12" cy="12" r="3.6"/><path d="M3 12h5.4M15.6 12H21"/>',
  merge: '<circle cx="6" cy="5.5" r="2.2"/><circle cx="6" cy="18.5" r="2.2"/><circle cx="18" cy="12" r="2.2"/><path d="M6 7.7v8.6M6 9c0 3 3 3 9.8 3"/>',
  spinner: '<circle cx="12" cy="12" r="8" stroke="#DDE1E8" stroke-width="3"/><path d="M12 4a8 8 0 0 1 8 8" stroke="currentColor" stroke-width="3"/>',
  dot: '<circle cx="12" cy="12" r="4" fill="currentColor" stroke="none"/>',
};
const icon = (name, size = 18, cls = '') => raw(`<svg class="ic ${cls}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ''}</svg>`);

const hhmm = s => (s || '').slice(11, 16);
/** 서버가 준 시각(초 단위 epoch)을 사람이 읽는 형태로. 오늘이면 시:분:초, 아니면 월/일 시:분. */
function fmtWhen(sec) {
  if (!sec) return '';
  const d = new Date(sec * 1000), now = new Date(), p = n => String(n).padStart(2, '0');
  const time = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  return d.toDateString() === now.toDateString() ? time : `${d.getMonth() + 1}월 ${d.getDate()}일 ${time.slice(0, 5)}`;
}
/** '마지막 확인': 원격(GitHub)에서 정보를 성공적으로 가져온 점검 중 가장 최근 시각. 가져오기에 실패한 점검은 제외한다. */
const lastCheckedAt = rows => Math.max(0, ...rows.filter(r => r.fetchOk && r.checkedAt).map(r => r.checkedAt));
const fmtMinutes = m => ({ 30: '30분', 60: '1시간', 180: '3시간', 360: '6시간' }[m] || `${m}분`);

/* ============================================================ API */
const params = new URLSearchParams(location.search);
const TOKEN = params.get('t') || sessionStorage.getItem('autogit.t') || '';
if (params.get('t')) { sessionStorage.setItem('autogit.t', TOKEN); history.replaceState(null, '', location.pathname + location.hash); }

async function api(name, body) {
  const opt = { headers: { 'X-AutoGit-Token': TOKEN } };
  if (body !== undefined) { opt.method = 'POST'; opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch('/api/' + name, opt);
  let data = {};
  try { data = await r.json(); } catch { /* 본문 없음 */ }
  if (!r.ok) throw new Error(data.error || `요청에 실패했어요 (${r.status})`);
  return data;
}
/** 작업 요청: 실패하면 토스트로 알리고, 성공하면 곧바로 상태를 다시 읽는다. */
async function post(name, body = {}) {
  try { const d = await api(name, body); pollNow(); return d; }
  catch (e) { toast('warn', e.message, { sticky: true }); return null; }
}

/* ============================================================ 상태 · 폴링 */
const S = {
  data: null, rev: 0, route: { name: 'repos', q: new URLSearchParams() }, firstRun: false,
  selected: null, filter: 'all', query: '', syncedOpen: true, detail: null, detailKey: '', moreCommits: false,
  history: null, historyRev: -1, undoAsk: null, settings: null, interval: 60, rootsDirty: false,
  diff: null, clone: null, toastSeen: -1, fails: 0,
  commit: null, drafts: {}, lastCommit: null,  // 커밋 창 상태 / 경로별 작성 중인 메시지 / 방금 보낸 커밋(실패하면 메시지 복원)
};
let pollTimer = null;

async function poll() {
  clearTimeout(pollTimer);
  let busy = false;
  try {
    const d = await api('state?rev=' + S.rev);
    S.fails = 0; $('#offline').hidden = true;
    if (!d.same) { S.data = d; S.rev = d.rev; onState(); }
    busy = !!(S.data && (S.data.progress.total || S.data.scan.active || S.data.clone.active));
  } catch (e) {
    if (++S.fails >= 3) $('#offline').hidden = false;
  }
  pollTimer = setTimeout(poll, busy ? 500 : 1500);
}
const pollNow = () => { clearTimeout(pollTimer); poll(); };

function onState() {
  const d = S.data;
  if (S.toastSeen < 0) S.toastSeen = Math.max(0, ...d.toasts.map(t => t.id));
  for (const t of d.toasts) if (t.id > S.toastSeen) { S.toastSeen = t.id; restoreDraftOnFailure(t); toast(t.kind, t.text, { undo: t.undo, sticky: t.sticky }); }

  const first = d.scan.active && d.scan.firstRun;
  if (first !== S.firstRun) { S.firstRun = first; mountRoute(); return; }
  if (first) return updateFirstRun();

  renderSidebar();
  const n = S.route.name;
  if (n === 'repos') updateRepos();
  if (n === 'history' && d.historyRev !== S.historyRev) loadHistory();
  if (n === 'settings') updateSettingsTask();
  if (S.clone) updateCloneProgress();
}

const rowOf = p => S.data && S.data.rows.find(r => r.path === p);

/* ============================================================ 라우터 */
function parseRoute() {
  const [name, qs] = location.hash.replace(/^#\/?/, '').split('?');
  return { name: ['repos', 'history', 'settings', 'diff'].includes(name) ? name : 'repos', q: new URLSearchParams(qs || '') };
}
window.addEventListener('hashchange', () => { S.route = parseRoute(); mountRoute(); });

function mountRoute() {
  closeMenu();
  $('#app').classList.toggle('noside', S.firstRun);
  if (S.firstRun) return mountFirstRun();
  renderSidebar();
  ({ history: mountHistory, settings: mountSettings, diff: mountDiff }[S.route.name] || mountRepos)();
}

/* ============================================================ 사이드바 */
function renderSidebar() {
  const d = S.data, n = d ? d.rows.length : 0, cur = S.route.name === 'diff' ? 'repos' : S.route.name;
  const task = d && d.task;
  let title = '자동 확인', sub = '상태 확인 중…', on = false;
  if (task && task.registered) {
    on = true; title = '자동 확인 켜짐';
    sub = fmtMinutes(task.minutes) + '마다' + (d.lastBackgroundCheck ? ` · 마지막 ${hhmm(d.lastBackgroundCheck)}` : '');
  } else if (task) { title = '자동 확인 꺼짐'; sub = '설정에서 켤 수 있어요'; }
  const nav = (id, ic, label, badge) => html`<a class="nav ${cur === id ? 'active' : ''}" href="#/${id}">${icon(ic, 20)}<span class="label">${label}</span>${badge != null ? html`<span class="badge">${badge}</span>` : ''}</a>`;
  patchHtml($('#sidebar'), html`
    <div class="brand"><div class="logo">${icon('down', 15)}</div><span>AutoGit</span></div>
    ${nav('repos', 'folder', '저장소', n)}${nav('history', 'clock', '이력')}${nav('settings', 'sliders', '설정')}
    <div class="side-spacer"></div>
    <div class="autocard">
      <div class="t"><span class="dot ${on ? 'on' : ''}"></span>${title}</div>
      <div class="s">${sub}</div>
      <button class="btn sm" data-act="check-all">${icon('refresh', 14)}지금 확인</button>
    </div>`);
}

/* ============================================================ 저장소 화면 */
const STATE_UI = {
  behind: { tone: 't-blue', icon: 'down', group: 'behind' }, other: { tone: 't-violet', icon: 'branch', group: 'check' },
  dirty: { tone: 't-amber', icon: 'edit', group: 'check' }, ahead: { tone: 't-violet', icon: 'up', group: 'check' },
  diverged: { tone: 't-red', icon: 'warn', group: 'check' }, error: { tone: 't-red', icon: 'alert', group: 'check' },
  synced: { tone: 't-green', icon: 'check', group: 'synced' }, checking: { tone: 't-gray', icon: 'dot', group: 'checking' },
};
const CHECK_ORDER = ['diverged', 'error', 'ahead', 'dirty', 'other'];
const groupOf = r => (STATE_UI[r.state] || STATE_UI.checking).group;
const byName = (a, b) => a.name.localeCompare(b.name, 'ko') || a.path.localeCompare(b.path);

function mountRepos() {
  setHtml($('#main'), html`
    <div class="repos">
      <section class="pane">
        <header class="page-head">
          <div class="grow"><h1>저장소</h1><p id="subtitle"></p></div>
          <label class="search">${icon('search', 16)}<input id="q" type="text" placeholder="이름·경로 검색 (Ctrl+F)" aria-label="저장소 검색" autocomplete="off"></label>
          <button class="btn" data-act="add-menu" aria-haspopup="menu">${icon('plus', 16)}추가${icon('chevD', 14)}</button>
        </header>
        <div id="summary"></div>
        <div id="pills" class="pills"></div>
        <div id="list" class="list"></div>
      </section>
      <aside id="drawer" class="drawer" hidden></aside>
    </div>`);
  const q = $('#q');
  q.value = S.query;
  q.addEventListener('input', () => { S.query = q.value.trim().toLowerCase(); updateRepos(); });
  if (S.data) updateRepos();
}

const matches = r => {
  if (S.query && ![r.name, r.branch, r.path, r.remoteUrl].some(s => (s || '').toLowerCase().includes(S.query))) return false;
  if (S.filter === 'behind') return r.state === 'behind' || r.canUpdateBranch;
  if (S.filter === 'check') return groupOf(r) === 'check';
  if (S.filter === 'synced') return r.state === 'synced';
  return true;
};

function updateRepos() {
  const d = S.data; if (!d || !$('#list')) return;
  const rows = d.rows;
  if (S.selected && !rowOf(S.selected)) S.selected = null;
  $('#subtitle').textContent = `GitHub main과 비교한 내 PC의 Git 저장소 ${rows.length}개`;
  patchHtml($('#summary'), summaryHtml(d));
  const cnt = { all: rows.length, behind: rows.filter(r => r.state === 'behind' || r.canUpdateBranch).length, check: rows.filter(r => groupOf(r) === 'check').length, synced: rows.filter(r => r.state === 'synced').length };
  patchHtml($('#pills'), html`${[['all', '전체'], ['behind', '업데이트 필요'], ['check', '확인 필요'], ['synced', '최신']].map(([k, label]) =>
    html`<button class="pill ${S.filter === k ? 'active' : ''}" data-act="filter" data-v="${k}">${label} ${cnt[k]}</button>`)}`);
  patchHtml($('#list'), listHtml(rows.filter(matches)));
  renderDrawer();
  ensureDetail();
}

function summaryHtml(d) {
  const rows = d.rows, behind = rows.filter(r => r.state === 'behind');
  const attention = rows.filter(r => groupOf(r) === 'check').length;
  const card = (tone, ic, title, sub, actions = '') => html`<div class="summary"><div class="big ${tone}">${icon(ic, 22)}</div><div class="txt"><div class="t">${title}</div><div class="s">${sub}</div></div>${actions}</div>`;
  const recheck = html`<button class="btn" data-act="check-all">${icon('refresh', 16)}다시 확인</button>`;
  if (d.scan.active) return html`<div class="summary"><div class="big t-blue">${icon('search', 22)}</div><div class="txt"><div class="t">저장소를 찾는 중이에요</div><div class="s">폴더 ${d.scan.dirs.toLocaleString()}개 검사 · 저장소 ${d.scan.found}개 발견</div><div class="bar"><i style="width:40%"></i></div></div><button class="btn" data-act="scan-cancel">중지</button></div>`;
  if (!rows.length) return card('t-gray', 'folder', '아직 찾은 저장소가 없어요', '＋ 추가에서 폴더를 고르거나 저장소를 다시 스캔해 보세요.', html`<button class="btn primary" data-act="scan">저장소 스캔</button>`);
  if (d.progress.total) {
    const pct = Math.round(100 * d.progress.done / d.progress.total), ops = new Set(rows.map(r => r.busy));
    const [title, sub] = ops.has('update') ? ['최신화하는 중…', '새 커밋을 받아오고 있어요.'] : ops.has('undo') ? ['되돌리는 중…', '이전 상태로 돌아가고 있어요.']
      : ops.has('push') ? ['푸시하는 중…', 'GitHub에 커밋을 올리고 있어요.'] : ops.has('commit') ? ['커밋하는 중…', '변경 내용을 기록하고 있어요.']
      : ops.has('merge') ? ['병합하는 중…', '원격 커밋을 내 커밋과 합치고 있어요.'] : ['확인하는 중…', 'GitHub의 main과 비교하고 있어요.'];
    return html`<div class="summary"><div class="big t-blue">${icon('spinner', 22, 'spin')}</div><div class="txt"><div class="t">${title} ${d.progress.done}/${d.progress.total}</div><div class="s">${sub}</div><div class="bar"><i style="width:${pct}%"></i></div></div></div>`;
  }
  if (behind.length) return card('t-blue', 'down', `${behind.length}개 저장소가 업데이트를 기다려요`, '로컬 수정과 겹치거나 갈라진 저장소는 건너뛰고, 결과는 이력에서 되돌릴 수 있어요.',
    html`${recheck}<button class="btn primary" data-act="update-all">모두 최신화<span class="count">${behind.length}</span></button>`);
  const last = lastCheckedAt(rows), offline = rows.filter(r => !r.fetchOk && r.state !== 'error').length;
  const unchecked = rows.filter(r => r.state === 'checking').length;  // 자동 확인을 꺼 두면 확인 전 행이 남는다
  const when = last ? `마지막 확인 ${fmtWhen(last)}` : '아직 GitHub에서 확인하지 못했어요';
  if (unchecked) return card('t-gray', 'refresh', `${unchecked}개 저장소는 아직 확인하지 않았어요`, `'다시 확인'을 누르면 GitHub와 비교해요. · ${when}`, recheck);
  if (attention) return card('t-amber', 'warn', '업데이트가 필요한 저장소는 없어요', `확인이 필요한 저장소가 ${attention}개 있어요. 아래 목록에서 확인해 보세요. · ${when}`, recheck);
  // 원격에 연결하지 못했다면 '최신'이라고 단정할 수 없다: 마지막으로 가져온 정보 기준임을 알린다
  if (offline) return card('t-amber', 'warn', `${offline}개 저장소는 GitHub에 연결하지 못했어요`, `마지막으로 가져온 정보 기준이에요. 네트워크와 로그인을 확인한 뒤 다시 확인해 보세요. · ${when}`, recheck);
  return card('t-green', 'check', '모든 저장소가 최신이에요', when, recheck);
}

function listHtml(rows) {
  if (!rows.length) return html`<div class="empty">${S.query || S.filter !== 'all' ? '조건에 맞는 저장소가 없어요.' : '표시할 저장소가 없어요.'}</div>`;
  const g = { behind: [], check: [], synced: [], checking: [] };
  rows.forEach(r => g[groupOf(r)].push(r));
  g.behind.sort(byName); g.synced.sort(byName); g.checking.sort(byName);
  g.check.sort((a, b) => CHECK_ORDER.indexOf(a.state) - CHECK_ORDER.indexOf(b.state) || byName(a, b));
  const section = (label, items, body) => items.length ? html`<div class="group"><div class="group-head"><span>${label}</span><span class="n">${items.length}</span></div>${body}</div>` : '';
  return html`
    ${section('업데이트 필요', g.behind, g.behind.map(r => rowHtml(r)))}
    ${section('확인 필요', g.check, g.check.map(r => rowHtml(r)))}
    ${section('확인 중', g.checking, g.checking.map(r => rowHtml(r)))}
    ${g.synced.length ? html`<div class="group"><button class="group-head fold" data-act="toggle-synced" aria-expanded="${S.syncedOpen}">${icon(S.syncedOpen ? 'chevD' : 'chevR', 14)}<span>최신</span><span class="n">${g.synced.length}</span></button>${S.syncedOpen ? g.synced.map(r => rowHtml(r, true)) : ''}</div>` : ''}`;
}

function chipsHtml(r) {
  const out = [];
  if (r.branch) out.push(html`<span class="chip mono ${r.state === 'other' ? 'violet' : ''}">${r.branch}</span>`);
  if (r.dupes) out.push(html`<span class="chip" title="같은 GitHub 저장소가 이 PC에 여러 곳 있어요">같은 저장소 ${r.dupes + 1}곳</span>`);
  if (!r.fetchOk && r.state !== 'error') out.push(html`<span class="chip bad" title="${r.message}">원격 확인 실패 · 이전 기준</span>`);
  if (r.base && !/\/(main|master)$/.test(r.base)) out.push(html`<span class="chip accent" title="이 저장소의 원격 기본 브랜치가 기준이에요">기준 ${r.base}</span>`);
  return out;
}

function summaryText(r) {
  const bits = [];
  switch (r.state) {
    case 'behind': bits.push(`main보다 ${r.behind}커밋 뒤처짐`); if (r.changed) bits.push(`파일 ${r.changed}개 달라요`); if (r.dirty) bits.push(`내 수정 ${r.dirty}개`); break;
    case 'ahead': bits.push(`GitHub에 올리지 않은 커밋 ${r.ahead}개`); break;
    case 'diverged': bits.push(`내 커밋 ${r.ahead}개 · 원격 새 커밋 ${r.behind}개로 갈라졌어요`); break;
    case 'dirty': bits.push(`커밋하지 않은 수정 ${r.dirty}개`); if (r.untracked) bits.push(`새 파일 ${r.untracked}개`); break;
    case 'other':
      bits.push('작업 브랜치에 있어요');
      if (r.upstreamGone) bits.push('원격 브랜치가 삭제됐어요');
      else if (!r.upstream) bits.push('원격과 연결되지 않은 브랜치');
      else if (r.upAhead && r.upBehind) bits.push('브랜치가 원격과 갈라졌어요');
      else if (r.upBehind) bits.push(`이 브랜치의 원격에 새 커밋 ${r.upBehind}개`);
      else if (r.upAhead) bits.push(`푸시 안 된 커밋 ${r.upAhead}개`);
      else bits.push('브랜치는 최신이에요');
      break;
    case 'error': return r.message || '확인하지 못했어요';
    case 'synced': return 'main과 동일';
    default: return r.busy ? '확인 중…' : '아직 확인하지 않았어요';
  }
  return bits.join(' · ');
}

const BUSY_TEXT = { check: '확인 중…', update: '최신화 중…', undo: '되돌리는 중…', commit: '커밋 중…', push: '푸시 중…', merge: '병합 중…' };
function rowActions(r) {
  if (r.busy) return html`<span class="busy-text">${icon('spinner', 16, 'spin')}${BUSY_TEXT[r.busy] || '작업 중…'}</span>`;
  const p = r.path, out = [];
  const commitBtn = primary => html`<button class="btn ${primary ? 'primary' : ''}" data-act="commit" data-path="${p}">${icon('commit', 16)}커밋<span class="count">${r.dirty + r.untracked}</span></button>`;
  const pushBtn = primary => html`<button class="btn ${primary ? 'primary' : ''}" data-act="push" data-path="${p}">${icon('up', 16)}푸시<span class="count">${r.pushAhead}</span></button>`;
  const mergeBtn = primary => html`<button class="btn ${primary ? 'primary' : ''}" data-act="merge" data-path="${p}">${icon('merge', 16)}병합해서 받기</button>`;
  if (r.state === 'behind') out.push(html`<button class="btn primary" data-act="update" data-kind="main" data-path="${p}">최신화</button>`);
  else if (r.state === 'other') {
    if (r.canUpdateBranch) out.push(html`<button class="btn" data-act="update" data-kind="branch" data-path="${p}">브랜치 받기<span class="count">${r.upBehind}</span></button>`);
    if (r.canPush) out.push(pushBtn(false));
    if (r.canMerge) out.push(mergeBtn(false));
    out.push(html`<button class="btn" data-act="update" data-kind="main" data-path="${p}">main으로 전환</button>`);
  } else if (r.state === 'dirty') out.push(commitBtn(true));
  else if (r.state === 'ahead') out.push(r.canPush ? pushBtn(true) : html`<button class="btn" data-act="open" data-how="terminal" data-path="${p}">${icon('term', 16)}터미널에서 열기</button>`);
  else if (r.state === 'diverged') out.push(r.canMerge ? mergeBtn(true) : html`<button class="btn" data-act="open" data-how="terminal" data-path="${p}">${icon('term', 16)}터미널에서 열기</button>`);
  else if (r.state === 'error') out.push(html`<button class="btn" data-act="ignore" data-path="${p}">목록에서 제외</button>`);
  if (r.canCommit && r.state !== 'dirty') out.unshift(commitBtn(false));  // 작업 브랜치·푸시 대기·갈라짐 상태에서도 수정이 있으면 바로 커밋할 수 있게
  out.push(html`<button class="btn icon ghost" data-act="more" data-path="${p}" aria-label="${r.name} 더보기" aria-haspopup="menu">${icon('more')}</button>`);
  return out;
}

function rowHtml(r, compact = false) {
  const ui = STATE_UI[r.state] || STATE_UI.checking, sel = r.path === S.selected ? ' selected' : '';
  const ic = r.busy ? html`<span class="ico t-gray">${icon('spinner', compact ? 14 : 18, 'spin')}</span>` : html`<span class="ico ${ui.tone}">${icon(ui.icon, compact ? 13 : 18)}</span>`;
  if (compact) return html`<div class="row compact${sel}" data-path="${r.path}" tabindex="0">${ic}<div class="l1"><span class="name">${r.name}</span>${chipsHtml(r)}</div><span class="r">${r.busy ? BUSY_TEXT[r.busy] : 'main과 동일'}</span>${r.busy ? '' : html`<button class="btn icon ghost sm" data-act="more" data-path="${r.path}" aria-label="${r.name} 더보기" aria-haspopup="menu">${icon('more', 16)}</button>`}</div>`;
  return html`<div class="row${sel}" data-path="${r.path}" tabindex="0">${ic}<div class="body"><div class="l1"><span class="name">${r.name}</span>${chipsHtml(r)}</div><div class="l2">${summaryText(r)}</div></div><div class="actions">${rowActions(r)}</div></div>`;
}

/* ---------- 상세 패널 ---------- */
function selectRepo(path) {
  S.selected = path; S.detail = null; S.detailKey = ''; S.moreCommits = false;
  updateRepos();
}

async function ensureDetail() {
  const r = rowOf(S.selected);
  if (!r) return;
  const key = `${r.path}|${r.checkedAt}|${r.busy || ''}`;
  if (S.detailKey === key) return;
  S.detailKey = key;
  try {
    const d = await api('detail?path=' + encodeURIComponent(r.path));
    if (S.detailKey === key) { S.detail = d; renderDrawer(); }
  } catch { /* 목록에서 사라진 경우 */ }
}

function calloutHtml(r) {
  const tone = { behind: 'info', synced: 'ok', error: 'bad', diverged: 'bad' }[r.state] || 'warn';
  const ic = { info: 'info', ok: 'check', bad: 'alert', warn: 'warn' }[tone];
  if (!r.hint && r.state !== 'error') return '';
  const head = r.state === 'error' ? '확인하지 못한 이유' : '다음 할 일';
  return html`<div class="callout ${tone}">${icon(ic, 18)}<div><b>${head}</b>${r.state === 'error' ? html`${r.message}<br>` : ''}${r.hint}</div></div>`;
}

const KIND = { D: ['받을 파일', 'get', 'main에만 있는 파일 (아직 못 받은 파일)'], M: ['다름', 'diff', '내용이 달라요'], A: ['내 파일', 'mine', '내 폴더에만 있는 파일'] };
const kindHtml = k => { const [t, c, tip] = KIND[k] || [k, 'mine', '']; return html`<span class="kind ${c}" title="${tip}">${t}</span>`; };

function renderDrawer() {
  const el = $('#drawer'); if (!el) return;
  const r = rowOf(S.selected);
  if (!r) { el.hidden = true; setHtml(el, ''); return; }
  el.hidden = false;
  const d = S.detail && S.detail.row.path === r.path ? S.detail : null;
  const p = r.path;
  const commits = (list, label, n) => list && list.length ? html`<div class="sec"><h3>${label}<span class="n">${n}</span></h3>
    ${(S.moreCommits ? list : list.slice(0, 5)).map(c => html`<div class="commit"><span class="h">${c.hash}</span><span class="m">${c.message}</span></div>`)}
    ${list.length > 5 ? html`<button class="link" data-act="commits-more">${S.moreCommits ? '접기' : `외 ${list.length - 5}개 더 보기`}</button>` : ''}</div>` : '';
  const files = d && d.files.length ? html`<div class="sec"><h3>main과 다른 파일<span class="n">${r.changed}</span></h3>
    ${d.files.slice(0, 6).map(f => html`<div class="file">${kindHtml(f.kind)}<span class="p">${f.path}</span></div>`)}
    <button class="link" data-act="diff" data-path="${p}">${r.changed > 6 ? `외 ${r.changed - 6}개 · ` : ''}변경 내용 보기</button></div>` : '';
  const dup = d && d.dupes.length ? html`<div class="sec"><h3>같은 GitHub 저장소의 다른 위치<span class="n">${d.dupes.length}</span></h3>
    ${d.dupes.map(o => html`<div class="file"><span class="p">${o.path}</span></div><div class="muted" style="font-size:12px">${o.statusText}</div>`)}</div>` : '';
  const summary = r.state === 'error' || r.state === 'checking' ? '' : html`<div class="sec"><h3>상태</h3><dl class="kv">
    <dt>커밋</dt><dd>내 커밋 ▲${r.ahead} (푸시 안 됨) · 받을 커밋 ▼${r.behind}</dd>
    <dt>수정</dt><dd>커밋 안 한 수정 ${r.dirty}개 · 새 파일 ${r.untracked}개</dd>
    <dt>확인</dt><dd>${r.checkedAt ? fmtWhen(r.checkedAt) : '-'}${r.fetchOk ? '' : ' (GitHub 연결 실패 · 이전 정보 기준)'}</dd>
    ${r.state === 'other' && r.upstream ? html`<dt>브랜치</dt><dd><span class="mono">${r.upstream}</span> 대비 ▲${r.upAhead} ▼${r.upBehind}</dd>` : ''}</dl></div>`;
  const loading = !d && r.state !== 'error' && r.state !== 'checking' ? html`<div class="muted">자세한 내용을 불러오는 중…</div>` : '';
  const foot = [];
  if (!r.busy && r.state === 'behind') foot.push(html`<button class="btn primary" data-act="update" data-kind="main" data-path="${p}">${icon('down', 17)}최신화</button>`);
  if (!r.busy && r.state === 'other') {
    if (r.canUpdateBranch) foot.push(html`<button class="btn primary" data-act="update" data-kind="branch" data-path="${p}">브랜치 받기 (${r.upBehind})</button>`);
    foot.push(html`<button class="btn ${r.canUpdateBranch || r.canPush || r.canMerge ? '' : 'primary'}" data-act="update" data-kind="main" data-path="${p}">main으로 전환</button>`);
  }
  if (!r.busy) {  // 커밋 · 병합 · 푸시: 앞에 이미 primary(최신화)가 없으면 가장 먼저 나오는 것이 primary
    const acts = [];
    if (r.canMerge) acts.push(['merge', icon('merge', 17), '병합해서 받기']);
    if (r.canPush) acts.push(['push', icon('up', 17), `푸시 ${r.pushAhead}`]);
    if (r.canCommit) acts.push(['commit', icon('commit', 17), `커밋 ${r.dirty + r.untracked}`]);
    const hasPrimary = r.state === 'behind' || r.state === 'other';
    acts.forEach(([act, ic, label], i) => foot.push(html`<button class="btn ${i === 0 && !hasPrimary ? 'primary' : ''}" data-act="${act}" data-path="${p}">${ic}${label}</button>`));
  }
  foot.push(html`<button class="btn icon" data-act="open" data-how="terminal" data-path="${p}" aria-label="터미널 열기">${icon('term')}</button>`);
  if (S.data.caps.code) foot.push(html`<button class="btn icon" data-act="open" data-how="code" data-path="${p}" aria-label="VS Code로 열기">${icon('code')}</button>`);
  foot.push(html`<button class="btn icon" data-act="open" data-how="folder" data-path="${p}" aria-label="폴더 열기">${icon('folder')}</button>`);
  patchHtml(el, html`
    <div class="head">
      <div class="tt"><h2>${r.name}</h2><button class="btn icon ghost sm" data-act="close-drawer" aria-label="상세 닫기">${icon('x')}</button></div>
      <div class="meta">${chipsHtml(r)}</div>
      <div class="path mono">${r.path}</div>
      ${r.githubUrl ? html`<button class="link" data-act="open" data-how="github" data-path="${p}">GitHub에서 열기${icon('ext', 14)}</button>` : ''}
    </div>
    ${calloutHtml(r)}
    <div class="body">
      ${r.state === 'synced' && r.fetchOk ? html`<div class="muted">모든 파일이 ${r.base || 'main'}과 같아요.</div>` : ''}
      ${r.state === 'other' ? commits(d && d.upIncoming, '브랜치에서 받아올 커밋', r.upBehind) : commits(d && d.incoming, 'main에서 받아올 커밋', r.behind)}
      ${files}${dup}${summary}${loading}
    </div>
    <div class="foot">${foot}</div>`);
}

/* ---------- 행 동작 ---------- */
async function actUpdate(path, kind) {
  const r = rowOf(path); if (!r) return;
  let confirmSwitch = false;
  if (kind === 'main' && r.state === 'other') {
    const ok = await confirmDialog({
      title: `${r.defaultBranch || 'main'} 브랜치로 전환할까요?`,
      body: html`${r.name}은(는) 지금 <span class="chip mono violet">${r.branch}</span> 브랜치에 있어요. ${r.defaultBranch || 'main'}으로 전환한 뒤 최신 코드를 받아옵니다.`,
      tips: ['커밋하지 않은 수정이 있으면 전환하지 않고 멈춰요.', '이력에서 되돌리면 원래 브랜치로 돌아와요.', "작업 브랜치를 그대로 두고 받으려면 '브랜치 받기'를 쓰세요."],
      ok: `${r.defaultBranch || 'main'}으로 전환하고 최신화`, icon: 'branch', tone: 't-violet',
    });
    if (!ok) return;
    confirmSwitch = true;
  }
  await post('update', { path, kind, confirmSwitch });
}

async function actUpdateAll() {
  const targets = S.data.rows.filter(r => r.state === 'behind' && !r.busy);
  if (!targets.length) return toast('info', '최신화할 저장소가 없어요.');
  const ok = await confirmDialog({
    title: `${targets.length}개 저장소를 최신화할까요?`,
    body: html`${targets.slice(0, 8).map(r => html`<div>• ${r.name} <span class="muted">(+${r.behind}커밋)</span></div>`)}${targets.length > 8 ? html`<div class="muted">… 외 ${targets.length - 8}개</div>` : ''}`,
    tips: ['로컬 수정과 겹치거나 갈라진 저장소는 건너뛰어요.', '결과는 이력에서 되돌릴 수 있어요.'], ok: '모두 최신화', icon: 'down', tone: 't-blue',
  });
  if (ok) await post('update_all');
}

async function actIgnore(path) {
  const r = rowOf(path); if (!r) return;
  const ok = await confirmDialog({ title: '목록에서 제외할까요?', body: html`${r.name}을(를) 목록에서 뺍니다. 폴더는 삭제되지 않고, 설정에서 다시 포함할 수 있어요.`, ok: '제외', icon: 'x', tone: 't-gray' });
  if (ok) { if (S.selected === path) S.selected = null; await post('ignore', { path }); }
}

async function actOpen(path, how) { await post('open', { path, how }); }

/* ---------- 푸시 · 병합 확인 ---------- */
const commitRows = list => list.map(c => html`<div class="crow"><span class="h">${c.hash}</span><span class="m">${c.message}</span></div>`);

async function actPush(path) {
  const r = rowOf(path); if (!r) return;
  let plan;
  try { plan = await api('push_plan?path=' + encodeURIComponent(path)); }
  catch (e) { return toast('warn', e.message, { sticky: true }); }
  const ok = await confirmDialog({
    title: plan.new ? `새 브랜치 '${plan.remoteBranch}'를 GitHub에 올릴까요?` : `커밋 ${plan.count}개를 푸시할까요?`,
    body: html`${r.name}의 <span class="chip mono violet">${plan.branch}</span> 브랜치를 <b>${plan.remote}/${plan.remoteBranch}</b>로 올려요.
      <div class="muted mono" style="font-size:12px;margin:6px 0 8px;word-break:break-all">${plan.pushUrl}</div>
      ${commitRows(plan.commits.slice(0, 8))}${plan.count > 8 ? html`<div class="muted">… 외 ${plan.count - 8}개</div>` : ''}`,
    tips: ['강제 푸시는 하지 않아요. 원격에 새 커밋이 있으면 GitHub가 거부해요.', '푸시한 내용은 이력에서 되돌릴 수 없어요.',
      ...(plan.urlDiffers ? ['주의: 푸시 주소가 가져오는 주소와 달라요. 위 주소가 맞는지 확인하세요.'] : [])],
    ok: '푸시', icon: 'up', tone: 't-violet',
  });
  if (ok) await post('push', { path });
}

async function actMerge(path) {
  const r = rowOf(path); if (!r) return;
  const viaBranch = r.mergeTarget === r.upstream && r.state === 'other';
  const mine = viaBranch ? r.upAhead : r.ahead, theirs = viaBranch ? r.upBehind : r.behind;
  const ok = await confirmDialog({
    title: '원격 변경을 병합해서 받을까요?',
    body: html`${r.name}: 내 커밋 ${mine}개와 <span class="mono">${r.mergeTarget}</span>의 새 커밋 ${theirs}개가 서로 달라요. 합쳐서 하나로 이어 붙입니다.`,
    tips: ['병합 커밋이 하나 만들어져요.', '같은 부분을 서로 고쳐 충돌이 나면 자동으로 취소하고 원래대로 돌려놔요.', '푸시하기 전이라면 이력에서 되돌릴 수 있어요.'],
    ok: '병합해서 받기', icon: 'merge', tone: 't-amber',
  });
  if (ok) await post('merge', { path });
}

/* ---------- 커밋 창 ---------- */
const CHANGE_KIND = { mod: ['수정', ''], new: ['새 파일', 'ok'], del: ['삭제', 'bad'], ren: ['이름 변경', 'accent'], conflict: ['충돌', 'bad'] };

async function openCommit(path) {
  const r = rowOf(path); if (!r) return;
  S.commit = { path, name: r.name, state: r.state, branch: r.branch, loading: true, why: '', files: [], total: 0, truncated: false, op: '',
    identity: true, identityWhy: '', sel: new Set(), msg: S.drafts[path] || '', sending: false };
  renderCommit();
  try {
    const d = await api('changes?path=' + encodeURIComponent(path));
    const C = S.commit; if (!C || C.path !== path) return;
    Object.assign(C, { loading: false, why: d.ok ? '' : d.why, files: d.files, total: d.total, truncated: d.truncated, op: d.op, identity: d.identity, identityWhy: d.identityWhy });
    d.files.forEach(f => { if (!f.sensitive && f.kind !== 'conflict') C.sel.add(f.path); });  // 비밀이 들어 있기 쉬운 파일은 기본 선택 해제
  } catch (e) { if (S.commit && S.commit.path === path) Object.assign(S.commit, { loading: false, why: e.message }); }
  renderCommit();
  scheduleSuggest(0);
}

function renderCommit() {
  const C = S.commit; if (!C) return;
  const canPushAfter = C.state !== 'diverged' && C.state !== 'behind';
  let body;
  if (C.loading) body = html`<div class="muted" style="padding:16px 0">변경 내용을 불러오는 중…</div>`;
  else if (C.why) body = html`<div class="callout bad">${icon('alert', 18)}<div><b>변경 목록을 읽지 못했어요</b>${C.why}</div></div>`;
  else if (!C.files.length) body = html`<div class="muted" style="padding:16px 0">커밋할 변경이 없어요.</div>`;
  else body = html`
    ${C.op ? html`<div class="callout warn">${icon('warn', 18)}<div><b>${C.op}이(가) 진행 중이에요</b>터미널에서 마무리하거나 취소한 뒤 커밋하세요.</div></div>` : ''}
    ${!C.identity ? html`<div class="callout warn">${icon('warn', 18)}<div><b>커밋 작성자 정보가 없어요</b>${C.identityWhy}</div></div>` : ''}
    <div class="cfhead"><label><input type="checkbox" id="call" data-act="commit-all">전체 선택</label><span class="grow" id="csel"></span>
      <button class="link" data-act="diff" data-path="${C.path}">변경 내용 보기</button></div>
    <div class="cfiles">${C.files.map(f => { const [label, tone] = CHANGE_KIND[f.kind] || [f.kind, '']; return html`<label class="cfile">
      <input type="checkbox" data-act="commit-pick" data-f="${f.path}" ${C.sel.has(f.path) ? 'checked' : ''} ${f.kind === 'conflict' ? 'disabled' : ''}>
      <span class="chip ${tone}">${label}</span><span class="p" title="${f.path}">${f.path}</span>${f.orig ? html`<span class="muted" style="font-size:12px">← ${f.orig}</span>` : ''}
      ${f.sensitive ? html`<span class="chip warn" title="비밀번호·키가 들어 있을 수 있는 파일이에요. 올려도 되는지 확인하세요.">민감 파일?</span>` : ''}
      ${f.staged ? html`<span class="chip" title="이미 git add 해 둔 파일이에요">스테이징됨</span>` : ''}</label>`; })}</div>
    ${C.truncated ? html`<div class="muted" style="font-size:12.5px">…외 ${C.total - C.files.length}개는 목록에 담지 않았어요. 나머지는 터미널에서 커밋하세요.</div>` : ''}
    <div id="csug" class="csug"></div>
    <textarea id="cmsg" class="field" rows="3" aria-label="커밋 메시지" placeholder="무엇을 바꿨는지 적어 주세요 (첫 줄이 제목이 돼요)" autofocus>${C.msg}</textarea>
    ${!canPushAfter ? html`<div class="muted" style="font-size:12.5px">이 저장소는 원격과 갈라졌거나 뒤처져 있어서 '커밋하고 푸시'를 쓸 수 없어요. 커밋 뒤 '병합해서 받기'를 먼저 하세요.</div>` : ''}`;
  openModal(html`
    <div class="mhead"><div class="ico t-green">${icon('commit', 20)}</div><div><h2>${C.name} 커밋</h2><div class="sub">현재 브랜치 <span class="chip mono violet">${C.branch}</span> · 고른 파일만 커밋해요.</div></div></div>
    <div class="mbody" style="display:flex;flex-direction:column;gap:12px">${body}</div>
    <div class="mfoot"><button class="btn" data-modal="cancel">닫기</button>
      <button class="btn" id="commit-btn" data-act="commit-go">${icon('commit', 16)}커밋</button>
      <button class="btn primary" id="commit-push-btn" data-act="commit-go-push" ${canPushAfter ? '' : 'hidden'}>${icon('up', 16)}커밋하고 푸시</button></div>`, true);
  updateCommitUi();
  renderSuggest();
}

/** 선택/입력이 바뀔 때: 창을 다시 그리지 않고(입력 중인 글이 사라지지 않게) 개수와 버튼 상태만 고친다. */
function updateCommitUi() {
  const C = S.commit; if (!C) return;
  const n = C.sel.size, total = C.files.length;
  const sel = $('#csel'); if (sel) sel.textContent = `${n}/${C.total}개 선택`;
  const all = $('#call'); if (all) { all.checked = total > 0 && n === total; all.indeterminate = n > 0 && n < total; }
  const ready = !C.loading && !C.why && n > 0 && C.msg.trim() && !C.op && C.identity && !C.sending;
  for (const id of ['commit-btn', 'commit-push-btn']) { const b = $('#' + id); if (b) b.disabled = !ready; }
}

async function doCommit(push) {
  const C = S.commit; if (!C || C.sending) return;
  const files = C.files.filter(f => C.sel.has(f.path)).map(f => f.path);
  if (!files.length || !C.msg.trim()) return;
  C.sending = true; updateCommitUi();
  const msg = C.msg, path = C.path, name = C.name;
  const d = await post('commit', { path, files, message: msg, push });
  if (!S.commit) return;
  if (d) { S.lastCommit = { path, name, msg }; delete S.drafts[path]; closeModal(false); }
  else { C.sending = false; updateCommitUi(); }
}

/* ---------- 커밋 메시지 추천 (서버가 이 PC 안에서 계산) ---------- */
let sugTimer = null;
function scheduleSuggest(delay = 250) { clearTimeout(sugTimer); sugTimer = setTimeout(loadSuggestions, delay); }
async function loadSuggestions() {
  const C = S.commit; if (!C || C.loading || C.why) return;
  const files = C.files.filter(f => C.sel.has(f.path)).map(f => f.path);
  const seq = C.sugSeq = (C.sugSeq || 0) + 1;
  if (C.ai && !C.ai.loading) C.ai = null;  // 선택이 바뀌었으니 이전 AI 결과는 낡았다
  if (!files.length) { C.sug = null; return renderSuggest(); }
  let d = null;
  try { d = await api('commit_suggest', { path: C.path, files }); } catch { /* 추천은 덤이라 실패해도 조용히 */ }
  if (S.commit !== C || C.sugSeq !== seq) return;  // 그 사이 창이 닫혔거나 선택이 또 바뀜
  C.sug = d && d.ok && d.suggestions.length ? d : null;
  renderSuggest();
}
const aiConf = () => S.data && S.data.config && S.data.config.ai;
function renderSuggest() {
  const C = S.commit, el = $('#csug'); if (!C || !el) return;
  const s = C.sug, ai = aiConf(), A = C.ai || {};
  if (!s && !ai) return patchHtml(el, html``);
  const st = s && s.style, note = !s ? '' : st.forced ? `설정한 언어(${st.lang === 'ko' ? '한국어' : 'English'})로 만들었어요` : st.sampled >= 3 ? `최근 커밋 ${st.sampled}개의 말투(${st.lang === 'ko' ? '한국어' : '영어'}${st.conventional ? ' · Conventional Commits' : ''})를 참고했어요` : '커밋 기록이 적어 기본 형식으로 만들었어요';
  const noFiles = !C.sel.size;
  const lang = (S.data && S.data.config && S.data.config.suggestLang) || 'auto';
  const langSel = html`<select class="mini" data-act="sug-lang" aria-label="추천 언어" title="추천 메시지의 언어(설정에도 저장돼요)">${SUG_LANGS.map(([k, label]) => html`<option value="${k}" ${lang === k ? 'selected' : ''}>${k === 'auto' ? '언어: 자동' : label}</option>`)}</select>`;
  const aiBtn = ai && ai.enabled
    ? html`<button type="button" class="btn sm ai-btn" data-act="commit-ai" ${A.loading || noFiles ? 'disabled' : ''} title="누르면 고른 파일의 변경 내용 일부가 ${ai.label} 서버(${ai.destination})로 전송돼요">${A.loading ? icon('spinner', 14, 'spin') : icon('sparkle', 14)}${A.loading ? `${ai.short}가 읽는 중…` : `${ai.short}로 추천받기`}</button>`
    : html`<button type="button" class="link" data-act="ai-settings" title="설정에서 켜야 하고, 켜도 버튼을 누를 때만 변경 내용이 전송돼요">AI 추천 켜기 (선택)</button>`;
  const sentNote = A.stats ? `AI 추천 · ${A.providerLabel || ''}로 파일 ${A.stats.files}개 중 ${A.stats.included}개의 변경 내용(약 ${A.stats.chars.toLocaleString()}자)을 전송했어요${A.stats.sensitive ? ` · 민감 파일 ${A.stats.sensitive}개 제외` : ''}${A.stats.redacted ? ` · 비밀로 보이는 ${A.stats.redacted}줄 가림` : ''}` : '';
  patchHtml(el, html`<div class="csug-h">${icon('sparkle', 15)}추천 메시지<span class="muted">${note}</span><span class="grow"></span>${langSel}${aiBtn}</div>
    ${A.error ? html`<div class="cwarn">${A.error}</div>` : ''}
    ${(A.items || []).map((x, i) => html`<button type="button" class="sug ai" data-act="commit-sug" data-src="ai" data-i="${i}" title="${x.message}"><span class="chip violet">${x.label}</span><span class="t">${x.message.split('\n')[0]}</span>${x.message.includes('\n') ? html`<span class="muted">+ 본문</span>` : ''}</button>`)}
    ${sentNote ? html`<div class="muted" style="font-size:12px">${sentNote}</div>` : ''}
    ${s ? s.suggestions.map((x, i) => html`<button type="button" class="sug" data-act="commit-sug" data-i="${i}" title="${x.message}"><span class="chip">${x.label}</span><span class="t">${x.message.split('\n')[0]}</span>${x.message.includes('\n') ? html`<span class="muted">+ 본문</span>` : ''}</button>`) : ''}`);
}

/** AI 추천: 사용자가 버튼을 누를 때만 서버가 Anthropic API 로 보낸다. */
async function doAiSuggest() {
  const C = S.commit; if (!C || (C.ai && C.ai.loading)) return;
  const files = C.files.filter(f => C.sel.has(f.path)).map(f => f.path);
  if (!files.length) return;
  C.ai = { loading: true, items: [], error: '', stats: null }; renderSuggest();
  try {
    const d = await api('commit_ai_suggest', { path: C.path, files });
    if (S.commit !== C) return;
    C.ai = { loading: false, items: d.suggestions, error: '', stats: d.stats, providerLabel: d.providerLabel };
  } catch (e) {
    if (S.commit !== C) return;
    C.ai = { loading: false, items: [], error: e.message, stats: null };
  }
  renderSuggest();
}
function applySuggestion(i, src) {
  const C = S.commit, x = C && (src === 'ai' ? C.ai && C.ai.items[i] : C.sug && C.sug.suggestions[i]); if (!x) return;
  C.msg = x.message; S.drafts[C.path] = x.message;
  const t = $('#cmsg'); if (t) { t.value = x.message; t.focus(); t.setSelectionRange(x.message.length, x.message.length); }
  updateCommitUi();
}

/** 커밋 작업이 실패해서 경고 알림이 오면, 방금 쓴 메시지를 다시 열었을 때 복원한다. */
function restoreDraftOnFailure(t) {
  const L = S.lastCommit; if (!L || !t.text.startsWith(L.name + ': ')) return;
  if (t.kind === 'warn' && !t.text.includes('커밋은 했지만')) S.drafts[L.path] = L.msg;
  S.lastCommit = null;
}

async function actAddFolder() {
  const d = await post('pick_folder', { title: '저장소 또는 저장소가 들어 있는 폴더를 선택하세요' });
  if (d && d.path) await post('add_root', { path: d.path });
}

function showRowMenu(anchor, path) {
  const r = rowOf(path); if (!r) return;
  const items = [];
  if (r.state === 'behind') items.push({ label: 'main 최신화', ic: 'down', data: { act: 'update', kind: 'main', path } });
  if (r.state === 'other') {
    if (r.canUpdateBranch) items.push({ label: '현재 브랜치 최신화', ic: 'down', data: { act: 'update', kind: 'branch', path } });
    items.push({ label: 'main으로 전환', ic: 'branch', data: { act: 'update', kind: 'main', path } });
  }
  if (r.canCommit) items.push({ label: `커밋… (변경 ${r.dirty + r.untracked}개)`, ic: 'commit', data: { act: 'commit', path } });
  if (r.canMerge) items.push({ label: '병합해서 받기', ic: 'merge', data: { act: 'merge', path } });
  if (r.canPush) items.push({ label: r.pushNew ? `푸시 (새 브랜치, 커밋 ${r.pushAhead}개)` : `푸시 (커밋 ${r.pushAhead}개)`, ic: 'up', data: { act: 'push', path } });
  if (items.length) items.push('-');
  items.push({ label: '이 저장소만 다시 확인', ic: 'refresh', data: { act: 'recheck', path } }, '-',
    { label: '터미널 열기', ic: 'term', data: { act: 'open', how: 'terminal', path } });
  if (S.data.caps.code) items.push({ label: 'VS Code로 열기', ic: 'code', data: { act: 'open', how: 'code', path } });
  items.push({ label: '탐색기에서 폴더 열기', ic: 'folder', data: { act: 'open', how: 'folder', path } });
  if (r.githubUrl) items.push({ label: 'GitHub에서 열기', ic: 'ext', data: { act: 'open', how: 'github', path } });
  items.push('-', { label: '목록에서 제외', ic: 'x', danger: true, data: { act: 'ignore', path } });
  showMenu(anchor, items);
}

function showAddMenu(anchor) {
  showMenu(anchor, [
    { label: '폴더 추가…', ic: 'folder', data: { act: 'add-folder' } },
    { label: 'GitHub에서 내 저장소 가져오기…', ic: 'down', data: { act: 'clone-open' } },
    '-', { label: '저장소 다시 스캔', ic: 'search', data: { act: 'scan' } },
  ]);
}

/* ============================================================ 메뉴 · 대화상자 · 토스트 */
function showMenu(anchor, items) {
  const root = $('#menu-root');
  setHtml(root, html`<div class="menu" role="menu">${items.map(it => it === '-' ? html`<hr>` :
    html`<button role="menuitem" class="${it.danger ? 'danger' : ''}" ${raw(Object.entries(it.data).map(([k, v]) => `data-${k}="${esc(v)}"`).join(' '))}>${it.ic ? icon(it.ic, 16) : ''}${it.label}</button>`)}</div>`);
  const m = $('.menu', root), a = anchor.getBoundingClientRect();
  m.style.left = Math.max(8, Math.min(a.right - m.offsetWidth, innerWidth - m.offsetWidth - 8)) + 'px';
  m.style.top = (a.bottom + m.offsetHeight + 12 > innerHeight ? Math.max(8, a.top - m.offsetHeight - 4) : a.bottom + 4) + 'px';
}
const closeMenu = () => { $('#menu-root').innerHTML = ''; };

let modalDone = null;
function openModal(inner, wide = false) {
  setHtml($('#modal-root'), html`<div class="backdrop" data-modal="bg"><div class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true">${inner}</div></div>`);
  const f = $('#modal-root [autofocus]'); if (f) f.focus();
}
function closeModal(result = false) {
  $('#modal-root').innerHTML = ''; S.clone = null; S.commit = null;
  if (modalDone) { const d = modalDone; modalDone = null; d(result); }
}
function confirmDialog({ title, body, tips, ok = '확인', cancel = '취소', icon: ic = 'info', tone = 't-blue' }) {
  return new Promise(resolve => {
    modalDone = resolve;
    openModal(html`
      <div class="mhead"><div class="ico ${tone}">${icon(ic, 20)}</div><div><h2>${title}</h2><div class="sub">${body}</div></div></div>
      ${tips ? html`<div class="tips">${tips.map(t => html`<div>${icon('check', 16)}<span>${t}</span></div>`)}</div>` : ''}
      <div class="mfoot"><button class="btn" data-modal="cancel">${cancel}</button><button class="btn primary" data-modal="ok" autofocus>${ok}</button></div>`);
  });
}

let toastSeq = 0;
function toast(kind, text, { undo = null, sticky = false } = {}) {
  const id = 'toast' + (++toastSeq), root = $('#toast-root');
  const ic = { ok: 'check', warn: 'warn', info: 'info' }[kind] || 'info';
  root.insertAdjacentHTML('beforeend', html`<div class="toast ${kind}" id="${id}" role="status"><span class="ti">${icon(ic, 18)}</span><span class="m">${text}</span>
    ${undo ? html`<button data-act="toast-undo" data-id="${undo}" data-toast="${id}">되돌리기</button>` : ''}<button class="x" data-act="toast-close" data-toast="${id}" aria-label="알림 닫기">${icon('x', 16)}</button></div>`.s);
  if (!sticky) setTimeout(() => $('#' + id)?.remove(), undo ? 10000 : 6000);
}

/* ============================================================ 이력 */
function mountHistory() {
  S.undoAsk = null;
  setHtml($('#main'), html`<div class="page"><header class="page-head"><div class="grow"><h1>이력</h1><p>최신화·병합·커밋은 직전 상태로 되돌릴 수 있어요(푸시 전까지). 푸시는 되돌리지 않아요. 커밋하지 않은 내 수정은 보존됩니다.</p></div></header><div class="scroll" id="hist"><div class="muted">불러오는 중…</div></div></div>`);
  loadHistory();
}
async function loadHistory() {
  S.historyRev = S.data ? S.data.historyRev : 0;
  try { S.history = (await api('history')).items; } catch (e) { S.history = []; toast('warn', e.message); }
  renderHistory();
}
const KIND_LABEL = { main: 'main 최신화', branch: '브랜치 최신화', switch: 'main 전환', commit: '커밋', push: '푸시', merge: '병합해서 받기' };
const KIND_ICON = { branch: 'branch', commit: 'commit', push: 'up', merge: 'merge' };
const KIND_TONE = { branch: 't-violet', commit: 't-green', push: 't-violet', merge: 't-amber' };
/** 이력 한 줄의 둘째 줄(무엇이 어떻게 바뀌었는지). */
function histDetail(e) {
  const hash = h => html`<span class="mono" style="font-size:12px">${h.slice(0, 7)}</span>`;
  if (e.kind === 'commit') return html`${hash(e.to)} · ${e.message || ''}${e.files ? ` · 파일 ${e.files}개` : ''}`;
  if (e.kind === 'push') return html`${e.commits || 0}커밋 → <span class="mono" style="font-size:12px">${e.remote || ''}</span>${e.new ? ' (새 브랜치)' : ''} · ${hash(e.to)}`;
  if (e.kind === 'merge') return html`${hash(e.from)} → ${hash(e.to)} · 원격 ${e.commits || 0}커밋을 합쳤어요`;
  return e.from !== e.to ? html`${hash(e.from)} → ${hash(e.to)} · ${e.commits || 0}커밋` : '브랜치만 전환됐어요';
}
/** 되돌리기 확인 문구. */
function histAsk(e) {
  const h = html`<span class="mono" style="font-size:12px">${e.from.slice(0, 7)}</span>`;
  if (e.kind === 'commit') return html`${e.name}의 커밋을 취소할까요? 커밋했던 변경 내용은 지우지 않고, 커밋 전 상태(스테이징됨)로 남겨요.`;
  if (e.kind === 'merge') return html`${e.name}의 병합을 취소하고 ${h} 시점으로 돌릴까요? 원격 커밋은 다시 '받을 커밋'으로 돌아가요.`;
  return html`${e.name}을(를) ${h} 시점으로 되돌릴까요? 최신화로 받은 파일이 이전 버전으로 돌아가요.`;
}
function dayLabel(t) {
  const d = new Date(), pad = n => String(n).padStart(2, '0'), ymd = x => `${x.getFullYear()}-${pad(x.getMonth() + 1)}-${pad(x.getDate())}`;
  const y = new Date(d); y.setDate(d.getDate() - 1);
  return { [ymd(d)]: '오늘', [ymd(y)]: '어제' }[t.slice(0, 10)] || t.slice(0, 10);
}
function renderHistory() {
  const el = $('#hist'); if (!el) return;
  const items = S.history || [];
  if (!items.length) return patchHtml(el, html`<div class="empty">아직 이력이 없어요. 최신화·커밋·푸시·병합을 하면 여기에 기록돼요.</div>`);
  const groups = [];
  items.forEach(e => { const l = dayLabel(e.time); (groups.find(g => g.l === l) || (groups.push({ l, items: [] }), groups[groups.length - 1])).items.push(e); });
  patchHtml(el, html`<div class="hist">${groups.map(g => html`<div class="hgroup"><div class="gt">${g.l}</div>${g.items.map(histRow)}</div>`)}
    <div class="muted" style="font-size:12.5px">이력은 최근 200개까지 보관해요.</div></div>`);
}
function histRow(e) {
  const tone = e.kind === 'push' ? 't-violet' : e.undone || !e.canUndo ? 't-gray' : KIND_TONE[e.kind] || 't-blue';
  const moved = histDetail(e);
  const label = e.switched_from && e.kind === 'main' ? 'main으로 전환 후 최신화' : KIND_LABEL[e.kind] || e.kind;
  const back = e.switched_from ? html` · 되돌리면 <span class="mono" style="font-size:12px">${e.switched_from}</span> 브랜치로 돌아와요` : '';
  const action = e.undone ? html`<span class="chip">되돌림</span>` : e.canUndo ? html`<button class="btn sm" data-act="undo-ask" data-id="${e.id}">${icon('undo', 15)}되돌리기</button>` : html`<span class="why">${e.why}</span>`;
  const open = S.undoAsk === e.id;
  return html`<div class="hrow ${e.undone || !e.canUndo ? 'done' : ''} ${open ? 'open' : ''}"><div class="top">
      <span class="ico ${tone}">${icon(KIND_ICON[e.kind] || 'down', 18)}</span>
      <div class="body"><div class="l1"><b>${e.name}</b><span class="muted" style="font-size:13px">${label}</span>${['branch', 'commit', 'push', 'merge'].includes(e.kind) ? html`<span class="chip mono violet">${e.branch}</span>` : ''}</div><div class="l2">${moved}${back}</div></div>
      <span class="time">${hhmm(e.time)}</span>${action}</div>
    ${open ? html`<div class="confirm"><div class="grow">${histAsk(e)}</div>
      <button class="btn sm" data-act="undo-cancel">취소</button><button class="btn sm primary" data-act="undo-do" data-id="${e.id}">되돌리기</button></div>` : ''}</div>`;
}

/* ============================================================ 설정 */
async function mountSettings() {
  setHtml($('#main'), html`<div class="page"><header class="page-head"><div class="grow"><h1>설정</h1><p>설정은 이 PC의 AppData\\AutoGit 폴더에 저장돼요.</p></div></header><div class="scroll" id="set"><div class="muted">불러오는 중…</div></div></div>`);
  try { S.settings = await api('settings'); } catch (e) { return toast('warn', e.message); }
  if (S.data && S.data.task && S.data.task.registered) S.interval = S.data.task.minutes;
  renderSettings();
}
const sw = (on, act, label) => html`<button class="switch" role="switch" aria-checked="${on ? 'true' : 'false'}" aria-label="${label}" data-act="${act}"><i></i></button>`;
function renderSettings() {
  const c = S.settings, el = $('#set'); if (!el || !c) return;
  setHtml(el, html`<div class="col">
    <div class="card" id="task-block"></div>
    <div class="card">
      <div class="card-head"><div class="grow"><h3>스캔할 폴더</h3><div class="desc">이 아래에 있는 Git 저장소를 모두 찾아요.</div></div><button class="btn sm" data-act="root-add">${icon('plus', 15)}폴더 추가</button></div>
      ${c.roots.map((p, i) => html`<div class="pathrow">${icon('folder', 16)}<span class="p">${p}</span><button class="btn icon ghost sm" data-act="root-del" data-i="${i}" aria-label="${p} 삭제">${icon('x', 15)}</button></div>`)}
      ${c.roots.length ? '' : html`<div class="muted">스캔할 폴더가 없어요. 폴더를 추가해 주세요.</div>`}
      <div class="inline"><span class="lab">탐색 깊이</span><div class="stepper"><button data-act="depth" data-d="-1" aria-label="깊이 줄이기">−</button><span>${c.maxDepth}</span><button data-act="depth" data-d="1" aria-label="깊이 늘리기">+</button></div><span class="muted" style="font-size:12.5px">폴더 단계</span>
        <div style="flex:1"></div><span style="font-size:13px;color:var(--ink2)">프로그램을 켤 때 자동으로 전체 확인</span>${sw(c.autoCheck, 'autocheck', '프로그램을 켤 때 자동으로 전체 확인')}</div>
      ${S.rootsDirty ? html`<div class="notice"><span class="grow">스캔 설정이 바뀌었어요. 다시 스캔하면 반영돼요.</span><button class="btn sm primary" data-act="scan-now">지금 스캔</button></div>` : ''}
    </div>
    <div class="card"><div><h3>목록에서 제외한 저장소</h3><div class="desc">폴더는 삭제되지 않아요. 다시 포함하면 목록에 돌아옵니다.</div></div>
      ${c.ignored.length ? c.ignored.map(p => html`<div class="pathrow"><span class="p">${p}</span><button class="btn sm" data-act="ignored-restore" data-path="${p}">다시 포함</button></div>`) : html`<div class="muted">제외한 저장소가 없어요.</div>`}</div>
    ${langCardHtml()}
    ${aiCardHtml()}
    <div class="card"><div class="card-head"><div class="grow"><h3>바탕화면 바로가기</h3><div class="desc">더블클릭 한 번으로 AutoGit을 열어요.</div></div><button class="btn sm" data-act="shortcut">바로가기 만들기</button></div></div>
    <div class="card"><div class="card-head"><div class="grow"><h3>문제 해결</h3><div class="desc">오류가 생기면 이 로그 파일에 기록돼요. 원인을 찾을 때 열어 보세요.</div>
      <div class="mono muted" style="font-size:12px;margin-top:6px;word-break:break-all">${c.logPath}</div></div><button class="btn sm" data-act="open-log">로그 열기</button></div></div>
  </div>`);
  updateSettingsTask();
}
function updateSettingsTask() {
  const el = $('#task-block'); if (!el || !S.data) return;
  const t = S.data.task, on = !!(t && t.registered), min = on ? t.minutes : S.interval;
  patchHtml(el, html`
    <div class="card-head"><div class="grow"><h3>백그라운드 자동 확인</h3><div class="desc">프로그램을 켜 두지 않아도 확인하고, 뒤처진 저장소가 새로 생기면 알려줘요. 코드는 자동으로 바꾸지 않아요.</div></div>${sw(on, 'task-toggle', '백그라운드 자동 확인')}</div>
    <div class="inline"><span class="lab">확인 주기</span><div class="seg" role="group" aria-label="확인 주기">${[30, 60, 180, 360].map(m => html`<button class="${min === m ? 'on' : ''}" data-act="interval" data-v="${m}">${fmtMinutes(m)}</button>`)}</div>
      <div style="flex:1"></div><button class="btn sm" data-act="notify-test">${icon('bell', 15)}테스트 알림</button></div>
    <div class="muted" style="font-size:12.5px;display:flex;align-items:center;gap:8px"><span class="dot ${on ? 'on' : ''}"></span>${t == null ? '상태를 확인하는 중…' : on ? html`Windows 작업 스케줄러에 등록됨 · ${fmtMinutes(t.minutes)}마다${S.data.lastBackgroundCheck ? ` · 마지막 확인 ${hhmm(S.data.lastBackgroundCheck)}` : ''}` : '등록되지 않았어요. 스위치를 켜면 등록해요.'}</div>`);
}
async function saveSettings(patch, dirty = false) {
  try { S.settings = await api('settings', patch); if (dirty) S.rootsDirty = true; renderSettings(); pollNow(); }
  catch (e) { toast('warn', e.message); }
}
async function registerTask(minutes) {
  const ok = await confirmDialog({
    title: '자동 확인을 켤까요?',
    body: `Windows 작업 스케줄러에 'AutoGit-Check' 작업을 등록합니다.`,
    tips: [`로그온할 때와 ${fmtMinutes(minutes)}마다 창 없이 저장소를 확인해요.`, '업데이트가 필요한 저장소가 새로 생기면 알림만 띄워요. 코드를 자동으로 바꾸지 않아요.', '여기서 언제든 끌 수 있어요.'],
    ok: '켜기', icon: 'bell', tone: 't-blue',
  });
  if (!ok) return;
  const d = await post('task_register', { minutes });
  if (d) toast('ok', `자동 확인을 켰어요: ${d.description}`);
}


/* ---------- 커밋 메시지 추천 언어 ---------- */
const SUG_LANGS = [['auto', '자동 (저장소 말투)'], ['ko', '한국어'], ['en', 'English']];
function langCardHtml() {
  const v = (S.settings && S.settings.suggestLang) || 'auto';
  return html`<div class="card"><div class="card-head"><div class="grow"><h3>커밋 메시지 추천 언어</h3>
    <div class="desc">기본 추천과 AI 추천이 쓰는 언어예요. '자동'은 이 저장소의 최근 커밋 제목이 쓰는 언어를 따라가요(영어 기록이 많으면 영어로 나와요).</div></div></div>
    <div class="inline"><div class="seg" role="group" aria-label="추천 언어">${SUG_LANGS.map(([k, label]) => html`<button class="${v === k ? 'on' : ''}" data-act="sug-lang-set" data-v="${k}">${label}</button>`)}</div></div></div>`;
}
/** 커밋 창에서 바로 언어를 바꾼다: 설정에 저장하고 추천을 다시 만든다. */
async function setSuggestLang(v) {
  try { await api('settings', { suggestLang: v }); } catch (e) { return toast('warn', e.message); }
  if (S.data && S.data.config) S.data.config.suggestLang = v;  // 화면에 바로 반영(곧 폴링으로도 갱신된다)
  const C = S.commit;
  if (C) { C.ai = null; C.sug = null; renderSuggest(); scheduleSuggest(0); }
  pollNow();
}

/* ---------- AI 커밋 메시지 추천 설정 (선택 · 기본 꺼짐) ---------- */
function aiCardHtml() {
  const ai = S.settings && S.settings.ai; if (!ai) return '';
  const keyText = { env: `환경변수 ${ai.keyEnv} 사용 중 (앱에 저장한 키보다 우선해요)`, saved: '이 PC에 암호화해 저장됨 (이 Windows 계정에서만 풀 수 있어요)', '': `${ai.label} 키가 없어요` }[ai.keySource];
  return html`<div class="card" id="ai-card">
    <div class="card-head"><div class="grow"><h3>AI 커밋 메시지 추천 <span class="chip violet">선택</span></h3>
      <div class="desc">켜면 커밋 창에 추천받기 버튼(<b>'${ai.short}로 추천받기'</b>)이 생겨요. 그 버튼을 누를 때만, 고른 파일의 변경 내용 일부가 <b>${ai.label}</b> 서버(<b>${ai.destination}</b>)로 전송돼요. 자동으로 보내지 않고, 끄면 아무것도 전송되지 않아요.</div></div>
      ${sw(ai.enabled, 'ai-toggle', 'AI 커밋 메시지 추천')}</div>
    <div class="inline"><span class="lab">AI 제공자</span>
      <select class="field" data-act="ai-provider" style="flex:1;width:auto" aria-label="AI 제공자">${ai.providers.map(p => html`<option value="${p.id}" ${p.id === ai.provider ? 'selected' : ''}>${p.label}</option>`)}</select></div>
    ${ai.sdk ? '' : html`<div class="cwarn">Claude 추천에는 Anthropic SDK가 필요해요. 명령 프롬프트에서 <span class="mono">pip install anthropic</span> 을 실행한 뒤 AutoGit을 다시 시작하세요.</div>`}
    <div class="inline"><span class="lab">API 키</span>
      <input class="field" id="ai-key" type="password" autocomplete="off" spellcheck="false" style="flex:1" ${ai.canStoreKey ? '' : 'disabled'}
        placeholder="${ai.canStoreKey ? `${ai.keyHint} (붙여 넣고 저장)` : '이 PC에서는 환경변수만 쓸 수 있어요'}" aria-label="${ai.label} API 키">
      <button class="btn sm" data-act="ai-key-save" ${ai.canStoreKey ? '' : 'disabled'}>저장</button>
      ${ai.keySource === 'saved' ? html`<button class="btn sm" data-act="ai-key-del">삭제</button>` : ''}</div>
    <div class="muted" style="font-size:12.5px">${keyText} · 키는 제공자마다 따로 보관해요.</div>
    <div class="inline"><span class="lab">모델</span>
      <input class="field" data-act="ai-model" list="ai-models" value="${ai.model}" spellcheck="false" autocomplete="off" style="flex:1" aria-label="${ai.label} 모델 이름">
      <datalist id="ai-models">${ai.models.map(m => html`<option value="${m.id}" label="${m.label}"></option>`)}</datalist>
      <button class="btn sm" data-act="ai-test">연결 테스트</button></div>
    <div class="muted" style="font-size:12.5px">모델 이름은 제공자가 자주 바꿔요. 목록에 없는 이름도 직접 입력할 수 있고(입력 후 Enter), 비우면 기본 모델로 돌아가요. 바꾼 뒤에는 '연결 테스트'로 확인하세요.</div>
    <div class="muted" style="font-size:12.5px">보내는 것: 고른 파일의 변경 내용(최대 약 3만 자), 파일 이름, 최근 커밋 제목, 브랜치 이름. 보내지 않는 것: .env·키 파일 같은 민감한 이름의 파일 내용, 비밀로 보이는 줄(가려서 보냄), 저장소 경로, 이름·이메일. 사용 요금은 내 ${ai.label} 계정에 청구돼요.</div>
  </div>`;
}
async function saveAi(patch) {
  try { S.settings = await api('ai_settings', patch); renderSettings(); pollNow(); return true; }
  catch (e) { toast('warn', e.message, { sticky: true }); renderSettings(); return false; }
}
async function onAiProvider(provider) {
  const was = S.settings.ai.enabled;
  if (await saveAi({ provider }) && was && !S.settings.ai.enabled) toast('info', '제공자를 바꿔서 AI 추천을 껐어요. 전송 대상이 달라졌으니 내용을 확인한 뒤 다시 켜 주세요.', { sticky: true });
}
async function toggleAi() {
  const ai = S.settings.ai;
  if (ai.enabled) return saveAi({ enabled: false });
  const ok = await confirmDialog({
    title: 'AI 커밋 메시지 추천을 켤까요?',
    body: html`커밋 창에서 <b>'${ai.short}로 추천받기'를 누를 때만</b> 변경 내용 일부가 <b>${ai.label}</b> 서버(<b>${ai.destination}</b>)로 전송돼요.`,
    tips: ['보내는 것: 고른 파일의 변경 내용(최대 약 3만 자), 파일 이름, 최근 커밋 제목, 브랜치 이름.',
      '보내지 않는 것: .env·키 파일 같은 민감한 이름의 파일 내용, 비밀로 보이는 줄(가려서 보냄), 저장소 경로, 이름·이메일.',
      `자동으로 보내지 않아요. 사용 요금은 내 ${ai.label} 계정에 청구되고, 끄면 아무것도 전송되지 않아요.`],
    ok: '켜기', icon: 'sparkle', tone: 't-violet',
  });
  if (ok) await saveAi({ enabled: true });
}
async function saveAiKey() {
  const input = $('#ai-key'), key = input ? input.value.trim() : '';
  if (!key) return toast('info', '저장할 API 키를 입력창에 붙여 넣어 주세요.');
  if (await saveAi({ key })) toast('ok', 'API 키를 암호화해 저장했어요.');
  else if ($('#ai-key')) $('#ai-key').value = '';  // 실패해도 화면에 키를 남겨 두지 않는다
}
async function deleteAiKey() {
  const ok = await confirmDialog({ title: '저장한 API 키를 삭제할까요?', body: '이 PC에 저장해 둔 키만 지워요. 환경변수의 키는 그대로예요. 쓸 수 있는 키가 없어지면 AI 추천은 꺼져요.', ok: '삭제', icon: 'x', tone: 't-gray' });
  if (ok && await saveAi({ key: '' })) toast('ok', '저장한 API 키를 삭제했어요.');
}
async function testAi() {
  toast('info', '연결을 확인하는 중…');
  try { const d = await api('ai_test', {}); toast(d.ok ? 'ok' : 'warn', d.message, { sticky: !d.ok }); }
  catch (e) { toast('warn', e.message, { sticky: true }); }
}

/* ============================================================ 변경 내용(diff) */
async function mountDiff() {
  const path = S.route.q.get('path') || '';
  S.diff = { path, files: [], sel: null, mode: 0, text: '', loading: true, q: '', row: null };
  setHtml($('#main'), html`<div class="muted" style="padding:24px">불러오는 중…</div>`);
  try {
    const d = await api('detail?path=' + encodeURIComponent(path));
    Object.assign(S.diff, { row: d.row, files: d.files, total: d.filesTotal, sel: d.files[0] ? d.files[0].path : null });
  } catch (e) { toast('warn', e.message); location.hash = '#/repos'; return; }
  renderDiff(); loadDiff();
}
async function loadDiff() {
  const D = S.diff; if (!D || !D.sel) { if (D) { D.text = ''; D.loading = false; renderDiffBody(); } return; }
  D.loading = true; renderDiffBody();
  const key = D.sel + '|' + D.mode; D.key = key;
  try {
    const d = await api(`diff?path=${encodeURIComponent(D.path)}&file=${encodeURIComponent(D.sel)}&mode=${D.mode}`);
    if (D.key === key) { D.text = d.text; D.loading = false; renderDiffBody(); }
  } catch (e) { if (D.key === key) { D.text = e.message; D.loading = false; renderDiffBody(); } }
}
function renderDiff() {
  const D = S.diff, r = D.row, p = D.path;
  setHtml($('#main'), html`
    <div class="diffbar"><a class="btn icon" href="#/repos" aria-label="저장소 목록으로">${icon('back')}</a>
      <div class="grow"><div class="tt">${r.name} · 변경 내용</div><div class="muted" style="font-size:13px">${r.base || 'main'}과 다른 파일 ${r.changed}개</div></div>
      <div class="seg" role="group" aria-label="비교 방식"><button data-act="diff-mode" data-v="0" class="${D.mode === 0 ? 'on' : ''}">내 폴더 ↔ main</button><button data-act="diff-mode" data-v="1" class="${D.mode === 1 ? 'on' : ''}" ${r.behind ? '' : 'disabled'}>받아올 변경</button></div>
      ${r.canUpdate && !r.busy ? html`<button class="btn primary" data-act="update" data-kind="main" data-path="${p}">최신화</button>` : ''}</div>
    <div class="split"><div class="flist"><label class="search" style="width:auto">${icon('search', 15)}<input id="fq" type="text" placeholder="파일 이름 검색" aria-label="파일 검색" autocomplete="off"></label><div class="items" id="fitems"></div></div>
      <div class="dview" id="dview"></div></div>`);
  $('#fq').addEventListener('input', e => { D.q = e.target.value.trim().toLowerCase(); renderDiffList(); });
  renderDiffList(); renderDiffBody();
}
function renderDiffList() {
  const D = S.diff, el = $('#fitems'); if (!el) return;
  const list = D.files.filter(f => !D.q || f.path.toLowerCase().includes(D.q));
  patchHtml(el, html`${list.map(f => html`<button class="fitem ${f.path === D.sel ? 'on' : ''}" data-act="diff-file" data-f="${f.path}">${kindHtml(f.kind)}<span class="p">${f.path}</span></button>`)}
    ${D.total > D.files.length ? html`<div class="muted" style="padding:8px 10px;font-size:12.5px">…외 ${D.total - D.files.length}개는 목록에 담지 않았어요</div>` : ''}
    ${!list.length ? html`<div class="muted" style="padding:8px 10px;font-size:13px">표시할 파일이 없어요.</div>` : ''}`);
}
function parseDiff(text) {
  const out = []; let o = 0, n = 0;
  for (const line of text.split('\n')) {
    if (/^(diff --git|index |--- |\+\+\+ |new file|deleted file|similarity|old mode|new mode)/.test(line)) continue;
    const m = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (m) { o = +m[1]; n = +m[2]; out.push({ t: 'hunk', text: line }); }
    else if (line.startsWith('+')) out.push({ t: 'add', n: n++, text: line.slice(1) });
    else if (line.startsWith('-')) out.push({ t: 'del', o: o++, text: line.slice(1) });
    else if (line.startsWith(' ')) out.push({ t: 'ctx', o: o++, n: n++, text: line.slice(1) });
    else if (line.trim()) out.push({ t: 'meta', text: line });
  }
  return out;
}
function renderDiffBody() {
  const D = S.diff, el = $('#dview'); if (!el) return;
  if (!D.sel) return patchHtml(el, html`<div class="muted" style="padding:24px">표시할 파일이 없어요.</div>`);
  const lines = D.loading ? [{ t: 'meta', text: '불러오는 중…' }] : parseDiff(D.text);
  const add = lines.filter(l => l.t === 'add').length, del = lines.filter(l => l.t === 'del').length;
  patchHtml(el, html`<div class="dh"><span class="p">${D.sel}</span>${add ? html`<span class="chip ok">+${add}</span>` : ''}${del ? html`<span class="chip bad">−${del}</span>` : ''}</div>
    <div class="help">${D.mode ? '− 줄은 지금 내 파일, + 줄은 받게 될 내용이에요.' : `− 줄은 ${D.row.base || 'main'}, + 줄은 내 폴더예요.`}</div>
    <div class="code">${lines.map(l => l.t === 'hunk' ? html`<div class="dl hunk"><span class="g"></span><span class="g"></span><span class="s"></span><span class="t">${l.text}</span></div>`
      : l.t === 'meta' ? html`<div class="dl meta"><span class="g"></span><span class="g"></span><span class="s"></span><span class="t">${l.text}</span></div>`
      : html`<div class="dl ${l.t}"><span class="g">${l.o ?? ''}</span><span class="g">${l.n ?? ''}</span><span class="s">${l.t === 'add' ? '+' : l.t === 'del' ? '−' : ''}</span><span class="t">${l.text}</span></div>`)}</div>`);
}

/* ============================================================ 첫 실행(스캔 중) */
function mountFirstRun() {
  setHtml($('#main'), html`<div class="firstrun"><div class="box" id="fr"></div></div>`);
  if (S.data) updateFirstRun();
}
function updateFirstRun() {
  const el = $('#fr'); if (!el) return;
  const d = S.data;
  const rowsHtml = d.rows.map(r => {
    const ui = STATE_UI[r.state] || STATE_UI.checking;
    const done = r.state !== 'checking' && !r.busy;
    const chip = !done ? html`<span class="muted" style="font-size:12.5px">GitHub와 비교 중…</span>` :
      r.state === 'synced' ? html`<span class="chip ok">main과 동일</span>` : r.state === 'behind' ? html`<span class="chip accent">업데이트 필요</span>` : r.state === 'dirty' ? html`<span class="chip warn">수정 있음</span>` : r.state === 'error' ? html`<span class="chip bad">확인 실패</span>` : html`<span class="chip">${r.statusText}</span>`;
    return html`<div class="frow"><span class="ico ${done ? ui.tone : ''}">${done ? icon(ui.icon, 14) : icon('spinner', 20, 'spin')}</span><div class="b"><b>${r.name}</b><span class="mono">${r.path}</span></div>${chip}</div>`;
  });
  patchHtml(el, html`
    <div class="hero"><div class="big t-blue">${icon('search', 30)}</div><h1>내 PC에서 Git 저장소를 찾고 있어요</h1>
      <div class="muted">처음 한 번만 찾아요. 저장소 안쪽과 숨김 폴더는 건너뛰고, 나중에 설정에서 폴더를 바꿀 수 있어요.</div></div>
    <div><div class="bar" style="height:8px;margin:0"><i style="width:46%"></i></div>
      <div style="display:flex;justify-content:space-between;font-size:13px;color:var(--muted);margin-top:8px"><span>폴더 ${d.scan.dirs.toLocaleString()}개 검사</span><span>저장소 ${d.scan.found}개 발견</span></div></div>
    ${d.rows.length ? html`<div class="found">${rowsHtml}</div>` : ''}
    <div style="display:flex;justify-content:center"><button class="btn" data-act="scan-cancel">스캔 중지</button></div>`);
}

/* ============================================================ GitHub 에서 가져오기 */
async function openClone() {
  S.clone = { loading: true, ok: false, why: '', missing: [], sel: new Set(), extra: false, dest: '', total: 0, unchecked: 0, started: false };
  renderClone();
  try {
    const d = await api('github_missing');
    Object.assign(S.clone, { loading: false, ok: d.ok, why: d.why || '', missing: d.missing || [], total: d.total || 0, unchecked: d.unchecked || 0 });
    if (!S.clone.dest) S.clone.dest = d.dest || '';
  } catch (e) { Object.assign(S.clone, { loading: false, ok: false, why: e.message }); }
  renderClone();
}
function renderClone() {
  const c = S.clone; if (!c) return;
  const list = c.missing.filter(r => c.extra || (!r.isArchived && !r.isFork));
  let body;
  if (c.loading) body = html`<div class="muted" style="padding:20px 0">GitHub에서 저장소 목록을 가져오는 중…</div>`;
  else if (!c.ok) body = html`<div class="callout bad" style="margin:0">${icon('alert', 18)}<div><b>가져오지 못했어요</b>${c.why}</div></div>`;
  else body = html`<div class="muted" style="font-size:13px">GitHub 저장소 ${c.total}개 중 이 PC 목록에 없는 것 ${list.length}개예요.${c.unchecked ? ` (확인 실패한 로컬 저장소 ${c.unchecked}개는 비교에서 빠져, 이미 있는 저장소가 보일 수 있어요)` : ''}</div>
    <label style="display:flex;gap:8px;align-items:center;font-size:13px"><input type="checkbox" data-act="clone-extra" ${c.extra ? 'checked' : ''}>보관됨(archived)·포크 저장소도 보기</label>
    <div class="pick">${list.length ? list.map(r => html`<label class="pickrow"><input type="checkbox" data-act="clone-pick" data-url="${r.url}" ${c.sel.has(r.url) ? 'checked' : ''}><div class="b"><b>${r.nameWithOwner}</b> ${r.isPrivate ? html`<span class="chip">비공개</span>` : ''}${r.isArchived ? html` <span class="chip warn">보관됨</span>` : ''}${r.isFork ? html` <span class="chip">포크</span>` : ''}<div>${(r.pushedAt || '').slice(0, 10)} · ${r.description || '설명 없음'}</div></div></label>`) : html`<div class="muted" style="padding:16px">가져올 저장소가 없어요.</div>`}</div>
    <div><div style="font-size:13px;font-weight:500;margin-bottom:6px">저장할 폴더</div><div class="inline"><input class="field" id="clone-dest" value="${c.dest}" aria-label="저장할 폴더"><button class="btn" data-act="clone-browse">찾아보기…</button></div></div>
    <div class="logbox" id="clone-log" ${c.started ? '' : 'hidden'}></div>`;
  openModal(html`
    <div class="mhead"><div class="ico t-blue">${icon('down', 20)}</div><div><h2>GitHub에서 내 저장소 가져오기</h2><div class="sub">로그인한 GitHub 계정의 저장소 중 이 PC에 없는 것을 clone해요.</div></div></div>
    <div class="mbody" style="display:flex;flex-direction:column;gap:12px">${body}</div>
    <div class="mfoot"><button class="btn" data-modal="cancel">닫기</button>${c.ok ? html`<button class="btn primary" id="clone-go" data-act="clone-go" ${c.sel.size ? '' : 'disabled'}>선택한 ${c.sel.size}개 가져오기</button>` : ''}</div>`, true);
  updateCloneProgress();
}
function updateCloneProgress() {
  const c = S.clone, d = S.data; if (!c || !d) return;
  const log = $('#clone-log'), go = $('#clone-go');
  if (log && c.started) { log.hidden = false; log.textContent = d.clone.lines.join('\n'); log.scrollTop = log.scrollHeight; }
  if (go) go.disabled = !c.sel.size || d.clone.active;
  if (c.started && !d.clone.active && !c.refreshed) { c.refreshed = true; api('github_missing').then(x => { if (S.clone) { c.missing = x.missing || []; c.sel.clear(); renderClone(); } }).catch(() => {}); }
}

/* ============================================================ 이벤트 */
document.addEventListener('click', async e => {
  const modal = e.target.closest('[data-modal]');
  if (modal && (modal.dataset.modal !== 'bg' || e.target === modal)) {  // 배경(bg)은 배경 자체를 눌렀을 때만 닫기
    return closeModal(modal.dataset.modal === 'ok');
  }
  if (!e.target.closest('.menu') && !e.target.closest('[data-act="more"],[data-act="add-menu"]')) closeMenu();
  const el = e.target.closest('[data-act]');
  if (el && !(el.tagName === 'INPUT')) return handleAct(el);
  const row = e.target.closest('.row[data-path]');
  if (row) selectRepo(row.dataset.path);
});
document.addEventListener('change', e => {
  const el = e.target.closest('[data-act]'); if (!el) return;
  const c = S.clone;
  if (el.dataset.act === 'clone-extra' && c) { c.extra = el.checked; renderClone(); }
  if (el.dataset.act === 'clone-pick' && c) { el.checked ? c.sel.add(el.dataset.url) : c.sel.delete(el.dataset.url); updateCloneProgress(); }
  if (el.dataset.act === 'sug-lang') setSuggestLang(el.value);
  if (el.dataset.act === 'ai-provider') onAiProvider(el.value);
  if (el.dataset.act === 'ai-model') saveAi({ model: el.value.trim() });
  const C = S.commit;
  if (el.dataset.act === 'commit-pick' && C) { el.checked ? C.sel.add(el.dataset.f) : C.sel.delete(el.dataset.f); updateCommitUi(); scheduleSuggest(); }
  if (el.dataset.act === 'commit-all' && C) {
    C.sel = new Set(el.checked ? C.files.filter(f => f.kind !== 'conflict').map(f => f.path) : []);
    document.querySelectorAll('#modal-root [data-act="commit-pick"]').forEach(b => { b.checked = C.sel.has(b.dataset.f); });
    updateCommitUi(); scheduleSuggest();
  }
});
document.addEventListener('input', e => {
  if (e.target.id === 'clone-dest' && S.clone) S.clone.dest = e.target.value;
  if (e.target.id === 'cmsg' && S.commit) { S.commit.msg = e.target.value; S.drafts[S.commit.path] = e.target.value; updateCommitUi(); }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    if ($('#modal-root').firstChild) return closeModal(false);
    if ($('#menu-root').firstChild) return closeMenu();
    if (S.selected) { S.selected = null; updateRepos(); }
  } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && e.target.id === 'cmsg') { e.preventDefault(); doCommit(false); }  // Ctrl+Enter = 커밋
  else if (e.key === 'F5') { e.preventDefault(); post('check_all'); }
  else if (e.key === 'f' && (e.ctrlKey || e.metaKey) && $('#q')) { e.preventDefault(); $('#q').focus(); $('#q').select(); }
  else if ((e.key === 'Enter' || e.key === ' ') && e.target.matches && e.target.matches('.row[data-path]')) { e.preventDefault(); selectRepo(e.target.dataset.path); }
});

async function handleAct(el) {
  const a = el.dataset.act, p = el.dataset.path;
  closeMenu();
  switch (a) {
    case 'update': return actUpdate(p, el.dataset.kind);
    case 'update-all': return actUpdateAll();
    case 'commit': return openCommit(p);
    case 'commit-sug': return applySuggestion(+el.dataset.i, el.dataset.src);
    case 'commit-ai': return doAiSuggest();
    case 'ai-settings': closeModal(false); location.hash = '#/settings'; return;
    case 'sug-lang-set': return saveSettings({ suggestLang: el.dataset.v });
    case 'ai-toggle': return toggleAi();
    case 'ai-key-save': return saveAiKey();
    case 'ai-key-del': return deleteAiKey();
    case 'ai-test': return testAi();
    case 'commit-go': return doCommit(false);
    case 'commit-go-push': return doCommit(true);
    case 'push': return actPush(p);
    case 'merge': return actMerge(p);
    case 'open': return actOpen(p, el.dataset.how);
    case 'more': return showRowMenu(el, p);
    case 'recheck': return post('check', { path: p });
    case 'ignore': return actIgnore(p);
    case 'check-all': return post('check_all');
    case 'add-menu': return showAddMenu(el);
    case 'add-folder': return actAddFolder();
    case 'scan': return post('scan');
    case 'scan-cancel': return post('scan_cancel');
    case 'clone-open': return openClone();
    case 'close-drawer': S.selected = null; return updateRepos();
    case 'filter': S.filter = el.dataset.v; return updateRepos();
    case 'toggle-synced': S.syncedOpen = !S.syncedOpen; return updateRepos();
    case 'commits-more': S.moreCommits = !S.moreCommits; return renderDrawer();
    case 'diff': if ($('#modal-root').firstChild) closeModal(false); location.hash = '#/diff?path=' + encodeURIComponent(p); return;
    case 'diff-mode': S.diff.mode = +el.dataset.v; renderDiff(); return loadDiff();
    case 'diff-file': S.diff.sel = el.dataset.f; renderDiffList(); return loadDiff();
    case 'toast-close': return $('#' + el.dataset.toast)?.remove();
    case 'toast-undo': $('#' + el.dataset.toast)?.remove(); return post('undo', { id: +el.dataset.id });
    case 'undo-ask': S.undoAsk = +el.dataset.id; return renderHistory();
    case 'undo-cancel': S.undoAsk = null; return renderHistory();
    case 'undo-do': S.undoAsk = null; renderHistory(); return post('undo', { id: +el.dataset.id });
    case 'autocheck': return saveSettings({ autoCheck: !S.settings.autoCheck });
    case 'depth': return saveSettings({ maxDepth: Math.max(2, Math.min(20, S.settings.maxDepth + (+el.dataset.d))) }, true);
    case 'root-del': return saveSettings({ roots: S.settings.roots.filter((_, i) => i !== +el.dataset.i) }, true);
    case 'root-add': { const d = await post('pick_folder', { title: '스캔할 폴더를 선택하세요' }); if (d && d.path && !S.settings.roots.includes(d.path)) saveSettings({ roots: [...S.settings.roots, d.path] }, true); return; }
    case 'ignored-restore': return saveSettings({ ignored: S.settings.ignored.filter(x => x !== p) });
    case 'scan-now': S.rootsDirty = false; renderSettings(); return post('scan');
    case 'open-log': return post('open_log');
    case 'shortcut': { const d = await post('shortcut'); if (d) toast('ok', `바탕화면에 바로가기를 만들었어요: ${d.path}`); return; }
    case 'notify-test': { const d = await post('notify_test'); if (d) toast('info', '테스트 알림을 보냈어요. 화면 오른쪽 아래를 확인하세요. 안 보이면 Windows 방해 금지가 켜져 있는지 확인해 보세요.'); return; }
    case 'interval': { const m = +el.dataset.v; S.interval = m; const reg = S.data.task && S.data.task.registered; if (reg) { const d = await post('task_register', { minutes: m }); if (d) toast('ok', `확인 주기를 ${fmtMinutes(m)}마다로 바꿨어요`); } else updateSettingsTask(); return; }
    case 'task-toggle': {
      if (S.data.task && S.data.task.registered) { const d = await post('task_unregister'); if (d) toast('info', '자동 확인을 껐어요.'); }
      else registerTask(S.interval);
      return;
    }
    case 'clone-browse': { const d = await post('pick_folder', { title: '저장할 폴더를 선택하세요', initial: S.clone ? S.clone.dest : '' }); if (d && d.path && S.clone) { S.clone.dest = d.path; $('#clone-dest').value = d.path; } return; }
    case 'clone-go': {
      const c = S.clone; if (!c || !c.sel.size) return;
      const items = c.missing.filter(r => c.sel.has(r.url)).map(r => ({ url: r.url, name: r.name }));
      c.started = true; c.refreshed = false;
      const d = await post('github_clone', { items, dest: c.dest.trim() });
      if (!d) c.started = false; else updateCloneProgress();
      return;
    }
  }
}

/* ============================================================ 화면 오류 보고 */
// Edge 앱 창에는 개발자 콘솔이 보이지 않으므로, 화면에서 난 오류를 서버 로그(autogit.log)로 보낸다.
let clientErrors = 0;
function reportClientError(message, source, stack) {
  if (clientErrors++ >= 20) return;  // 같은 오류가 반복돼도 20개까지만
  api('client_log', { message: String(message || ''), source: String(source || ''), stack: String(stack || '') }).catch(() => {});
}
window.addEventListener('error', e => reportClientError(e.message, `${e.filename}:${e.lineno}:${e.colno}`, e.error && e.error.stack));
window.addEventListener('unhandledrejection', e => {
  const r = e.reason;
  reportClientError('처리되지 않은 Promise 오류: ' + ((r && r.message) || r), '', r && r.stack);
});

/* ============================================================ 시작 */
window.addEventListener('pagehide', () => { try { navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(TOKEN), new Blob(['{}'], { type: 'application/json' })); } catch { /* 무시 */ } });
S.route = parseRoute();
renderSidebar();
mountRoute();
poll();
