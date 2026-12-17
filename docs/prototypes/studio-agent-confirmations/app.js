const CURRENT_USER = 'user-demo';
const STORAGE_KEY = 'studio-agent-confirmations-prototype-v1';
const ACTIVE_STATUSES = new Set(['pending', 'confirming']);
const CLOSED_STATUSES = new Set(['confirmed', 'cancelled', 'expired']);
const STATUS_LABELS = {
  pending: '待确认',
  confirming: '确认中',
  confirmed: '已完成',
  cancelled: '已取消',
  expired: '已过期',
};

const INITIAL_REQUESTS = [
  {
    id: 'release-current',
    owner: CURRENT_USER,
    target: 'A',
    title: '更新发布清单',
    summary: '保留现有 3 项内容，加入「课程介绍.pdf」和「学习目标.md」。本次只保存清单，不会发布。',
    contents: ['课程视频.mp4', '中文字幕.srt', '术语表.md'],
    additions: ['课程介绍.pdf', '学习目标.md'],
    status: 'pending',
    created: '今天 10:24',
    order: 6,
    dedupKey: 'release-manifest-same-content',
    preferred: true,
    confirmLabel: '确认更新',
    effectCount: 0,
    result: '',
    origin: { reliable: true, session: '本地化发布准备', home: 'B' },
  },
  {
    id: 'release-earlier',
    owner: CURRENT_USER,
    target: 'A',
    title: '更新发布清单',
    summary: '保留现有 3 项内容，加入「课程介绍.pdf」和「学习目标.md」。本次只保存清单，不会发布。',
    contents: ['课程视频.mp4', '中文字幕.srt', '术语表.md'],
    additions: ['课程介绍.pdf', '学习目标.md'],
    status: 'pending',
    created: '今天 10:19',
    order: 5,
    dedupKey: 'release-manifest-same-content',
    historicalDuplicate: true,
    confirmLabel: '确认更新',
    effectCount: 0,
    result: '',
    origin: { reliable: false, session: '', home: 'B' },
  },
  {
    id: 'share-progress',
    owner: CURRENT_USER,
    target: 'A',
    title: '分享课程资料包',
    summary: '把只读课程资料包分享给「区域教研组」，不包含密钥或本地草稿。',
    contents: ['课程资料包'],
    additions: [],
    status: 'confirming',
    created: '今天 10:12',
    order: 4,
    dedupKey: 'share-course-pack',
    confirmLabel: '确认分享',
    effectCount: 0,
    result: '',
    origin: { reliable: true, session: '本地化发布准备', home: 'B' },
  },
  {
    id: 'workflow-confirmed',
    owner: CURRENT_USER,
    target: 'A',
    title: '保存 Workflow 草稿',
    summary: '保存「字幕检查」节点的提示词调整，不改变已发布版本。',
    contents: ['字幕检查节点'],
    additions: [],
    status: 'confirmed',
    created: '昨天 16:40',
    order: 3,
    dedupKey: 'workflow-draft-subtitle',
    confirmLabel: '保存草稿',
    effectCount: 1,
    result: '草稿已保存，尚未发布。之后的新任务仍使用已发布版本。',
    origin: { reliable: true, session: '字幕流程调整', home: 'A' },
  },
  {
    id: 'release-cancelled',
    owner: CURRENT_USER,
    target: 'A',
    title: '更新发布清单',
    summary: '相同内容的较早记录，已由你取消，没有执行。',
    contents: ['课程视频.mp4', '中文字幕.srt', '术语表.md'],
    additions: ['课程介绍.pdf', '学习目标.md'],
    status: 'cancelled',
    created: '昨天 11:08',
    order: 2,
    dedupKey: 'release-manifest-same-content',
    historicalDuplicate: true,
    confirmLabel: '确认更新',
    effectCount: 0,
    result: '这项操作已取消，没有修改发布清单。',
    origin: { reliable: false, session: '', home: 'B' },
  },
  {
    id: 'release-expired',
    owner: CURRENT_USER,
    target: 'A',
    title: '更新发布清单',
    summary: '相同内容的较早记录，因超过确认时限而过期，没有执行。',
    contents: ['课程视频.mp4', '中文字幕.srt', '术语表.md'],
    additions: ['课程介绍.pdf', '学习目标.md'],
    status: 'expired',
    created: '周一 09:30',
    order: 1,
    dedupKey: 'release-manifest-same-content',
    historicalDuplicate: true,
    confirmLabel: '确认更新',
    effectCount: 0,
    result: '这项操作已过期，没有修改发布清单。请让 Agent 根据最新内容重新提出。',
    origin: { reliable: false, session: '', home: 'B' },
  },
];

const product = document.querySelector('#product');
const targetView = document.querySelector('#targetView');
const conversationView = document.querySelector('#conversationView');
const requestList = document.querySelector('#requestList');
const dialog = document.querySelector('#actionDialog');
const dialogTitle = document.querySelector('#dialogTitle');
const dialogDescription = document.querySelector('#dialogDescription');
const dialogCancel = document.querySelector('#dialogCancel');
const dialogConfirm = document.querySelector('#dialogConfirm');
const liveRegion = document.querySelector('#liveRegion');
let dialogTransaction = 0;
let lastTrigger = null;
let toastText = '';
let toastTone = 'normal';

function cloneInitialRequests() {
  return INITIAL_REQUESTS.map((request) => structuredClone(request));
}

function loadRequests() {
  try {
    const saved = sessionStorage.getItem(STORAGE_KEY);
    if (!saved) return cloneInitialRequests();
    const parsed = JSON.parse(saved);
    if (!Array.isArray(parsed) || parsed.length !== INITIAL_REQUESTS.length) return cloneInitialRequests();
    return parsed;
  } catch {
    return cloneInitialRequests();
  }
}

const state = {
  view: 'target',
  home: 'B',
  contextMode: 'cross',
  role: 'owner-editor',
  readMode: 'normal',
  fault: 'normal',
  filter: 'active',
  selected: null,
  originReliable: false,
  dedupVisible: false,
  sourceDedup: false,
  reusedId: 'release-current',
  sourceRequestId: 'release-current',
  requests: loadRequests(),
  dialog: null,
  inFlight: false,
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
  return state.contextMode === 'long'
    ? '课程生产 A · 跨区域多语言课程内容与发布协作超长名称示例'
    : '课程生产 A';
}

function workspaceB() {
  return state.contextMode === 'long'
    ? '内容策划 B · 面向全球学习者的长期课程内容策划工作区'
    : '内容策划 B';
}

function authoritativeRead(id) {
  if (state.role === 'non-owner' || state.role === 'revoked') return null;
  return state.requests.find((request) => request.id === id && request.owner === CURRENT_USER && request.target === 'A') ?? null;
}

function visibleRequests() {
  if (state.role === 'non-owner' || state.role === 'revoked') return [];
  return state.requests.filter((request) => request.owner === CURRENT_USER && request.target === 'A');
}

function activeRequests() {
  return visibleRequests().filter((request) => ACTIVE_STATUSES.has(request.status));
}

function displaySummary(request) {
  if (state.contextMode !== 'long') return request.summary;
  return `${request.summary} 这段操作说明用于验证包含多语言课程名称、学习目标、字幕文件与审核要求的超长业务内容可以自然换行，用户仍能完整阅读后再决定是否继续。`;
}

function statusNote(request) {
  if (request.status === 'confirming') return '已收到你的确认，正在等待执行结果。重新读取不会再次提交。';
  if (request.status === 'confirmed') return request.result;
  if (request.status === 'cancelled') return '已取消，没有执行。记录会继续保留，不会自动清理。';
  if (request.status === 'expired') return '已过期，没有执行。请让 Agent 根据最新内容重新提出，不能直接确认旧记录。';
  if (request.historicalDuplicate) return '这是相同内容的较早待确认记录。系统不会自动确认、取消或清理；继续前仍会重新读取最新内容。';
  return '确认前会重新读取最新内容和你的当前权限。';
}

function noteTone(request) {
  if (request.status === 'confirmed') return 'success';
  if (request.status === 'expired' || request.historicalDuplicate) return 'warning';
  return '';
}

function sourceButton(request) {
  if (!request.origin?.reliable) return '';
  return `<button class="text-button source-link" type="button" data-action="source" data-request-id="${request.id}">${icon('chat')}查看原对话</button>`;
}

function requestCard(request) {
  const viewer = state.role === 'owner-viewer';
  const selected = state.selected === request.id;
  const explanation = viewer
    ? '你是发起者，但当前仅可查看，不能确认或取消。'
    : request.status === 'pending'
      ? '仅你本人可处理；每次只执行这一项。'
      : request.status === 'confirming'
        ? '等待期间不会重复提交。'
        : '此记录只读，重复打开只读取同一结果。';
  const labels = [
    request.historicalDuplicate ? '<span class="soft-label history">相同内容的较早记录</span>' : '',
    selected && state.originReliable ? '<span class="soft-label">从原对话打开</span>' : '',
  ].join('');
  let actions = '';
  if (request.status === 'pending') {
    actions = `
      <span class="action-explanation">${explanation}</span>
      ${sourceButton(request)}
      ${viewer ? `<button class="button secondary" type="button" data-action="detail" data-request-id="${request.id}">查看详情</button>` : ''}
      <button class="button danger" type="button" data-action="cancel" data-request-id="${request.id}" ${viewer ? 'disabled title="你在目标 Workspace 中仅可查看"' : ''}>取消操作</button>
      <button class="button primary" type="button" data-action="confirm" data-request-id="${request.id}" ${viewer ? 'disabled title="你在目标 Workspace 中仅可查看"' : ''}>查看并确认</button>`;
  } else if (request.status === 'confirming') {
    actions = `
      <span class="action-explanation">${explanation}</span>
      ${sourceButton(request)}
      <button class="button secondary" type="button" data-action="refresh" data-request-id="${request.id}">${icon('refresh')}重新读取</button>`;
  } else {
    actions = `
      <span class="action-explanation">${explanation}</span>
      ${sourceButton(request)}
      <button class="button secondary" type="button" data-action="refresh" data-request-id="${request.id}">${icon('refresh')}重新读取</button>
      <button class="button primary" type="button" data-action="detail" data-request-id="${request.id}">${request.status === 'confirmed' ? '查看结果' : '查看详情'}</button>`;
  }
  return `
    <article class="request-card status-card ${request.status} ${selected ? 'selected' : ''}" data-request-id="${request.id}" data-request-status="${request.status}" data-effect-count="${request.effectCount}" aria-label="${escapeHtml(request.title)}">
      <div class="request-main">
        <div class="request-heading">
          <div class="request-title-group">
            <div class="request-labels">${labels}</div>
            <h2>${escapeHtml(request.title)}</h2>
          </div>
          <span class="status-pill ${request.status}">${STATUS_LABELS[request.status]}</span>
        </div>
        <p class="request-summary">${escapeHtml(displaySummary(request))}</p>
        <div class="request-meta"><span>${escapeHtml(workspaceA())}</span><span>由你发起 · ${escapeHtml(request.created)}</span>${request.origin?.reliable ? `<span>来源：${escapeHtml(request.origin.session)}</span>` : ''}</div>
        <div class="request-note ${noteTone(request)}">${icon(request.status === 'confirmed' ? 'check' : request.status === 'expired' || request.historicalDuplicate ? 'alert' : 'info')}<span>${escapeHtml(statusNote(request))}</span></div>
      </div>
      <div class="request-actions">${actions}</div>
    </article>`;
}

function emptyCard(title, description, action = '', error = false) {
  return `<div class="empty-card status-card ${error ? 'error' : ''}">${icon(error ? 'alert' : 'check')}<h2>${escapeHtml(title)}</h2><p>${escapeHtml(description)}</p>${action}</div>`;
}

function renderList() {
  if (state.role === 'revoked') {
    requestList.innerHTML = emptyCard(
      '无法访问此 Workspace',
      '你的访问权限已被移除，不能读取或处理这里的操作。本次没有执行任何操作；重新检查不会恢复权限。',
      '<button class="button secondary" type="button" data-action="retry-access">重新检查权限</button>',
      true,
    );
    return;
  }
  if (state.selected && !authoritativeRead(state.selected)) {
    requestList.innerHTML = emptyCard(
      '找不到这项操作',
      '它可能不可用，或你不具备查看权限。返回集合只会读取由你发起的操作，不会显示其他人的记录，也不会重复创建。',
      '<button class="button primary" type="button" data-action="clear-selection">查看我可处理的操作</button>',
      true,
    );
    return;
  }
  const requests = visibleRequests().filter((request) => {
    if (state.filter === 'active') return ACTIVE_STATUSES.has(request.status);
    if (state.filter === 'closed') return CLOSED_STATUSES.has(request.status);
    return true;
  });
  if (!requests.length) {
    const title = state.role === 'non-owner' ? '这里没有由你发起的操作' : '这个分组目前没有记录';
    const description = state.role === 'non-owner'
      ? `操作确认只列出当前登录用户在${workspaceA()}发起的记录。目标 Workspace 的可编辑权限不会让他人把操作转给你。`
      : '切换到其他分组可查看现有记录。系统不会自动确认或清理历史操作。';
    requestList.innerHTML = emptyCard(title, description);
    return;
  }
  requestList.innerHTML = requests.map(requestCard).join('');
}

function renderSource() {
  const request = authoritativeRead(state.sourceRequestId) ?? state.requests.find((item) => item.id === state.sourceRequestId);
  const source = document.querySelector('#sourceRequestCard');
  const terminal = CLOSED_STATUSES.has(request.status);
  const viewer = state.role === 'owner-viewer';
  document.querySelector('#conversationTitle').textContent = request.origin?.session || '操作来源对话';
  document.querySelector('#sourceUserMessage').textContent = request.id === 'release-current'
    ? `请更新${workspaceA()}的发布清单，加入课程介绍和学习目标。先不要发布。`
    : `请在${workspaceA()}处理「${request.title}」，先保留为待确认操作。`;
  document.querySelector('#sourceAgentMessage').innerHTML = `<strong>已准备好「${escapeHtml(request.title)}」</strong><p>需要你在${escapeHtml(workspaceA())}核对并确认。我不会替你执行，也不会改变当前创作 Workspace。</p>`;
  document.querySelector('#openCenterFromChat').innerHTML = `打开${escapeHtml(workspaceA())}的操作确认${icon('arrow')}`;
  const statusText = request.status === 'confirmed'
    ? request.result
    : request.status === 'confirming'
      ? '这项操作正在确认中，可前往目标 Studio 读取最新结果。'
      : request.status === 'cancelled'
        ? '这项操作已取消，没有执行。'
        : request.status === 'expired'
          ? '这项操作已过期，没有执行。'
          : '等待你在目标 Workspace 中确认。';
  source.dataset.requestId = request.id;
  source.dataset.requestStatus = request.status;
  source.dataset.effectCount = String(request.effectCount);
  source.innerHTML = `
    <div class="source-card-main">
      <div class="source-card-heading">${icon('file')}<div><h2>${escapeHtml(request.title)}</h2><p>目标：${escapeHtml(workspaceA())} · 由你发起 · ${STATUS_LABELS[request.status]}</p></div></div>
      <p class="source-card-summary">${escapeHtml(displaySummary(request))}</p>
      <p class="source-card-result">${escapeHtml(statusText)}</p>
    </div>
    <div class="source-card-actions">
      <span class="action-note">原对话与目标 Studio 读取同一项操作；这里不会隐式切换当前创作。</span>
      <button class="button secondary" type="button" data-action="duplicate" data-request-id="${request.id}">再次请求相同操作</button>
      <button class="button primary" type="button" data-action="target" data-request-id="${request.id}">${terminal || viewer ? `在${escapeHtml(workspaceA())}查看` : `在${escapeHtml(workspaceA())}确认`}${icon('arrow')}</button>
    </div>`;
  const sourceDedup = document.querySelector('#sourceDedup');
  sourceDedup.hidden = !state.sourceDedup;
  sourceDedup.dataset.reusedRequest = state.reusedId;
  const conversationEyebrow = document.querySelector('.conversation-header .eyebrow');
  conversationEyebrow.textContent = `${state.home === 'A' ? workspaceA() : workspaceB()} · 原对话`;
  const offline = state.contextMode === 'offline';
  const composer = document.querySelector('#composerInput');
  composer.disabled = offline;
  composer.placeholder = offline ? 'Agent 当前不可用；目标 Studio 的操作确认仍可独立使用。' : '继续补充要求…';
  document.querySelector('#sendMessage').disabled = offline;
  document.querySelector('#composerHint').textContent = offline
    ? '未选择对话且 Agent 不可用；返回目标 Studio 后仍可处理已有操作。'
    : '发送只生成此原型的本地回复，不会调用 Agent 或创建操作。';
}

function renderContext() {
  const isTarget = state.view === 'target';
  product.dataset.view = state.view;
  product.dataset.home = state.home;
  product.dataset.page = isTarget ? 'A' : state.home;
  product.dataset.role = state.role;
  product.dataset.requestCount = String(state.requests.length);
  product.dataset.selectedRequest = state.selected ?? '';
  targetView.hidden = !isTarget;
  conversationView.hidden = isTarget;
  document.querySelector('.side-nav').hidden = !isTarget;
  document.querySelector('.mobile-nav').hidden = !isTarget;
  document.querySelector('#pageWorkspace').textContent = isTarget ? workspaceA() : state.home === 'A' ? workspaceA() : workspaceB();
  document.querySelector('#pageSubtitle').textContent = isTarget ? '操作确认' : 'Agent 对话';
  document.querySelector('#navWorkspace').textContent = workspaceA();
  document.querySelector('#targetEyebrow').textContent = workspaceA();
  const homeName = state.home === 'A' ? workspaceA() : workspaceB();
  document.querySelector('#homeContext').innerHTML = `<span class="context-dot"></span>当前创作：${escapeHtml(homeName)}`;
  const offline = state.contextMode === 'offline';
  const sourceOrigin = state.requests.find((request) => request.id === state.sourceRequestId)?.origin;
  const sessionTitle = !isTarget && sourceOrigin?.reliable ? sourceOrigin.session : '本地化发布准备';
  document.querySelector('#sessionContext').textContent = offline ? '未选择对话' : `对话：${sessionTitle}`;
  const agentContext = document.querySelector('#agentContext');
  agentContext.textContent = offline ? 'Agent 不可用' : 'Agent 可用';
  agentContext.className = `context-chip ${offline ? 'agent-offline' : 'agent-online'}`;
  const activeCount = activeRequests().length;
  document.querySelector('#navPendingCount').textContent = String(activeCount);
  document.querySelector('#pendingCount').textContent = String(activeCount);
  document.querySelector('#activeTabCount').textContent = String(activeCount);
  document.querySelector('#pendingCount').hidden = activeCount === 0;
  const contextNotice = document.querySelector('#contextNotice');
  if (offline) {
    contextNotice.innerHTML = `${icon('info')}<span>当前没有选中对话，Agent 也不可用。你仍可直接读取和处理${escapeHtml(workspaceA())}中已有的操作。</span>`;
  } else if (state.home === 'A') {
    contextNotice.innerHTML = `${icon('info')}<span>当前创作与此页面都是「${escapeHtml(workspaceA())}」。确认中心仍独立汇总操作，不跟随对话卡片的位置。</span>`;
  } else {
    contextNotice.innerHTML = `${icon('info')}<span>当前创作是「${escapeHtml(workspaceB())}」，这里始终是「${escapeHtml(workspaceA())}」。处理操作不会改变当前创作。</span>`;
  }
  const selectedRequest = state.selected ? authoritativeRead(state.selected) : null;
  const showOrigin = isTarget && Boolean(selectedRequest?.origin?.reliable && state.originReliable);
  document.querySelector('#originBar').hidden = !showOrigin;
  if (showOrigin) {
    document.querySelector('#backToOrigin span').textContent = `返回「${selectedRequest.origin.session}」`;
    document.querySelector('#originDescription').textContent = `返回${state.home === 'A' ? workspaceA() : workspaceB()}的原对话；当前创作与这项操作的归属都不会改变。`;
  }
  document.querySelector('#dedupNotice').hidden = !state.dedupVisible;
  document.querySelector('#contextSelect').value = state.contextMode;
  document.querySelector('#roleSelect').value = state.role;
  document.querySelector('#readSelect').value = state.readMode;
  document.querySelector('#faultSelect').value = state.fault;
  document.querySelectorAll('.filter-tab').forEach((tab) => {
    const selected = tab.dataset.filter === state.filter;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
  });
  document.querySelector('#requestPanel').setAttribute('aria-labelledby', `tab-${state.filter}`);
  const toast = document.querySelector('#toast');
  toast.hidden = !toastText;
  toast.textContent = toastText;
  toast.className = `toast ${toastTone === 'error' ? 'error' : ''}`;
}

function renderAll() {
  renderContext();
  renderList();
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
  renderContext();
  announce(message);
}

function updateHash(replace = false) {
  const parameters = new URLSearchParams();
  if (state.view === 'conversation') {
    parameters.set('view', 'conversation');
    parameters.set('request', state.sourceRequestId);
  } else {
    parameters.set('view', 'target');
    if (state.selected) parameters.set('request', state.selected);
    if (state.originReliable) parameters.set('origin', 'conversation');
  }
  const url = `${location.pathname}${location.search}#${parameters.toString()}`;
  history[replace ? 'replaceState' : 'pushState']({}, '', url);
}

function scrollSelected() {
  if (!state.selected) return;
  requestAnimationFrame(() => {
    document.querySelector(`.request-card[data-request-id="${state.selected}"]`)?.scrollIntoView({ block: 'nearest' });
  });
}

function openTarget(id, { fromConversation = false, dedup = false, replace = false } = {}) {
  state.view = 'target';
  state.selected = id;
  state.originReliable = fromConversation;
  state.dedupVisible = dedup;
  state.sourceDedup = false;
  const request = authoritativeRead(id);
  state.filter = request && CLOSED_STATUSES.has(request.status) ? 'all' : 'active';
  updateHash(replace);
  renderAll();
  scrollSelected();
}

function openSource(id = state.sourceRequestId) {
  if (!authoritativeRead(id)) {
    showToast('当前无法读取这项操作的原对话。', 'error');
    return;
  }
  state.sourceRequestId = id;
  state.view = 'conversation';
  state.originReliable = false;
  state.dedupVisible = false;
  state.sourceDedup = false;
  updateHash();
  renderAll();
}

function reuseSamePayload() {
  const sourceRequest = state.requests.find((request) => request.id === state.sourceRequestId);
  if (!sourceRequest) return;
  const candidates = state.requests.filter((request) => request.dedupKey === sourceRequest.dedupKey && ACTIVE_STATUSES.has(request.status));
  const reused = candidates.find((request) => request.preferred) ?? candidates[0];
  if (!reused) {
    showToast('当前没有可复用的待确认项。请让 Agent 根据最新内容重新提出，不会自动新建。');
    return;
  }
  state.reusedId = reused.id;
  state.sourceDedup = true;
  state.dedupVisible = false;
  product.dataset.dedupReuseCount = String(Number(product.dataset.dedupReuseCount ?? '0') + 1);
  renderAll();
  document.querySelector('#sourceDedup').scrollIntoView({ block: 'nearest' });
  announce('相同内容已经待确认，已复用原来的操作，没有新建记录。');
}

function dialogContent(request, mode) {
  const latestItems = [...request.contents, ...request.additions].map((item) => `<li>${escapeHtml(item)}</li>`).join('');
  const summary = mode === 'cancel'
    ? `<strong>${escapeHtml(request.title)}</strong><p>${escapeHtml(workspaceA())}</p>`
    : `<strong>${escapeHtml(workspaceA())}</strong><p>${escapeHtml(displaySummary(request))}</p>${request.additions.length ? `<ul>${latestItems}</ul>` : ''}`;
  return `<div class="dialog-summary">${summary}</div>`;
}

function renderDialog() {
  const current = state.dialog;
  if (!current) return;
  const request = authoritativeRead(current.requestId);
  dialog.setAttribute('aria-busy', String(state.inFlight));
  dialog.dataset.requestId = current.requestId;
  dialog.dataset.mode = current.mode;
  dialog.dataset.conflict = String(Boolean(current.conflict));
  dialogConfirm.className = 'button primary';
  dialogCancel.disabled = state.inFlight;
  dialogConfirm.disabled = state.inFlight;
  dialogConfirm.hidden = false;
  dialogCancel.hidden = false;
  if (!request) {
    dialogTitle.textContent = '无法完成这次操作';
    dialogDescription.innerHTML = '<div class="dialog-note error" role="alert"><strong>当前无法访问这项操作</strong>你的权限可能已变化，或这项操作不属于你。本次没有执行任何操作。</div>';
    dialogCancel.textContent = '关闭';
    dialogConfirm.hidden = true;
    return;
  }
  if (current.mode === 'detail') {
    dialogTitle.textContent = request.status === 'confirmed' ? '操作已完成' : STATUS_LABELS[request.status];
    const note = request.status === 'confirmed'
      ? `<div class="dialog-note success" role="status"><strong>无需重复确认</strong>${escapeHtml(request.result)} 重复打开或重新读取都只会返回这一份结果。</div>`
      : `<div class="dialog-note ${request.status === 'expired' ? 'warning' : ''}"><strong>${STATUS_LABELS[request.status]}</strong>${escapeHtml(request.result || statusNote(request))}</div>`;
    dialogDescription.innerHTML = `${dialogContent(request, 'detail')}${note}`;
    dialogCancel.textContent = '关闭';
    dialogConfirm.hidden = true;
    return;
  }
  if (current.mode === 'cancel') {
    dialogTitle.textContent = '取消这项操作？';
    dialogDescription.innerHTML = `${dialogContent(request, 'cancel')}<p>取消后不会执行，记录会保留在「已结束」中。这不会影响其他待确认项或历史重复。</p>${current.error ? `<div class="dialog-note error" role="alert">${escapeHtml(current.error)}</div>` : ''}<p class="dialog-owner">只有你能在当前登录会话中取消；Agent 不能代替你操作。</p>`;
    dialogCancel.textContent = '保留待确认';
    dialogConfirm.textContent = state.inFlight ? '正在取消…' : '取消操作';
    dialogConfirm.className = 'button danger';
    return;
  }
  dialogTitle.textContent = request.title;
  const conflict = current.conflict
    ? '<div class="dialog-note warning" role="alert"><strong>内容刚刚有更新，请重新核对</strong>发布清单已新增「审核摘要.md」。刚才没有执行任何操作；继续将保留这项变化。请核对最新内容后再次确认。</div>'
    : '';
  const error = current.error ? `<div class="dialog-note error" role="alert">${escapeHtml(current.error)}</div>` : '';
  dialogDescription.innerHTML = `${dialogContent(request, 'confirm')}<p>只执行这一项操作，不会发布、运行或处理其他历史重复。确认时会再次核对你的权限和最新内容。</p>${conflict}${error}<p class="dialog-owner">只有你能在当前登录会话中确认；Agent 不能代替你执行。</p>`;
  dialogCancel.textContent = '取消';
  dialogConfirm.innerHTML = state.inFlight ? '<span class="busy-indicator" aria-hidden="true"></span>正在确认…' : escapeHtml(current.conflict ? '核对无误，继续' : request.confirmLabel);
  dialogConfirm.dataset.effectCount = String(request.effectCount);
}

function rememberTrigger(id, action) {
  lastTrigger = { element: document.activeElement, id, action };
}

function openDialog(id, mode) {
  const request = authoritativeRead(id);
  if (!request) {
    state.selected = id;
    renderAll();
    showToast('找不到这项操作，没有执行任何动作。', 'error');
    return;
  }
  if (mode !== 'detail' && state.role !== 'owner-editor') {
    showToast(state.role === 'owner-viewer' ? '你在此 Workspace 中仅可查看，不能确认或取消。' : '当前无法访问此 Workspace。', 'error');
    return;
  }
  if (mode === 'confirm' && request.status !== 'pending') {
    mode = 'detail';
  }
  if (mode === 'cancel' && request.status !== 'pending') return;
  rememberTrigger(id, mode);
  state.dialog = { requestId: id, mode, error: '', conflict: false };
  renderDialog();
  if (!dialog.open) dialog.showModal();
  requestAnimationFrame(() => {
    if (mode === 'detail') dialogCancel.focus();
    else dialogConfirm.focus();
  });
}

function restoreFocus(id, preferredAction = null) {
  requestAnimationFrame(() => {
    if (lastTrigger?.element?.isConnected && !lastTrigger.element.disabled && lastTrigger.element.getClientRects().length) {
      lastTrigger.element.focus();
      return;
    }
    const action = preferredAction ?? lastTrigger?.action;
    const replacement = document.querySelector(`[data-request-id="${id}"] [data-action="${action}"]`)
      ?? document.querySelector(`[data-request-id="${id}"] [data-action="detail"]`)
      ?? document.querySelector(`[data-request-id="${id}"] [data-action="target"]`);
    if (replacement && !replacement.disabled) replacement.focus();
    else document.querySelector('#requestPanel').focus();
  });
}

function closeDialog(preferredAction = null) {
  if (state.inFlight || !state.dialog) return;
  const id = state.dialog.requestId;
  dialogTransaction += 1;
  state.dialog = null;
  if (dialog.open) dialog.close();
  dialog.removeAttribute('aria-busy');
  restoreFocus(id, preferredAction);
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
    current.mode = 'detail';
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
      ? '暂时无法完成确认，本次没有执行操作。这项内容和你的选择仍保留，请直接重试。'
      : '暂时无法取消，本次仍保留待确认状态。请直接重试。';
    renderAll();
    dialogConfirm.focus();
    return;
  }

  if (state.fault === 'conflict' && mode === 'confirm' && !current.conflict) {
    state.fault = 'normal';
    state.inFlight = false;
    if (!request.contents.includes('审核摘要.md')) request.contents.push('审核摘要.md');
    request.summary = '保留最新清单中的「审核摘要.md」，并加入「课程介绍.pdf」和「学习目标.md」。本次只保存清单，不会发布。';
    current.conflict = true;
    saveRequests();
    renderAll();
    dialogConfirm.focus();
    announce('内容刚刚有更新，刚才没有执行，请重新核对最新内容。');
    return;
  }

  if (mode === 'confirm') {
    request.status = 'confirming';
    saveRequests();
    renderAll();
    await delay(450);
    if (transaction !== dialogTransaction || state.dialog !== current) return;
    if (request.status === 'confirmed') {
      state.inFlight = false;
      closeDialog('detail');
      return;
    }
    request.status = 'confirmed';
    request.effectCount += 1;
    request.result = request.dedupKey === 'release-manifest-same-content'
      ? '发布清单已更新，包含最新保留内容；没有发布，也没有处理其他历史记录。'
      : '操作已完成。重复确认只会读取这一份结果。';
  } else {
    request.status = 'cancelled';
    request.result = '这项操作已取消，没有执行。';
  }
  saveRequests();
  const completedId = request.id;
  const completedMode = mode;
  state.inFlight = false;
  state.dialog = null;
  state.filter = 'all';
  state.selected = completedId;
  renderAll();
  if (dialog.open) dialog.close();
  dialog.removeAttribute('aria-busy');
  restoreFocus(completedId, 'detail');
  showToast(completedMode === 'confirm' ? '操作已完成；重复打开只会读取同一结果。' : '操作已取消，没有执行。');
}

function refreshRequest(id) {
  const request = authoritativeRead(id);
  if (!request) {
    state.selected = id;
    renderAll();
    showToast('仍无法读取这项操作。', 'error');
    return;
  }
  if (request.status === 'confirming') {
    if (request.effectCount === 0) {
      request.effectCount = 1;
      request.status = 'confirmed';
      request.result = '课程资料包已分享。此次结果来自权威重读，没有再次提交确认。';
      saveRequests();
    }
    state.filter = 'all';
    state.selected = id;
    renderAll();
    showToast('已读取到完成结果，没有重复提交。');
    return;
  }
  renderAll();
  showToast(request.status === 'confirmed' ? '已重新读取同一份完成结果，没有重复提交。' : '已读取最新状态，没有重复提交。');
}

function activateFilter(filter, focus = false) {
  state.filter = filter;
  state.selected = null;
  state.originReliable = false;
  state.dedupVisible = false;
  renderAll();
  if (focus) document.querySelector(`#tab-${filter}`).focus();
}

function resetPrototype() {
  if (state.inFlight) return;
  dialogTransaction += 1;
  if (dialog.open) dialog.close();
  state.view = 'target';
  state.home = 'B';
  state.contextMode = 'cross';
  state.role = 'owner-editor';
  state.readMode = 'normal';
  state.fault = 'normal';
  state.filter = 'active';
  state.selected = null;
  state.originReliable = false;
  state.dedupVisible = false;
  state.sourceDedup = false;
  state.reusedId = 'release-current';
  state.sourceRequestId = 'release-current';
  state.requests = cloneInitialRequests();
  state.dialog = null;
  state.inFlight = false;
  toastText = '';
  toastTone = 'normal';
  product.dataset.dedupReuseCount = '0';
  document.querySelector('#followupMessages').replaceChildren();
  document.querySelector('#composerInput').value = '';
  sessionStorage.removeItem(STORAGE_KEY);
  updateHash(true);
  renderAll();
}

product.addEventListener('click', (event) => {
  const button = event.target.closest('button[data-action]');
  if (!button || button.disabled || state.inFlight) return;
  const { action, requestId } = button.dataset;
  rememberTrigger(requestId, action);
  if (action === 'confirm' || action === 'cancel' || action === 'detail') openDialog(requestId, action);
  if (action === 'source') openSource(requestId);
  if (action === 'target') openTarget(requestId, { fromConversation: true });
  if (action === 'duplicate') reuseSamePayload();
  if (action === 'refresh') refreshRequest(requestId);
  if (action === 'clear-selection') {
    state.selected = null;
    state.originReliable = false;
    updateHash();
    renderAll();
    document.querySelector('#tab-active').focus();
  }
  if (action === 'retry-access') showToast('仍无法访问此 Workspace，请联系管理员恢复权限。', 'error');
});

document.querySelectorAll('.filter-tab').forEach((tab) => {
  tab.addEventListener('click', () => activateFilter(tab.dataset.filter));
  tab.addEventListener('keydown', (event) => {
    const filters = ['active', 'all', 'closed'];
    const index = filters.indexOf(state.filter);
    let next = null;
    if (event.key === 'ArrowRight') next = filters[(index + 1) % filters.length];
    if (event.key === 'ArrowLeft') next = filters[(index - 1 + filters.length) % filters.length];
    if (event.key === 'Home') next = filters[0];
    if (event.key === 'End') next = filters[filters.length - 1];
    if (next) {
      event.preventDefault();
      activateFilter(next, true);
    }
  });
});

document.querySelector('#backToOrigin').addEventListener('click', () => {
  openSource(state.selected ?? state.sourceRequestId);
  document.querySelector('#sourceRequestCard [data-action="target"]').focus();
});
document.querySelector('#openCenterFromChat').addEventListener('click', () => openTarget(state.sourceRequestId, { fromConversation: true }));
document.querySelector('#openReusedRequest').addEventListener('click', () => openTarget(state.reusedId, { fromConversation: true, dedup: true }));
document.querySelector('#dismissDedup').addEventListener('click', () => {
  state.dedupVisible = false;
  renderAll();
  document.querySelector('#refreshCenter').focus();
});
document.querySelector('#refreshCenter').addEventListener('click', () => {
  if (state.role === 'revoked') showToast('仍无法访问此 Workspace。', 'error');
  else if (state.selected && !authoritativeRead(state.selected)) showToast('仍找不到这项操作，没有创建替代记录。', 'error');
  else showToast('已读取此 Workspace 中由你发起的最新操作。');
});
dialogCancel.addEventListener('click', () => closeDialog());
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

document.querySelector('#contextSelect').addEventListener('change', (event) => {
  state.contextMode = event.target.value;
  state.home = state.contextMode === 'same' ? 'A' : 'B';
  state.view = 'target';
  state.selected = null;
  state.originReliable = false;
  state.dedupVisible = false;
  renderAll();
});
document.querySelector('#roleSelect').addEventListener('change', (event) => {
  state.role = event.target.value;
  state.view = 'target';
  state.dedupVisible = false;
  renderAll();
});
document.querySelector('#readSelect').addEventListener('change', (event) => {
  state.readMode = event.target.value;
  state.view = 'target';
  state.filter = 'active';
  state.originReliable = false;
  state.selected = state.readMode === 'missing' ? 'missing' : state.readMode === 'confirming' ? 'share-progress' : null;
  updateHash(true);
  renderAll();
  scrollSelected();
});
document.querySelector('#faultSelect').addEventListener('change', (event) => {
  state.fault = event.target.value;
});
document.querySelector('#resetPrototype').addEventListener('click', resetPrototype);
document.querySelector('#demoOpenSource').addEventListener('click', () => openSource(state.sourceRequestId));
document.querySelector('#demoOpenDeepLink').addEventListener('click', () => openTarget('release-current', { fromConversation: true }));
document.querySelector('#demoOpenHistory').addEventListener('click', () => {
  state.view = 'target';
  activateFilter('all');
});
document.querySelector('#sendMessage').addEventListener('click', () => {
  const input = document.querySelector('#composerInput');
  const text = input.value.trim();
  if (!text || state.contextMode === 'offline') return;
  const container = document.querySelector('#followupMessages');
  const user = document.createElement('div');
  user.className = 'message user-message';
  user.textContent = text;
  const agent = document.createElement('div');
  agent.className = 'message agent-message';
  const strong = document.createElement('strong');
  strong.textContent = '已有操作仍在目标 Studio 中等待处理';
  const paragraph = document.createElement('p');
  paragraph.textContent = '这条本地回复没有创建新操作。请通过上方卡片打开同一项操作。';
  agent.append(strong, paragraph);
  container.append(user, agent);
  input.value = '';
  user.scrollIntoView({ block: 'nearest' });
});

function applyInitialHash() {
  const parameters = new URLSearchParams(location.hash.slice(1));
  if (parameters.get('view') === 'conversation') {
    const sourceId = parameters.get('request') ?? state.sourceRequestId;
    if (authoritativeRead(sourceId)) {
      state.view = 'conversation';
      state.sourceRequestId = sourceId;
    } else {
      state.view = 'target';
      state.selected = sourceId;
    }
  } else if (parameters.get('request')) {
    state.selected = parameters.get('request');
  }
  state.originReliable = parameters.get('origin') === 'conversation';
  const request = state.selected ? authoritativeRead(state.selected) : null;
  if (request && CLOSED_STATUSES.has(request.status)) state.filter = 'all';
  updateHash(true);
}

window.addEventListener('popstate', () => {
  if (state.inFlight) return;
  const parameters = new URLSearchParams(location.hash.slice(1));
  state.view = parameters.get('view') === 'conversation' ? 'conversation' : 'target';
  if (state.view === 'conversation') {
    const sourceId = parameters.get('request') ?? state.sourceRequestId;
    if (authoritativeRead(sourceId)) {
      state.sourceRequestId = sourceId;
      state.selected = null;
    } else {
      state.view = 'target';
      state.selected = sourceId;
    }
  } else {
    state.selected = parameters.get('request');
  }
  state.originReliable = parameters.get('origin') === 'conversation';
  state.dedupVisible = false;
  renderAll();
  scrollSelected();
});

applyInitialHash();
renderAll();
