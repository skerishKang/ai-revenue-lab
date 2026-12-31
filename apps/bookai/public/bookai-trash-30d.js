/* 북AI 30일 휴지통 (#6471 후속): 기존 deleted:true 묘비를 휴지통으로 쓴다.
   복원은 deleted:false로 되돌리고, 완전히 지우기는 원문 없는 purged 표식을
   남겨 컴2·다른 기기에도 즉시 전파한다. 30일 지난 묘비는 앱 시작 때 지운다. */
(function (root) {
  'use strict';
  const RETENTION_DAYS = 30; // tier-limit-keep: 1 휴지통 보관 30일(제품 결정), 사용량 한도 아님
  const RETENTION_MS = RETENTION_DAYS * 24 * 60 * 60 * 1000;
  const DAY_MS = 24 * 60 * 60 * 1000; // tier-limit-keep: 1 하루를 밀리초로 환산, 사용량 한도 아님
  const KEY_MEMORY = 'storymemory.userMemories.v1';
  const KEY_ANN = 'storymemory.annotations.v2';
  const KEY_LAYER = 'storymemory.annotations.v1';
  const TRASH_KEYS = new Set([KEY_MEMORY, KEY_ANN, KEY_LAYER]);
  const AUTO_BACKUP_KEY = 'storymemory.autoBackup.preRestore.v1';
  const TOAST_MS = 6000; // tier-limit-keep: 3 안내 줄 노출 6초(사용자 읽기 여유)
  const state = { groups: [], trashOpen: false, confirm: null, confirmBusy: false, toast: null, toastTimer: null, refreshTimer: null };

  function parse(value, fallback) { try { return JSON.parse(value) || fallback; } catch (_) { return fallback; } }
  function remap(value, fallback) { try { const x = JSON.parse(value); return x === null || x === undefined ? fallback : x; } catch (_) { return fallback; } }
  function clip(text, limit = 40) { // tier-limit-keep: 3 휴지통 제목 표시 상한(글자)
    const s = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    return s.length > limit ? s.slice(0, limit - 1).trimEnd() + '…' : s;
  }
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function identity(item, index) {
    return String(item && (item.id || item.clientRecordId) || ('legacy-' + index));
  }
  function particle(name) {
    const s = String(name || '').trim();
    if (!s) return '를';
    const code = s.charCodeAt(s.length - 1);
    if (code < 0xAC00 || code > 0xD7A3) return '를';
    return (code - 0xAC00) % 28 !== 0 ? '을' : '를';
  }
  function formatDate(ms) {
    const d = new Date(Number(ms) || 0);
    if (Number.isNaN(d.getTime())) return '';
    return d.getFullYear() + '. ' + String(d.getMonth() + 1).padStart(2, '0') + '. ' + String(d.getDate()).padStart(2, '0') + '.';
  }
  function remainingDays(ms, now = Date.now()) {
    return Math.max(0, Math.ceil((Number(ms) + RETENTION_MS - Number(now)) / DAY_MS));
  }
  /* #10538: 휴지통 이름도 화면에 보여 줄 때만 책 부호·옛 이름을 바꾼다. */
  function displayText(text) {
    try { if (typeof root.storyMemoryDisplayText === 'function') return root.storyMemoryDisplayText(text); } catch (_) {}
    return String(text == null ? '' : text);
  }
  function isPurged(record) { return !!(record && record.payload && record.payload.purged === true); }
  function isTrashRecord(record) {
    if (!record || record.deleted !== true || isPurged(record)) return false;
    const p = record.payload, meta = p && p._bookai;
    if (!meta || !TRASH_KEYS.has(meta.key)) return false;
    return !!(p.value && typeof p.value === 'object' && !Array.isArray(p.value));
  }
  function kindLabel(record) {
    const key = record.payload._bookai.key, v = record.payload.value;
    if (key === KEY_MEMORY) {
      if (v.kind === 'ai') return 'AI 답';
      if (v.subtype === 'bookmark') return '책갈피 메모';
      return '메모';
    }
    if (key === KEY_ANN) {
      if (String(v.type || '').startsWith('hl-')) return '형광펜';
      if (v.type === 'annot-line') return '밑줄';
      if (v.type === 'blocked') return '블록';
      return '표시';
    }
    if (v.kind === 'highlight') return '형광펜';
    if (v.kind === 'underline') return '밑줄';
    if (v.kind === 'memo') return '메모';
    if (v.kind === 'bookmark') return '책갈피';
    return '표시';
  }
  function targetName(record) {
    const key = record.payload._bookai.key, v = record.payload.value;
    if (key === KEY_MEMORY) {
      if (v.subtype === 'bookmark') return clip(displayText(v.title || v.canonicalLocator || '책갈피'), 38);
      if (v.kind === 'ai') return clip(displayText(v.title || v.question || v.body || 'AI 답'), 38);
      return clip(displayText(v.title || v.body || '메모'), 38);
    }
    if (key === KEY_ANN) return clip(displayText(v.text || v.note || v.locator || '표시'), 38);
    if (v.kind === 'bookmark') return clip(displayText(v.label || v.locator || '책갈피'), 38);
    return clip(displayText(v.text || v.note || v.locator || '표시'), 38);
  }
  function bookmarkLocator(value) {
    return String(value && (value.canonicalLocator || value.canonical_locator || value.locator) || '');
  }

  function makeGroup(records, bundleKey) {
    const first = records[0];
    const deletedAt = Math.max(...records.map(r => Number(r.updated_at) || 0));
    let kind, name, label;
    if (bundleKey === 'bookmark') {
      kind = '책갈피';
      name = '책갈피 · ' + clip(displayText(bookmarkLocator(first.payload.value)) || '책갈피', 32);
      label = name;
    } else {
      kind = kindLabel(first);
      name = targetName(first);
      label = name;
    }
    return {
      key: records.map(r => r.record_id).join(','),
      recordIds: records.map(r => r.record_id),
      records,
      kind, name, label, deletedAt,
    };
  }

  function trashGroups(records, now = Date.now()) {
    const trash = (records || []).filter(isTrashRecord);
    const bookmarkAnns = trash.filter(r => r.payload._bookai.key === KEY_LAYER && r.payload.value.kind === 'bookmark');
    const bookmarkMems = trash.filter(r => r.payload._bookai.key === KEY_MEMORY && r.payload.value.subtype === 'bookmark');
    const usedMem = new Set();
    const usedAnn = new Set();
    const groups = [];
    for (const ann of bookmarkAnns) {
      const loc = bookmarkLocator(ann.payload.value);
      const mem = bookmarkMems.find(m => !usedMem.has(m.record_id) && bookmarkLocator(m.payload.value) === loc);
      usedAnn.add(ann.record_id);
      if (mem) {
        usedMem.add(mem.record_id);
        groups.push({ ...makeGroup([ann, mem], 'bookmark'), bundleKey: 'bookmark' });
      } else {
        groups.push(makeGroup([ann], null));
      }
    }
    for (const rec of trash) {
      if (usedAnn.has(rec.record_id) || usedMem.has(rec.record_id)) continue;
      groups.push(makeGroup([rec], null));
    }
    for (const g of groups) g.remaining = remainingDays(g.deletedAt, now);
    return groups.sort((a, b) => b.deletedAt - a.deletedAt);
  }

  /* ---------- UI injection ---------- */
  function ensureToast() {
    let toast = document.getElementById('bookaiTrashToast');
    if (toast) return toast;
    toast = document.createElement('div');
    toast.id = 'bookaiTrashToast';
    toast.className = 'bookai-trash-toast';
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    toast.hidden = true;
    toast.innerHTML = '<span id="bookaiTrashToastText"></span><span class="bookai-trash-toast-sep" aria-hidden="true"> · </span><button type="button" id="bookaiTrashToastAction"></button>';
    document.body.append(toast);
    return toast;
  }
  function ensureConfirm() {
    let modal = document.getElementById('bookaiTrashConfirm');
    if (modal) return modal;
    modal = document.createElement('div');
    modal.id = 'bookaiTrashConfirm';
    modal.className = 'bookai-trash-confirm';
    modal.hidden = true;
    modal.innerHTML = '<div class="bookai-trash-confirm-scrim" data-trash-confirm-cancel></div>'
      + '<div class="bookai-trash-confirm-card" id="bookaiTrashConfirmCard" role="alertdialog" aria-modal="true" aria-labelledby="bookaiTrashConfirmTitle" aria-describedby="bookaiTrashConfirmBody bookaiTrashConfirmDetail">'
      + '<small class="bookai-trash-confirm-kicker">확인</small>'
      + '<h2 id="bookaiTrashConfirmTitle"></h2>'
      + '<p id="bookaiTrashConfirmBody"></p>'
      + '<p id="bookaiTrashConfirmDetail" class="bookai-trash-confirm-detail"></p>'
      + '<div class="bookai-trash-confirm-actions"><button type="button" id="bookaiTrashConfirmCancel">취소</button><button type="button" id="bookaiTrashConfirmOk">확인</button></div>'
      + '</div>';
    document.body.append(modal);
    modal.querySelector('[data-trash-confirm-cancel]').addEventListener('click', closeConfirm);
    modal.querySelector('#bookaiTrashConfirmCancel').addEventListener('click', closeConfirm);
    modal.querySelector('#bookaiTrashConfirmOk').addEventListener('click', confirmAccept);
    return modal;
  }
  function ensureUI() {
    if (typeof document === 'undefined') return;
    ensureToast();
    ensureConfirm();
    const rail = document.querySelector('#reader .memory-rail') || document.querySelector('.memory-rail');
    if (!rail) return;
    if (!document.getElementById('memoryTrashOpen')) {
      let bodyWrap = rail.querySelector(':scope > .memory-rail-body');
      if (!bodyWrap) {
        bodyWrap = document.createElement('div');
        bodyWrap.className = 'memory-rail-body';
        const first = Array.from(rail.children).find(ch => !ch.classList.contains('panel-rail-tab')) || null;
        if (first) rail.insertBefore(bodyWrap, first); else rail.append(bodyWrap);
        Array.from(rail.children).forEach(ch => { if (ch !== bodyWrap && !ch.classList.contains('panel-rail-tab')) bodyWrap.appendChild(ch); });
      }
      const row = document.createElement('div');
      row.className = 'memory-trash-entry-row';
      row.innerHTML = '<button type="button" id="memoryTrashOpen" class="memory-trash-open" aria-label="휴지통 열기"><span>휴지통</span><b id="memoryTrashBadge">0</b></button>';
      const scope = rail.querySelector('.memory-scope-bar');
      if (scope && scope.parentElement === bodyWrap) scope.insertAdjacentElement('afterend', row); else bodyWrap.prepend(row);
      const panel = document.createElement('section');
      panel.id = 'memoryTrashPanel';
      panel.className = 'memory-trash-panel';
      panel.hidden = true;
      panel.setAttribute('aria-label', '휴지통');
      panel.innerHTML = '<div class="memory-trash-head"><div><small>30일 보관</small><strong>휴지통</strong></div><button type="button" id="memoryTrashClose" class="memory-trash-close" aria-label="휴지통 닫기">×</button></div>'
        + '<p class="memory-trash-help">지운 기록은 30일 동안 여기에 보관되고, 지나면 자동으로 완전히 지워집니다.</p>'
        + '<div class="memory-trash-summary" id="memoryTrashSummary"></div>'
        + '<div class="memory-trash-list" id="memoryTrashList"></div>'
        + '<button type="button" class="memory-trash-empty" id="memoryTrashEmpty">휴지통 비우기</button>';
      rail.append(panel);
      document.getElementById('memoryTrashOpen').addEventListener('click', openTrash);
      document.getElementById('memoryTrashClose').addEventListener('click', closeTrash);
      document.getElementById('memoryTrashList').addEventListener('click', onTrashListClick);
      document.getElementById('memoryTrashEmpty').addEventListener('click', confirmEmptyTrash);
      document.getElementById('memoryTrashOpen').addEventListener('click', () => {
        if (typeof closeMemoryNoteComposer === 'function') closeMemoryNoteComposer();
      });
    }
    if (!document.getElementById('smBackupUndoRestore')) {
      const backupBox = document.querySelector('.auth-gate-backup');
      const importBtn = document.getElementById('smBackupImport');
      if (backupBox && importBtn) {
        const undo = document.createElement('button');
        undo.type = 'button';
        undo.id = 'smBackupUndoRestore';
        undo.className = 'auth-gate-text';
        undo.textContent = '복원 되돌리기';
        undo.hidden = true;
        importBtn.insertAdjacentElement('afterend', undo);
        const note = document.createElement('small');
        note.id = 'smBackupAutoNote';
        note.className = 'auth-gate-auto-note';
        note.hidden = true;
        undo.insertAdjacentElement('afterend', note);
        undo.addEventListener('click', openAutoBackupUndo);
      }
    }
    renderBackupUndoUI();
  }

  function scheduleTrashRefresh() {
    if (state.refreshTimer) clearTimeout(state.refreshTimer);
    state.refreshTimer = setTimeout(() => { state.refreshTimer = null; refreshTrash(); }, 40);
  }
  async function refreshTrash() {
    if (!root.BookAILocalDB || typeof root.BookAILocalDB.listRecords !== 'function') return [];
    let groups = [];
    try { groups = trashGroups(await root.BookAILocalDB.listRecords(), Date.now()); } catch (_) { groups = []; }
    state.groups = groups;
    const badge = document.getElementById('memoryTrashBadge');
    if (badge) { badge.textContent = String(groups.length); badge.hidden = !groups.length; }
    const summary = document.getElementById('memoryTrashSummary');
    if (summary) summary.textContent = groups.length ? '지운 기록 ' + groups.length + '개' : '';
    const host = document.getElementById('memoryTrashList');
    if (host) {
      if (!groups.length) {
        host.innerHTML = '<div class="memory-trash-empty-state">휴지통이 비어 있습니다.</div>';
      } else {
        const now = Date.now();
        host.innerHTML = groups.map((g, i) => {
          const left = remainingDays(g.deletedAt, now);
          const remainText = left > 0 ? left + '일 남음' : '오늘 만료';
          return '<article class="memory-trash-item" data-trash-index="' + i + '">'
            + '<div class="memory-trash-item-head"><span class="memory-trash-kind">' + esc(g.kind) + '</span><strong class="memory-trash-name">' + esc(g.name) + '</strong></div>'
            + '<p class="memory-trash-meta">지운 날 ' + esc(formatDate(g.deletedAt)) + ' · ' + esc(remainText) + '</p>'
            + '<div class="memory-trash-actions"><button type="button" class="memory-trash-restore" data-trash-restore="' + i + '">되돌리기</button><button type="button" class="memory-trash-purge" data-trash-purge="' + i + '">완전히 지우기</button></div>'
            + '</article>';
        }).join('');
      }
    }
    const empty = document.getElementById('memoryTrashEmpty');
    if (empty) empty.disabled = !groups.length;
    return groups;
  }
  function openTrash() {
    ensureUI();
    const rail = document.querySelector('#reader .memory-rail') || document.querySelector('.memory-rail');
    if (!rail) return;
    state.trashOpen = true;
    rail.classList.add('trash-open');
    const panel = document.getElementById('memoryTrashPanel');
    if (panel) panel.hidden = false;
    refreshTrash();
  }
  function closeTrash() {
    state.trashOpen = false;
    const rail = document.querySelector('#reader .memory-rail') || document.querySelector('.memory-rail');
    if (rail) rail.classList.remove('trash-open');
    const panel = document.getElementById('memoryTrashPanel');
    if (panel) panel.hidden = true;
  }
  function onTrashListClick(event) {
    const restore = event.target.closest('[data-trash-restore]');
    if (restore) {
      const g = state.groups[Number(restore.dataset.trashRestore)];
      if (g) restoreRecords(g.recordIds);
      return;
    }
    const purge = event.target.closest('[data-trash-purge]');
    if (purge) {
      const g = state.groups[Number(purge.dataset.trashPurge)];
      if (!g) return;
      const name = g.name;
      openConfirm({
        title: '완전히 지우기',
        body: "'" + name + "'" + particle(name) + ' 완전히 지울까요?',
        detail: '30일을 기다리지 않고 모든 기기에서 바로 지워집니다. 되돌릴 수 없습니다.',
        okText: '완전히 지우기',
        onConfirm: async () => { await purgeTrashGroups([g]); },
      });
    }
  }
  function confirmEmptyTrash() {
    const groups = state.groups.slice();
    if (!groups.length) return;
    const count = groups.length;
    openConfirm({
      title: '휴지통 비우기',
      body: '휴지통의 기록 ' + count + '개를 완전히 지울까요?',
      detail: '30일을 기다리지 않고 모든 기기에서 바로 지워집니다. 되돌릴 수 없습니다.',
      okText: '휴지통 비우기',
      onConfirm: async () => { await purgeTrashGroups(groups); },
    });
  }
  async function purgeTrashGroups(groups) {
    const ids = [];
    for (const g of groups || []) for (const id of g.recordIds || []) ids.push(id);
    if (!ids.length) return { purged: 0 };
    const result = await root.BookAILocalDB.purgeTrashRecords(ids, Date.now());
    try { await root.BookAILocalDB.flush(); } catch (_) {}
    await refreshTrash();
    return result;
  }

  /* ---------- confirm dialog ---------- */
  function openConfirm(options) {
    ensureConfirm();
    state.confirm = options || {};
    state.confirmBusy = false;
    const modal = document.getElementById('bookaiTrashConfirm');
    document.getElementById('bookaiTrashConfirmTitle').textContent = state.confirm.title || '확인';
    document.getElementById('bookaiTrashConfirmBody').textContent = state.confirm.body || '';
    document.getElementById('bookaiTrashConfirmDetail').textContent = state.confirm.detail || '';
    document.getElementById('bookaiTrashConfirmOk').textContent = state.confirm.okText || '확인';
    document.getElementById('bookaiTrashConfirmOk').disabled = false;
    modal.hidden = false;
    document.body.classList.add('bookai-trash-confirm-open');
    const cancel = document.getElementById('bookaiTrashConfirmCancel');
    requestAnimationFrame(() => { try { cancel.focus(); } catch (_) {} });
  }
  function closeConfirm() {
    state.confirm = null;
    state.confirmBusy = false;
    const modal = document.getElementById('bookaiTrashConfirm');
    if (modal) modal.hidden = true;
    document.body.classList.remove('bookai-trash-confirm-open');
  }
  async function confirmAccept() {
    if (!state.confirm || state.confirmBusy) return;
    state.confirmBusy = true;
    const ok = document.getElementById('bookaiTrashConfirmOk');
    if (ok) ok.disabled = true;
    const action = state.confirm.onConfirm;
    try {
      if (typeof action === 'function') await action();
    } catch (error) {
      alert(error && error.message === 'backup_rollback_failed'
        ? '복원과 기존 기록 되돌리기에 실패했습니다. 이 기기의 저장 공간을 확인하고 백업 파일을 보관해 주세요.'
        : '작업을 마치지 못했습니다. 잠시 후 다시 시도해 주세요.');
    } finally {
      state.confirmBusy = false;
      if (ok) ok.disabled = false;
      if (state.confirm) closeConfirm();
    }
  }

  /* ---------- toast ---------- */
  function showActionToast(text, actionLabel, onAction, duration = TOAST_MS) {
    const toast = ensureToast();
    state.toast = { onAction };
    document.getElementById('bookaiTrashToastText').textContent = text;
    const button = document.getElementById('bookaiTrashToastAction');
    button.textContent = actionLabel;
    button.onclick = async () => {
      const cb = state.toast && state.toast.onAction;
      hideToast();
      if (typeof cb === 'function') await cb();
    };
    toast.hidden = false;
    requestAnimationFrame(() => toast.classList.add('show'));
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(hideToast, duration);
    const hold = () => { if (state.toastTimer) clearTimeout(state.toastTimer); };
    const release = () => { if (!toast.hidden) { if (state.toastTimer) clearTimeout(state.toastTimer); state.toastTimer = setTimeout(hideToast, 2500); } };
    toast.onmouseenter = hold;
    toast.onmouseleave = release;
    toast.onfocusin = hold;
    toast.onfocusout = release;
  }
  function hideToast() {
    if (state.toastTimer) { clearTimeout(state.toastTimer); state.toastTimer = null; }
    state.toast = null;
    const toast = document.getElementById('bookaiTrashToast');
    if (!toast) return;
    toast.classList.remove('show');
    setTimeout(() => { if (!state.toast) toast.hidden = true; }, 180);
  }
  function slotFor(item) { return String(item && (item.id || item.clientRecordId) || ''); }
  async function resolveDescriptors(descriptors) {
    const ids = [];
    for (const d of descriptors || []) {
      if (!d || !d.key || !d.slot) continue;
      try { ids.push(await root.BookAIRecords.recordId(d.key, d.slot)); } catch (_) {}
    }
    return ids;
  }
  function showDeletedToast(label, descriptors, prefixLabel) {
    const name = prefixLabel || label;
    showActionToast("'" + name + "'" + particle(name) + ' 휴지통으로 옮겼어요', '되돌리기', async () => {
      const ids = await resolveDescriptors(descriptors);
      await restoreRecords(ids);
    });
    scheduleTrashRefresh();
  }
  function memoTrashed(item) {
    if (!item || item.subtype === 'bookmark') return;
    const slot = slotFor(item);
    if (!slot) return;
    const record = { payload: { _bookai: { key: KEY_MEMORY }, value: item } };
    const name = targetName(record);
    showDeletedToast(name, [{ key: KEY_MEMORY, slot }]);
  }
  function annotationTrashed(item) {
    if (!item || item.kind === 'bookmark') return;
    const slot = slotFor(item);
    if (!slot) return;
    const record = { payload: { _bookai: { key: KEY_LAYER }, value: item } };
    const name = targetName(record);
    showDeletedToast(name, [{ key: KEY_LAYER, slot }]);
  }
  function legacyAnnotationTrashed(item) {
    if (!item) return;
    const slot = slotFor(item);
    if (!slot) return;
    const record = { payload: { _bookai: { key: KEY_ANN }, value: item } };
    const name = targetName(record);
    showDeletedToast(name, [{ key: KEY_ANN, slot }]);
  }
  function bookmarkTrashed(ann, memory) {
    if (!ann) return;
    const slots = [{ key: KEY_LAYER, slot: slotFor(ann) }];
    if (memory) slots.push({ key: KEY_MEMORY, slot: slotFor(memory) });
    const name = '책갈피 · ' + clip(displayText(bookmarkLocator(ann) || (memory && memory.title) || '책갈피'), 32);
    showActionToast("'" + name + "'" + particle(name) + ' 휴지통으로 옮겼어요', '되돌리기', async () => {
      const ids = await resolveDescriptors(slots);
      await restoreRecords(ids);
    });
    scheduleTrashRefresh();
  }

  /* ---------- restore / purge local storage ---------- */
  function insertRestored(key, mode, slot, item) {
    const fallback = mode === 'array' ? [] : mode === 'items' ? { version: 1, items: [] } : { version: 1, works: {} };
    let data = remap(root.BookAIStorage.getItem(key), fallback);
    if (mode === 'array') {
      if (!Array.isArray(data)) data = [];
      if (!data.some((x, i) => x && typeof x === 'object' && identity(x, i) === slot)) data.push(item);
      return JSON.stringify(data);
    }
    if (mode === 'items') {
      if (!data || typeof data !== 'object' || !Array.isArray(data.items)) data = { version: 1, items: [] };
      if (!data.items.some((x, i) => x && typeof x === 'object' && identity(x, i) === slot)) data.items.push(item);
      return JSON.stringify(data);
    }
    if (mode === 'works') {
      if (!data || typeof data !== 'object') data = { version: 1, works: {} };
      if (!data.works || typeof data.works !== 'object') data.works = {};
      data.works[slot] = item;
      return JSON.stringify(data);
    }
    return JSON.stringify(item);
  }
  async function restoreRecords(recordIds) {
    const ids = Array.isArray(recordIds) ? [...new Set(recordIds.filter(Boolean))] : [];
    if (!ids.length) return { restored: 0 };
    await root.BookAILocalDB.flush();
    const all = await root.BookAILocalDB.listRecords();
    const byId = new Map(all.map(r => [r.record_id, r]));
    const touched = new Set();
    let restored = 0;
    for (const id of ids) {
      const rec = byId.get(id);
      if (!isTrashRecord(rec)) continue;
      const meta = rec.payload._bookai, item = rec.payload.value;
      if (!meta || typeof meta.key !== 'string' || typeof meta.mode !== 'string' || typeof meta.slot !== 'string') continue;
      const next = insertRestored(meta.key, meta.mode, meta.slot, item);
      root.BookAIStorage.setItem(meta.key, next);
      touched.add(meta.key);
      restored++;
    }
    if (!touched.size) return { restored: 0 };
    try { await root.BookAILocalDB.flush(); } catch (_) {}
    try {
      root.dispatchEvent(new CustomEvent('bookai-storage-remote', { detail: { keys: [...touched] } }));
    } catch (_) {}
    await refreshTrash();
    return { restored };
  }

  /* ---------- backup pre-save, truthful restore confirm, undo ---------- */
  function readAutoBackup() {
    try {
      if (!root.BookAIStorage) return null;
      const auto = JSON.parse(root.BookAIStorage.getItem(AUTO_BACKUP_KEY) || 'null');
      if (!auto || auto.version !== 1 || !auto.snapshot || auto.snapshot.format !== 'storymemory-backup') return null;
      if (!Number.isFinite(Number(auto.expiresAt)) || Number(auto.expiresAt) <= Date.now()) {
        root.BookAIStorage.removeItem(AUTO_BACKUP_KEY);
        try { root.BookAILocalDB.flush().catch(() => {}); } catch (_) {}
        return null;
      }
      return auto;
    } catch (_) { return null; }
  }
  function renderBackupUndoUI() {
    const undo = document.getElementById('smBackupUndoRestore');
    const note = document.getElementById('smBackupAutoNote');
    if (!undo) return;
    const auto = readAutoBackup();
    if (!auto) {
      undo.hidden = true;
      if (note) note.hidden = true;
      return;
    }
    undo.hidden = false;
    if (note) {
      note.hidden = false;
      note.textContent = '복원 전 자동 백업 보관 중 · ' + remainingDays(Number(auto.createdAt) || Date.now() - 1) + '일 남음';
    }
  }
  async function buildRestorePlan(text) {
    const entries = root.StoryMemoryBackup.parse(text);
    let added = 0, changed = 0, removed = 0;
    for (const [key, value] of entries) {
      const current = root.BookAIStorage.getItem(key);
      if (current === value) continue;
      const mode = root.BookAIRecords.shape(key);
      if (mode) {
        let cur = [], next = [];
        try { cur = await root.BookAIRecords.records(key, current); } catch (_) {}
        try { next = await root.BookAIRecords.records(key, value); } catch (_) {}
        const curMap = new Map(cur.map(r => [r.record_id, r]));
        const nextMap = new Map(next.map(r => [r.record_id, r]));
        for (const [id, rec] of nextMap) {
          const old = curMap.get(id);
          if (!old) added++;
          else if (JSON.stringify(old.payload) !== JSON.stringify(rec.payload)) changed++;
        }
        for (const id of curMap.keys()) if (!nextMap.has(id)) removed++;
      } else {
        changed++;
      }
    }
    return { total: added + changed + removed, added, changed, removed, entries };
  }
  function restoreCountText(plan) {
    if (!plan || !plan.total) return '바뀌는 항목이 없습니다.';
    return '바뀌는 항목 ' + plan.total + '개 (추가 ' + plan.added + ' · 변경 ' + plan.changed + ' · 휴지통 ' + plan.removed + ')';
  }
  async function openBackupRestore(text) {
    let plan;
    try { plan = await buildRestorePlan(text); }
    catch (_) { alert('백업을 복원하지 못했습니다. 올바른 북AI 백업 파일인지 확인해 주세요.'); return; }
    openConfirm({
      title: '백업에서 복원',
      body: '백업 파일의 항목으로 복원하면 이 기기뿐 아니라 모든 기기의 기록이 바뀝니다.',
      detail: restoreCountText(plan),
      okText: '복원',
      onConfirm: async () => {
        const now = Date.now();
        const snapshot = root.StoryMemoryBackup.snapshot(root.BookAIStorage);
        root.BookAIStorage.setItem(AUTO_BACKUP_KEY, JSON.stringify({ version: 1, createdAt: now, expiresAt: now + RETENTION_MS, snapshot }));
        await root.BookAILocalDB.flush();
        root.StoryMemoryBackup.restore(root.BookAIStorage, text);
        await root.BookAILocalDB.flush();
        location.reload();
      },
    });
  }
  async function openAutoBackupUndo() {
    const auto = readAutoBackup();
    if (!auto) { renderBackupUndoUI(); return; }
    const snapshotJson = JSON.stringify(auto.snapshot);
    let plan;
    try { plan = await buildRestorePlan(snapshotJson); }
    catch (_) { alert('복원 전 자동 백업을 읽지 못했습니다.'); return; }
    openConfirm({
      title: '복원 되돌리기',
      body: '복원 전 상태로 되돌리면 이 기기뿐 아니라 모든 기기의 기록이 바뀝니다.',
      detail: restoreCountText(plan),
      okText: '복원 되돌리기',
      onConfirm: async () => {
        try {
          root.StoryMemoryBackup.restore(root.BookAIStorage, snapshotJson);
          root.BookAIStorage.removeItem(AUTO_BACKUP_KEY);
          await root.BookAILocalDB.flush();
          location.reload();
        } catch (error) {
          if (error && error.message === 'backup_rollback_failed') {
            alert('복원과 기존 기록 되돌리기에 실패했습니다. 이 기기의 저장 공간을 확인하고 백업 파일을 보관해 주세요.');
          } else {
            alert('복원 전 자동 백업을 되돌리지 못했습니다. 다시 시도해 주세요.');
          }
        }
      },
    });
  }
  async function cleanupLocal(now = Date.now()) {
    scheduleAutoBackupCleanup(now);
    if (!root.BookAILocalDB || typeof root.BookAILocalDB.purgeExpiredTombstones !== 'function') return { purged: 0 };
    const result = await root.BookAILocalDB.purgeExpiredTombstones(now, RETENTION_DAYS);
    try { renderBackupUndoUI(); } catch (_) {}
    await refreshTrash();
    return result;
  }
  function scheduleAutoBackupCleanup(now = Date.now()) {
    try {
      const raw = root.BookAIStorage && root.BookAIStorage.getItem(AUTO_BACKUP_KEY);
      if (!raw) return;
      const auto = JSON.parse(raw);
      if (!auto || !Number.isFinite(Number(auto.expiresAt)) || Number(auto.expiresAt) <= now) {
        root.BookAIStorage.removeItem(AUTO_BACKUP_KEY);
        if (root.BookAILocalDB && root.BookAILocalDB.flush) root.BookAILocalDB.flush().catch(() => {});
      }
    } catch (_) {}
  }

  async function init() {
    ensureUI();
    scheduleAutoBackupCleanup(Date.now());
    renderBackupUndoUI();
    try { await cleanupLocal(Date.now()); } catch (_) {}
    const auto = readAutoBackup();
    if (auto && Date.now() - Number(auto.createdAt || 0) < 120000) {
      showActionToast('백업에서 복원했어요', '복원 되돌리기', openAutoBackupUndo, 10000);
    }
    root.addEventListener('bookai-storage-change', event => {
      // Progress changes still schedule sync, but cannot affect the trash badge.
      const key = event.detail?.key;
      if (!key || TRASH_KEYS.has(key)) scheduleTrashRefresh();
    });
    root.addEventListener('bookai-storage-remote', () => { scheduleTrashRefresh(); renderBackupUndoUI(); });
    root.addEventListener('bookai-trash-change', scheduleTrashRefresh);
    root.addEventListener('keydown', event => {
      if (event.key === 'Escape' && state.confirm) { event.preventDefault(); closeConfirm(); }
    });
  }

  root.BookAITrash = Object.freeze({
    memoTrashed, annotationTrashed, legacyAnnotationTrashed, bookmarkTrashed,
    openTrash, closeTrash, refreshTrash, restoreRecords, purgeTrashGroups,
    openBackupRestore, openAutoBackupUndo, cleanupLocal, refreshTrashGroups: trashGroups,
    autoBackupKey: AUTO_BACKUP_KEY, retentionDays: RETENTION_DAYS,
    getGroups: () => state.groups.slice(),
  });
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => { init().catch(() => {}); });
    else init().catch(() => {});
  }
})(window);
