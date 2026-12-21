const CURRENT_USER = 'user-demo';
const REQUEST_ID = 'req-release-manifest';
const STORAGE_KEY = 'studio-agent-confirmations-original-dialog-v2';
const ACTIVE_STATUSES = new Set(['pending', 'confirming']);
const STATUS_LABELS = {
  pending: '待确认',
  confirming: '正在执行',
  confirmed: '已完成',
  cancelled: '已取消',
  expired: '已过期',
};

function initialRequest() {
  return {
    id: REQUEST_ID,
    owner: CURRENT_USER,
    target: 'A',
    kind: 'release_manifest_update',
    dedupKey: 'release-manifest-same-content',
    artifactNames: ['课程介绍.pdf', '学习目标.md'],
    status: 'pending',
    effectCount: 0,
    historicalDuplicate: false,
  };
}

const product = document.querySelector('#product');
const requestStream = document.querySelector('#requestStream');
const dialog = document.querySelector('#actionDialog');
const dialogTitle = document.querySelector('#dialogTitle');
const dialogDescription = document.querySelector('#dialogDescription');
const dialogCancel = document.querySelector('#dialogCancel');
const dialogConfirm = document.querySelector('#dialogConfirm');
const liveRegion = document.querySelector('#liveRegion');
let lastTrigger = null;
let dialogTransaction = 0;
let toastText = '';
let toastTone = 'normal';

function loadRequests() {
  try {
    const saved = sessionStorage.getItem(STORAGE_KEY);
    if (!saved) return [initialRequest()];
    const parsed = JSON.parse(saved);
    if (!Array.isArray(parsed) || !parsed.some((request) => request.id === REQUEST_ID)) return [initialRequest()];
    return parsed;
  } catch {
    return [initialRequest()];
  }
}

const state = {
  role: 'owner-editor',
  context: 'default',
  fault: 'normal',
  readError: null,
  requests: loadRequests(),
  dialog: null,
  inFlight: false,
  reusedId: null,
};

function saveRequests() {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(state.requests));
  } catch {
    return;
  }
}

function escapeHtml(value) {
  return String(value).replace(/[&<>'"]/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
  })[character]);
}

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function workspaceA() {
  return state.context === 'long'
    ? 'Workspace A · 多语言课程内容与发布协作超长名称示例'
    : 'Workspace A';
}

function workspaceB() {
  return state.context === 'long'
    ? 'Workspace B · 全球学习者课程内容策划超长名称示例'
    : 'Workspace B';
}

function authoritativeRead(id) {
  if (state.role === 'non-owner' || state.role === 'revoked' || state.readError) return null;
  return state.requests.find((request) => request.id === id && request.owner === CURRENT_USER && request.target === 'A') ?? null;
}

function statusSubtitle(request) {
  if (request.status === 'pending') return 'Agent 已整理好具体内容。请核对后确认，确认前不会执行。';
  if (request.status === 'confirming') return '操作已提交，结果会继续在这里更新；重复打开不会创建第二份效果。';
  if (request.status === 'confirmed') return '操作已完成；结果已在原对话中更新。';
  if (request.status === 'cancelled') return '操作已取消，没有执行。';
  return '这条建议已过期，请让 Agent 根据最新内容重新提出。';
}

function resultText(request) {
  return `发布清单已保存到「${workspaceA()}」，供之后发布使用；没有直接发布 Workflow 或代码。`;
}

function displayNames(request) {
  const names = request.artifactNames.join('、') || '空清单';
  return state.context === 'long'
    ? `${names}，以及用于验证长业务内容自然换行的课程介绍、学习目标、字幕与审核说明`
    : names;
}

function actionHint(request, viewer) {
  if (viewer) return '你是发起者，但当前仅可查看，不能确认或取消。';
  if (request.status === 'pending') return '确认前会重新核对具体内容与当前权限。';
  if (request.status === 'confirming') return '重新读取不会重复提交。';
  return '此记录只读，重复读取只恢复同一结果。';
}

function requestCard(request) {
  const viewer = state.role === 'owner-viewer';
  const pending = request.status === 'pending';
  const note = request.status === 'confirmed'
    ? `<div class="inline-note success">${icon('check')}<span>${escapeHtml(resultText(request))}</span></div>`
    : request.status === 'expired'
      ? `<div class="inline-note warning">${icon('alert')}<span>这项操作已过期，没有执行。请让 Agent 根据最新内容重新提出。</span></div>`
      : request.status === 'cancelled'
        ? `<div class="inline-note">${icon('info')}<span>这项操作已取消，没有执行。</span></div>`
        : request.historicalDuplicate
          ? `<div class="inline-note warning">${icon('info')}<span>较早的相同内容记录会保留，不会自动确认或清理。</span></div>`
          : '';
  return `
    <article class="action-card ${request.status}" data-request-id="${request.id}" data-request-status="${request.status}" data-effect-count="${request.effectCount}" data-target-workspace="A" aria-label="保存发布清单">
      <div class="action-card-main">
        <div class="action-heading">
          ${icon(request.status === 'confirmed' ? 'check' : 'lock')}
          <div class="heading-main">
            <div class="title-line"><h2>保存发布清单</h2><span class="status-badge ${request.status}">${STATUS_LABELS[request.status]}</span></div>
            <p class="action-subtitle">${escapeHtml(statusSubtitle(request))}</p>
          </div>
        </div>
        <div class="route-summary"><span class="route-label">${icon('file')}保存到</span><strong>${escapeHtml(workspaceA())}</strong><small>${viewer ? '仅查看' : '可编辑'}</small></div>
        <div class="action-detail"><span>发布输出（${request.artifactNames.length} 个）</span><p>${escapeHtml(displayNames(request))}</p></div>
        ${note}
      </div>
      <div class="action-card-actions">
        <span class="action-hint">${escapeHtml(actionHint(request, viewer))}</span>
        <button class="button secondary" type="button" data-action="refresh" data-request-id="${request.id}">${icon('refresh')}重新读取</button>
        ${pending ? `<button class="button danger" type="button" data-action="cancel" data-request-id="${request.id}" ${viewer ? 'disabled title="你在 Workspace A 中仅可查看"' : ''}>取消操作</button>` : ''}
        ${pending ? `<button class="button primary" type="button" data-action="confirm" data-request-id="${request.id}" ${viewer ? 'disabled title="你在 Workspace A 中仅可查看"' : ''}>保存清单</button>` : ''}
      </div>
    </article>`;
}

function emptyCard(title, description) {
  return `<div class="empty-card">${icon('alert')}<h2>${escapeHtml(title)}</h2><p>${escapeHtml(description)}</p><button class="button secondary" type="button" data-action="refresh" data-request-id="${REQUEST_ID}">${icon('refresh')}重新读取</button></div>`;
}

function renderStream() {
  if (state.role === 'revoked') {
    requestStream.innerHTML = emptyCard('无法读取这项操作', '你的访问权限已被移除。本次没有执行任何操作，重新检查不会恢复权限。');
    return;
  }
  if (state.role === 'non-owner') {
    requestStream.innerHTML = emptyCard('无法读取这项操作', '这项操作不属于当前用户，不能查看内容、确认或取消。');
    return;
  }
  if (state.readError) {
    requestStream.innerHTML = emptyCard('找不到这项操作', '它可能不可用，或你不具备查看权限。不会自动创建一项新操作。');
    return;
  }
  requestStream.innerHTML = state.requests.map(requestCard).join('');
}

function renderSource() {
  const request = state.requests.find((item) => item.id === REQUEST_ID) ?? state.requests[0];
  document.querySelector('#pageWorkspace').textContent = workspaceB();
  document.querySelector('#conversationWorkspace').textContent = workspaceB();
  document.querySelector('#sourceUserMessage').textContent = `请更新${workspaceA()}的发布清单，加入课程介绍和学习目标。先不要发布。`;
  const agent = document.querySelector('#sourceAgentMessage');
  if (request.status === 'confirmed') {
    agent.innerHTML = `<strong>操作已完成</strong><p>发布清单已保存到${escapeHtml(workspaceA())}，结果已在这个对话中更新。</p>`;
  } else if (request.status === 'cancelled') {
    agent.innerHTML = '<strong>操作已取消</strong><p>这次没有保存任何内容。</p>';
  } else if (request.status === 'expired') {
    agent.innerHTML = '<strong>操作已过期</strong><p>这次没有保存任何内容，请根据最新内容重新提出。</p>';
  } else {
    agent.innerHTML = `<strong>已创建一项待确认操作</strong><p>保存到${escapeHtml(workspaceA())}。你可以直接在这个对话里核对并确认，不需要打开其他 Workspace。</p>`;
  }
  document.querySelector('#agentStatus').hidden = state.context !== 'offline';
  const hasActive = state.requests.some((item) => ACTIVE_STATUSES.has(item.status));
  const note = document.querySelector('#dedupNote');
  note.hidden = !hasActive || Boolean(state.readError) || state.role === 'non-owner' || state.role === 'revoked';
  note.querySelector('span').textContent = state.reusedId
    ? '已复用上方待确认卡片，没有新建操作。'
    : '再次提出相同内容时，会复用这张待确认卡片，不会新增一项。';
  product.dataset.role = state.role;
  product.dataset.requestCount = String(state.requests.length);
  product.dataset.reusedRequest = state.reusedId ?? '';
  const toast = document.querySelector('#toast');
  toast.hidden = !toastText;
  toast.textContent = toastText;
  toast.className = `toast ${toastTone === 'error' ? 'error' : ''}`;
}

function renderAll() {
  renderStream();
  renderSource();
  if (state.dialog) renderDialog();
}

function announce(message) {
  liveRegion.textContent = '';
  requestAnimationFrame(() => { liveRegion.textContent = message; });
}

function showToast(message, tone = 'normal') {
  toastText = message;
  toastTone = tone;
  renderSource();
  announce(message);
}

function renderDialog() {
  const current = state.dialog;
  if (!current) return;
  const request = authoritativeRead(current.requestId);
  dialog.setAttribute('aria-busy', String(state.inFlight));
  dialog.dataset.requestId = current.requestId;
  dialog.dataset.mode = current.mode;
  dialog.dataset.conflict = String(Boolean(current.conflict));
  dialogCancel.disabled = state.inFlight;
  dialogConfirm.disabled = state.inFlight;
  dialogCancel.hidden = false;
  dialogConfirm.hidden = false;
  dialogConfirm.className = current.mode === 'cancel' ? 'button danger' : 'button primary';
  if (!request) {
    dialogTitle.textContent = '无法完成这次操作';
    dialogDescription.innerHTML = '<div class="dialog-note error" role="alert"><strong>当前无法读取这项操作</strong>权限或操作状态可能已变化。本次没有执行任何操作。</div>';
    dialogCancel.textContent = '关闭';
    dialogConfirm.hidden = true;
    return;
  }
  const names = displayNames(request);
  const details = `<div class="dialog-summary"><span>保存到</span><strong>${escapeHtml(workspaceA())}</strong><span>发布输出（${request.artifactNames.length} 个）</span><p>${escapeHtml(names)}</p></div>`;
  if (current.mode === 'cancel') {
    dialogTitle.textContent = '取消这项操作？';
    dialogDescription.innerHTML = `<p>将取消保存到「${escapeHtml(workspaceA())}」的发布清单更新。</p>${details}<p>取消后不会执行，这个对话会保留取消结果。</p>${current.error ? `<div class="dialog-note error" role="alert">${escapeHtml(current.error)}</div>` : ''}<p class="dialog-owner">只有你能在当前登录会话中取消；Agent 不能代替你操作。</p>`;
    dialogCancel.textContent = '保留待确认';
    dialogConfirm.textContent = state.inFlight ? '正在取消…' : '取消操作';
    return;
  }
  dialogTitle.textContent = '保存发布清单';
  const conflict = current.conflict
    ? '<div class="dialog-note" role="alert"><strong>内容刚刚有更新，请重新核对</strong>最新内容已加入「审核摘要.md」。刚才没有执行任何操作；请核对后再次确认。</div>'
    : '';
  const error = current.error ? `<div class="dialog-note error" role="alert">${escapeHtml(current.error)}</div>` : '';
  dialogDescription.innerHTML = `<p>将把 Agent 建议的 ${request.artifactNames.length} 个发布输出完整保存到「${escapeHtml(workspaceA())}」，供之后发布使用；不会直接发布 Workflow 或代码。</p>${details}${conflict}${error}<p class="dialog-owner">只有你能在当前登录会话中确认；Agent 不能代替你执行。</p>`;
  dialogCancel.textContent = '取消';
  dialogConfirm.innerHTML = state.inFlight ? '<span class="busy-indicator" aria-hidden="true"></span>正在处理…' : escapeHtml(current.conflict ? '核对无误，继续' : '保存清单');
}

function rememberTrigger(id, action) {
  lastTrigger = { element: document.activeElement, id, action };
}

function openDialog(id, mode) {
  const request = authoritativeRead(id);
  if (!request) {
    showToast('当前无法读取这项操作，没有执行任何动作。', 'error');
    return;
  }
  if (state.role !== 'owner-editor') {
    showToast('你当前仅可查看，不能确认或取消。', 'error');
    return;
  }
  if (request.status !== 'pending') {
    showToast(request.status === 'confirmed' ? '这项操作已完成，重新打开只恢复同一结果。' : '这项操作当前不能确认或取消。');
    return;
  }
  rememberTrigger(id, mode);
  state.dialog = { requestId: id, mode, error: '', conflict: false };
  renderDialog();
  if (!dialog.open) dialog.showModal();
  requestAnimationFrame(() => dialogConfirm.focus());
}

function restoreFocus(id) {
  requestAnimationFrame(() => {
    if (lastTrigger?.element?.isConnected && !lastTrigger.element.disabled && lastTrigger.element.getClientRects().length) {
      lastTrigger.element.focus();
      return;
    }
    const replacement = document.querySelector(`[data-request-id="${id}"] [data-action="refresh"]`);
    if (replacement) replacement.focus();
  });
}

function closeDialog() {
  if (state.inFlight || !state.dialog) return;
  const id = state.dialog.requestId;
  dialogTransaction += 1;
  state.dialog = null;
  if (dialog.open) dialog.close();
  dialog.removeAttribute('aria-busy');
  restoreFocus(id);
}

function delay(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

async function submitDialog() {
  const current = state.dialog;
  if (!current || state.inFlight || (current.mode !== 'confirm' && current.mode !== 'cancel')) return;
  const request = authoritativeRead(current.requestId);
  if (!request || request.status !== 'pending' || state.role !== 'owner-editor') {
    current.error = '当前权限或操作状态已变化，本次没有执行。请关闭后重新读取。';
    renderDialog();
    return;
  }
  const mode = current.mode;
  const transaction = ++dialogTransaction;
  state.inFlight = true;
  current.error = '';
  renderDialog();
  dialog.focus();
  await delay(650);
  if (transaction !== dialogTransaction || state.dialog !== current) return;

  if (state.fault === 'revoked' || state.role === 'revoked') {
    state.fault = 'normal';
    state.role = 'revoked';
    state.inFlight = false;
    saveRequests();
    renderAll();
    dialogCancel.focus();
    announce('你的访问权限已被移除，本次没有执行任何操作。');
    return;
  }
  if (state.fault === 'error') {
    state.fault = 'normal';
    state.inFlight = false;
    current.error = mode === 'confirm'
      ? '暂时无法完成确认，本次没有执行操作。内容和选择仍保留，请直接重试。'
      : '暂时无法取消，本次仍保留待确认状态。请直接重试。';
    renderAll();
    dialogConfirm.focus();
    return;
  }
  if (state.fault === 'conflict' && mode === 'confirm' && !current.conflict) {
    state.fault = 'normal';
    state.inFlight = false;
    if (!request.artifactNames.includes('审核摘要.md')) request.artifactNames.push('审核摘要.md');
    current.conflict = true;
    saveRequests();
    renderAll();
    dialogConfirm.focus();
    announce('内容刚刚有更新，刚才没有执行，请重新核对。');
    return;
  }

  if (mode === 'confirm') {
    request.status = 'confirming';
    saveRequests();
    renderAll();
    await delay(450);
    if (transaction !== dialogTransaction || state.dialog !== current) return;
    request.status = 'confirmed';
    request.effectCount += 1;
  } else {
    request.status = 'cancelled';
  }
  saveRequests();
  const completedId = request.id;
  const completedMode = mode;
  state.inFlight = false;
  state.dialog = null;
  renderAll();
  if (dialog.open) dialog.close();
  dialog.removeAttribute('aria-busy');
  restoreFocus(completedId);
  showToast(completedMode === 'confirm' ? '发布清单已保存，结果已在原对话中更新。' : '操作已取消，没有执行。');
}

function refreshRequest(id) {
  const request = authoritativeRead(id);
  if (!request) {
    showToast('仍无法读取这项操作，没有创建新操作。', 'error');
    return;
  }
  if (request.status === 'confirming' && request.effectCount === 0) {
    request.status = 'confirmed';
    request.effectCount = 1;
    saveRequests();
  }
  renderAll();
  showToast(request.status === 'confirmed' ? '已重新读取同一份完成结果，没有重复提交。' : '已读取最新状态，没有重复提交。');
}

function reuseSamePayload() {
  const base = state.requests.find((request) => request.id === REQUEST_ID);
  const reused = state.requests.find((request) => request.dedupKey === base?.dedupKey && ACTIVE_STATUSES.has(request.status));
  if (!reused) {
    showToast('当前没有可复用的待确认操作，请让 Agent 根据最新内容重新提出。');
    return null;
  }
  state.reusedId = reused.id;
  product.dataset.dedupReuseCount = String(Number(product.dataset.dedupReuseCount ?? '0') + 1);
  renderAll();
  announce('相同内容已经待确认，已复用原卡片，没有新建操作。');
  return reused.id;
}

function resetPrototype() {
  if (state.inFlight) return;
  dialogTransaction += 1;
  if (dialog.open) dialog.close();
  state.role = 'owner-editor';
  state.context = 'default';
  state.fault = 'normal';
  state.readError = null;
  state.requests = [initialRequest()];
  state.dialog = null;
  state.inFlight = false;
  state.reusedId = null;
  toastText = '';
  toastTone = 'normal';
  product.dataset.dedupReuseCount = '0';
  sessionStorage.removeItem(STORAGE_KEY);
  renderAll();
}

requestStream.addEventListener('click', (event) => {
  const button = event.target.closest('button[data-action]');
  if (!button || button.disabled || state.inFlight) return;
  const { action, requestId } = button.dataset;
  rememberTrigger(requestId, action);
  if (action === 'confirm' || action === 'cancel') openDialog(requestId, action);
  if (action === 'refresh') refreshRequest(requestId);
});

dialogCancel.addEventListener('click', closeDialog);
dialogConfirm.addEventListener('click', () => void submitDialog());
dialog.addEventListener('cancel', (event) => {
  event.preventDefault();
  if (!state.inFlight) closeDialog();
});
dialog.addEventListener('click', (event) => {
  if (event.target === dialog && !state.inFlight) closeDialog();
});
dialog.addEventListener('keydown', (event) => {
  if (event.key === 'Tab') {
    const focusable = [...dialog.querySelectorAll('button:not([disabled]):not([hidden])')].filter((node) => node.getClientRects().length);
    if (!focusable.length) {
      event.preventDefault();
      dialog.focus();
      return;
    }
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === dialog)) {
      event.preventDefault();
      first.focus();
    }
  }
  if (event.key === 'Enter' && !event.isComposing && event.target === dialog && !state.inFlight) {
    event.preventDefault();
    if (!dialogConfirm.hidden && !dialogConfirm.disabled) dialogConfirm.click();
  }
});

window.prototypeTest = {
  reset: resetPrototype,
  reuseSamePayload,
  openDialog,
  setRole(role) {
    state.role = role;
    renderAll();
  },
  setContext(context) {
    state.context = context;
    renderAll();
  },
  setFault(fault) {
    state.fault = fault;
  },
  setReadError(error) {
    state.readError = error;
    renderAll();
  },
  setStatus(status, id = REQUEST_ID) {
    const request = state.requests.find((item) => item.id === id);
    if (!request) return;
    request.status = status;
    request.effectCount = status === 'confirmed' ? 1 : 0;
    saveRequests();
    renderAll();
  },
  seedDuplicates() {
    if (state.requests.length > 1) return;
    for (const status of ['pending', 'cancelled', 'expired']) {
      state.requests.push({
        ...initialRequest(),
        id: `release-${status}`,
        status,
        effectCount: 0,
        historicalDuplicate: true,
      });
    }
    saveRequests();
    renderAll();
  },
  getState() {
    return {
      requests: structuredClone(state.requests),
      role: state.role,
      fault: state.fault,
      reusedId: state.reusedId,
      dedupReuseCount: Number(product.dataset.dedupReuseCount ?? '0'),
    };
  },
};

renderAll();
