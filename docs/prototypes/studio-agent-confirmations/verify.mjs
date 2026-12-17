import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';

const playwrightModule = process.env.PLAYWRIGHT_MODULE
  ?? new URL('../../../frontend/node_modules/@playwright/test/index.mjs', import.meta.url).href;
const { chromium, expect } = await import(playwrightModule);
const browser = await chromium.launch({ headless: true });
const url = new URL('index.html', import.meta.url).href;
const localPrefix = new URL('./', import.meta.url).href;
const out = new URL('screenshots/', import.meta.url);
await mkdir(out, { recursive: true });
const passed = [];
const errors = [];
const requests = [];
const contexts = [];

async function fresh(width = 1440, height = 900, touch = false) {
  const context = await browser.newContext({
    viewport: { width, height },
    locale: 'zh-CN',
    offline: true,
    ...(touch ? { isMobile: true, hasTouch: true } : {}),
  });
  contexts.push(context);
  const page = await context.newPage();
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('request', (request) => requests.push(request.url()));
  await page.goto(url);
  await expect(page.locator('#product')).toBeVisible();
  return page;
}

async function check(name, fn) {
  await fn();
  passed.push(name);
  console.log(`PASS ${name}`);
}

async function openLab(page) {
  await page.locator('#demoLab').evaluate((node) => { node.open = true; });
}

async function closeLab(page) {
  await page.locator('#demoLab').evaluate((node) => { node.open = false; });
}

async function select(page, selector, value) {
  await openLab(page);
  await page.locator(selector).selectOption(value);
  await closeLab(page);
  await page.locator('#product').evaluate((node) => node.scrollIntoView({ block: 'start' }));
}

async function reset(page) {
  if (await page.locator('#actionDialog').isVisible()) await page.keyboard.press('Escape');
  await openLab(page);
  await page.locator('#resetPrototype').click();
  await closeLab(page);
}

async function shot(page, name) {
  await closeLab(page);
  await page.locator('#product').screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
}

async function fit(page, label) {
  const dimensions = await page.evaluate(() => ({
    width: innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    bodyScrollWidth: document.body.scrollWidth,
  }));
  assert.ok(dimensions.scrollWidth <= dimensions.width, `${label}: ${JSON.stringify(dimensions)}`);
  assert.ok(dimensions.bodyScrollWidth <= dimensions.width, `${label} body: ${JSON.stringify(dimensions)}`);
}

async function hitTest(page, selector, minimum = 44) {
  const locator = page.locator(selector);
  await locator.scrollIntoViewIfNeeded();
  const result = await locator.evaluate((node) => {
    const box = node.getBoundingClientRect();
    const target = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    return { hit: node.contains(target), width: box.width, height: box.height };
  });
  assert.ok(result.hit, `${selector} center must be clickable: ${JSON.stringify(result)}`);
  assert.ok(result.height >= minimum, `${selector} height: ${JSON.stringify(result)}`);
}

async function openConfirm(page, id = 'release-current') {
  const trigger = page.locator(`.request-card[data-request-id="${id}"] [data-action="confirm"]`);
  await trigger.scrollIntoViewIfNeeded();
  await trigger.click();
  await expect(page.locator('#actionDialog')).toBeVisible();
}

async function finishDialog(page) {
  await expect(page.locator('#actionDialog')).toBeHidden({ timeout: 5000 });
}

const page = await fresh();
const dialog = page.locator('#actionDialog');

await check('01 默认目标中心为 home=B/page=A，集合独立于原对话', async () => {
  await expect(page.locator('#targetView')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'B');
  await expect(page.locator('#product')).toHaveAttribute('data-page', 'A');
  await expect(page.locator('#pageWorkspace')).toHaveText('课程生产 A');
  await expect(page.locator('#homeContext')).toContainText('内容策划 B');
  await expect(page.locator('.request-card')).toHaveCount(3);
  await expect(page.locator('.request-card[data-request-status="pending"]')).toHaveCount(2);
  await expect(page.locator('.request-card[data-request-status="confirming"]')).toHaveCount(1);
  const text = await page.locator('#product').innerText();
  for (const term of ['request ID', 'payload', 'hash', 'confirmation key', 'version', 'Home：', 'Target：']) assert.ok(!text.includes(term), term);
  await fit(page, 'desktop default');
  await shot(page, '01-target-home-b-1440.png');
});

await check('02 原对话与目标 Studio 双向深链接读取同一请求，返回不改 Home', async () => {
  const sourceEntry = page.locator('.request-card[data-request-id="release-current"] [data-action="source"]');
  await sourceEntry.click();
  await expect(page.locator('#conversationView')).toBeVisible();
  await expect(page.locator('#sourceRequestCard')).toHaveAttribute('data-request-id', 'release-current');
  await expect(page.locator('#sourceRequestCard')).toHaveAttribute('data-request-status', 'pending');
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'B');
  await expect(page.locator('#product')).toHaveAttribute('data-page', 'B');
  await shot(page, '02-source-deep-link-1440.png');
  await page.locator('#sourceRequestCard [data-action="target"]').click();
  await expect(page.locator('#targetView')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-selected-request', 'release-current');
  await expect(page.locator('#originBar')).toBeVisible();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'pending');
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'B');
  await page.reload();
  await expect(page.locator('#targetView')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-selected-request', 'release-current');
  await expect(page.locator('#originBar')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'B');
  await page.locator('#backToOrigin').click();
  await expect(page.locator('#conversationView')).toBeVisible();
  await expect(page.locator('#sourceRequestCard [data-action="target"]')).toBeFocused();
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'B');
  await page.goBack();
  await expect(page.locator('#targetView')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-selected-request', 'release-current');
  await page.goForward();
  await expect(page.locator('#conversationView')).toBeVisible();
  await expect(page.locator('#sourceRequestCard')).toHaveAttribute('data-request-id', 'release-current');
});

await check('03 同 payload 重复请求复用并引导打开，记录数不增加', async () => {
  await page.locator('#sourceRequestCard [data-action="duplicate"]').click();
  await expect(page.locator('#sourceDedup')).toBeVisible();
  await expect(page.locator('#sourceDedup')).toHaveAttribute('data-reused-request', 'release-current');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '6');
  await expect(page.locator('#product')).toHaveAttribute('data-dedup-reuse-count', '1');
  await page.locator('#openReusedRequest').click();
  await expect(page.locator('#dedupNotice')).toBeVisible();
  await expect(page.locator('#product')).toHaveAttribute('data-selected-request', 'release-current');
  await expect(page.locator('.request-card[data-request-id="release-earlier"]')).toHaveAttribute('data-request-status', 'pending');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '6');
  await shot(page, '07-dedup-reused-1440.png');
});

await check('04 筛选 tabs 支持方向键/Home/End，历史重复完整保留', async () => {
  await reset(page);
  const active = page.locator('#tab-active');
  const all = page.locator('#tab-all');
  const closed = page.locator('#tab-closed');
  await active.focus();
  await page.keyboard.press('ArrowRight');
  await expect(all).toBeFocused();
  await expect(all).toHaveAttribute('aria-selected', 'true');
  await expect(page.locator('.request-card')).toHaveCount(6);
  await shot(page, '05-history-duplicates-1440.png');
  await page.keyboard.press('Home');
  await expect(active).toBeFocused();
  await page.keyboard.press('End');
  await expect(closed).toBeFocused();
  await expect(page.locator('.request-card')).toHaveCount(3);
  await page.keyboard.press('ArrowLeft');
  await expect(all).toBeFocused();
  await expect(page.locator('.request-card[data-request-id="release-earlier"]')).toContainText('相同内容的较早记录');
  await expect(page.locator('.request-card[data-request-id="release-earlier"] [data-action="source"]')).toHaveCount(0);
  await expect(page.locator('.request-card[data-request-id="release-cancelled"]')).toBeVisible();
  await expect(page.locator('.request-card[data-request-id="release-expired"]')).toBeVisible();
});

await check('05 统一 ConfirmDialog 使用自然业务文案，Escape 零效果并恢复焦点', async () => {
  await reset(page);
  await openConfirm(page);
  await expect(dialog.locator('#dialogTitle')).toHaveText('更新发布清单');
  await expect(dialog.locator('#dialogDescription')).toContainText('课程生产 A');
  await expect(dialog.locator('#dialogDescription')).toContainText('只执行这一项操作');
  const text = await dialog.innerText();
  for (const term of ['request ID', 'payload', 'hash', 'confirmation key', '409', 'version']) assert.ok(!text.includes(term), term);
  await shot(page, '03-confirm-dialog-1440.png');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(page.locator('.request-card[data-request-id="release-current"] [data-action="confirm"]')).toBeFocused();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '0');
});

await check('06 Dialog 双向焦点圈定、backdrop 取消与焦点恢复', async () => {
  await openConfirm(page);
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.locator('#dialogCancel')).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  const box = await dialog.boundingBox();
  await page.mouse.click(Math.max(1, box.x - 10), Math.max(1, box.y - 10));
  await expect(dialog).toBeHidden();
  await expect(page.locator('.request-card[data-request-id="release-current"] [data-action="confirm"]')).toBeFocused();
});

await check('07 Enter 单次提交、busy 禁 Escape，confirming 后只有一份结果', async () => {
  await openConfirm(page);
  await page.locator('#dialogConfirm').focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('#dialogCancel')).toBeDisabled();
  await page.keyboard.press('Escape');
  await page.keyboard.press('Enter');
  const busyBox = await dialog.boundingBox();
  await page.mouse.click(Math.max(1, busyBox.x - 10), Math.max(1, busyBox.y - 10));
  await expect(dialog).toBeVisible();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'confirming');
  await finishDialog(page);
  const card = page.locator('.request-card[data-request-id="release-current"]');
  await expect(card).toHaveAttribute('data-request-status', 'confirmed');
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('.request-card[data-request-id="release-earlier"]')).toHaveAttribute('data-request-status', 'pending');
  await shot(page, '04-confirmed-result-1440.png');
});

await check('08 重复确认与刷新只恢复同一结果，effect count 不增加', async () => {
  await page.locator('#tab-all').click();
  await page.locator('.request-card[data-request-id="release-current"] [data-action="detail"]').click();
  await expect(dialog).toContainText('无需重复确认');
  await expect(page.locator('#dialogConfirm')).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(page.locator('.request-card[data-request-id="release-current"] [data-action="detail"]')).toBeFocused();
  await page.reload();
  await page.locator('#tab-all').click();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'confirmed');
});

await check('09 取消也复用统一 Dialog，终态不可再确认', async () => {
  await reset(page);
  await page.locator('.request-card[data-request-id="release-current"] [data-action="cancel"]').click();
  await expect(dialog.locator('#dialogTitle')).toHaveText('取消这项操作？');
  await expect(dialog.locator('#dialogDescription')).toContainText('不会影响其他待确认项或历史重复');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await page.locator('#tab-all').click();
  const card = page.locator('.request-card[data-request-id="release-current"]');
  await expect(card).toHaveAttribute('data-request-status', 'cancelled');
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(card.locator('[data-action="confirm"]')).toHaveCount(0);
  await card.locator('[data-action="detail"]').click();
  await expect(page.locator('#dialogConfirm')).toBeHidden();
  await page.keyboard.press('Escape');
});

await check('10 confirming 通过权威重读恢复，重复读取不重复提交', async () => {
  await reset(page);
  await select(page, '#readSelect', 'confirming');
  const card = page.locator('.request-card[data-request-id="share-progress"]');
  await expect(card).toHaveAttribute('data-request-status', 'confirming');
  await expect(card).toContainText('重新读取不会再次提交');
  await shot(page, '06-confirming-1440.png');
  await card.locator('[data-action="source"]').click();
  await expect(page.locator('#sourceRequestCard')).toHaveAttribute('data-request-id', 'share-progress');
  await expect(page.locator('#conversationTitle')).toHaveText('本地化发布准备');
  await expect(page.locator('#sourceRequestCard')).toContainText('分享课程资料包');
  await expect(page.locator('#sourceRequestCard')).not.toContainText('更新发布清单');
  await page.locator('#sourceRequestCard [data-action="target"]').click();
  await expect(page.locator('#product')).toHaveAttribute('data-selected-request', 'share-progress');
  await card.locator('[data-action="refresh"]').click();
  await expect(card).toHaveAttribute('data-request-status', 'confirmed');
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await card.locator('[data-action="refresh"]').click();
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#toast')).toContainText('没有重复提交');
});

await check('11 confirmed/cancelled/expired 均使用只读状态卡', async () => {
  await reset(page);
  await page.locator('#tab-closed').click();
  await expect(page.locator('[data-request-status="confirmed"]')).toHaveCount(1);
  await expect(page.locator('[data-request-status="cancelled"]')).toHaveCount(1);
  await expect(page.locator('[data-request-status="expired"]')).toHaveCount(1);
  for (const id of ['release-expired', 'release-cancelled', 'workflow-confirmed']) {
    const card = page.locator(`.request-card[data-request-id="${id}"]`);
    await expect(card.locator('[data-action="confirm"], [data-action="cancel"]')).toHaveCount(0);
    await card.locator('[data-action="detail"]').click();
    await expect(page.locator('#dialogConfirm')).toBeHidden();
    await page.keyboard.press('Escape');
  }
});

await check('12 双击完成当前项只有一次效果，且不自动清理或确认历史重复', async () => {
  await reset(page);
  await openConfirm(page);
  await page.locator('#dialogConfirm').dblclick();
  await finishDialog(page);
  await page.locator('#tab-all').click();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'confirmed');
  await expect(page.locator('.request-card[data-request-id="release-earlier"]')).toHaveAttribute('data-request-status', 'pending');
  await expect(page.locator('.request-card[data-request-id="release-cancelled"]')).toHaveAttribute('data-request-status', 'cancelled');
  await expect(page.locator('.request-card[data-request-id="release-expired"]')).toHaveAttribute('data-request-status', 'expired');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '6');
});

await check('13 owner viewer 可读取自己的详情，但不能确认或取消', async () => {
  await reset(page);
  await select(page, '#roleSelect', 'owner-viewer');
  const card = page.locator('.request-card[data-request-id="release-current"]');
  await expect(card).toContainText('你是发起者，但当前仅可查看');
  await expect(card.locator('[data-action="confirm"]')).toBeDisabled();
  await expect(card.locator('[data-action="cancel"]')).toBeDisabled();
  await card.locator('[data-action="detail"]').click();
  await expect(dialog).toContainText('待确认');
  await expect(dialog).toContainText('课程生产 A');
  await expect(page.locator('#dialogConfirm')).toBeHidden();
  await page.keyboard.press('Escape');
  await shot(page, '08-owner-viewer-1440.png');
  await page.evaluate(() => {
    openDialog('release-current', 'confirm');
    openDialog('release-current', 'cancel');
  });
  await expect(dialog).toBeHidden();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '0');
});

await check('14 non-owner 集合与深链接均不泄露他人请求或写入口', async () => {
  await reset(page);
  await select(page, '#roleSelect', 'non-owner');
  await expect(page.locator('.request-card')).toHaveCount(0);
  await expect(page.locator('#requestList')).toContainText('这里没有由你发起的操作');
  await openLab(page);
  await page.locator('#demoOpenDeepLink').click();
  await closeLab(page);
  await expect(page.locator('#requestList')).toContainText('找不到这项操作');
  await expect(page.locator('#requestList')).not.toContainText('更新发布清单');
  await expect(page.locator('[data-action="confirm"], [data-action="cancel"]')).toHaveCount(0);
  await page.evaluate(() => {
    openDialog('release-current', 'confirm');
    openDialog('release-current', 'cancel');
  });
  await expect(dialog).toBeHidden();
  await expect(page.locator('#requestList')).toContainText('找不到这项操作');
});

await check('15 已撤权只显示访问结果，重新检查不恢复权限', async () => {
  await reset(page);
  await select(page, '#roleSelect', 'revoked');
  await expect(page.locator('#requestList')).toContainText('无法访问此 Workspace');
  await expect(page.locator('.request-card')).toHaveCount(0);
  await shot(page, '11-revoked-1440.png');
  await page.locator('[data-action="retry-access"]').click();
  await expect(page.locator('#toast')).toContainText('仍无法访问');
  await expect(page.locator('#product')).toHaveAttribute('data-role', 'revoked');
});

await check('16 确认时撤权零效果，关闭后进入一致的访问状态', async () => {
  await reset(page);
  await select(page, '#faultSelect', 'revoked');
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('无法访问这项操作');
  await expect(dialog).not.toContainText('课程介绍.pdf');
  const revokedRequest = await page.evaluate(() => JSON.parse(sessionStorage.getItem('studio-agent-confirmations-prototype-v1')).find((request) => request.id === 'release-current'));
  assert.equal(revokedRequest.status, 'pending');
  assert.equal(revokedRequest.effectCount, 0);
  await page.locator('#dialogCancel').click();
  await expect(page.locator('#requestList')).toContainText('无法访问此 Workspace');
});

await check('17 404 深链接使用同形不可见反馈并可返回自己的集合', async () => {
  await reset(page);
  await select(page, '#readSelect', 'missing');
  await page.reload();
  await expect(page.locator('#requestList')).toContainText('找不到这项操作');
  await expect(page.locator('#requestList')).not.toContainText('404');
  await expect(page.locator('#requestList')).not.toContainText('missing');
  await shot(page, '12-not-found-1440.png');
  await page.locator('[data-action="clear-selection"]').click();
  await expect(page.locator('.request-card')).toHaveCount(3);
});

await check('18 暂时失败保留 Dialog 和请求，直接重试可恢复', async () => {
  await reset(page);
  await select(page, '#faultSelect', 'error');
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('暂时无法完成确认');
  await expect(dialog).toContainText('本次没有执行操作');
  await expect(dialog).not.toContainText('500');
  await shot(page, '13-transient-error-1440.png');
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '0');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '1');
});

await check('19 取消暂时失败保持 pending，重试后只取消当前项', async () => {
  await reset(page);
  await select(page, '#faultSelect', 'error');
  await page.locator('.request-card[data-request-id="release-current"] [data-action="cancel"]').click();
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('暂时无法取消');
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'pending');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await page.locator('#tab-all').click();
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-request-status', 'cancelled');
  await expect(page.locator('.request-card[data-request-id="release-earlier"]')).toHaveAttribute('data-request-status', 'pending');
});

await check('20 409 返回最新权威内容并要求再次人工确认', async () => {
  await reset(page);
  await select(page, '#faultSelect', 'conflict');
  await openConfirm(page);
  await expect(dialog).not.toContainText('审核摘要.md');
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('data-conflict', 'true');
  await expect(dialog).toContainText('内容刚刚有更新');
  await expect(dialog).toContainText('审核摘要.md');
  await expect(dialog).toContainText('刚才没有执行任何操作');
  await expect(dialog).not.toContainText('409');
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '0');
  await shot(page, '09-conflict-latest-1440.png');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '1');
  await page.locator('#tab-all').click();
  await page.locator('.request-card[data-request-id="release-current"] [data-action="source"]').click();
  await expect(page.locator('#sourceRequestCard')).toContainText('审核摘要.md');
});

await check('21 无选中会话且 Agent 不可用仍可独立完成确认', async () => {
  await reset(page);
  await select(page, '#contextSelect', 'offline');
  await expect(page.locator('#sessionContext')).toHaveText('未选择对话');
  await expect(page.locator('#agentContext')).toHaveText('Agent 不可用');
  await expect(page.locator('#contextNotice')).toContainText('仍可直接读取和处理');
  await shot(page, '10-offline-no-session-1440.png');
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(page.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '1');
});

await check('22 home=A/page=A 使用同一中心与双入口，不发生隐式切换', async () => {
  await reset(page);
  await select(page, '#contextSelect', 'same');
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'A');
  await expect(page.locator('#product')).toHaveAttribute('data-page', 'A');
  await expect(page.locator('#homeContext')).toContainText('课程生产 A');
  await shot(page, '17-home-a-target-1440.png');
  await page.locator('.request-card[data-request-id="release-current"] [data-action="source"]').click();
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'A');
  await page.locator('#sourceRequestCard [data-action="target"]').click();
  await expect(page.locator('#product')).toHaveAttribute('data-home', 'A');
  await expect(page.locator('#product')).toHaveAttribute('data-page', 'A');
});

await check('23 390px 目标中心无横溢，tabs 与操作均为 44px 可命中', async () => {
  const mobile = await fresh(390, 844, true);
  await fit(mobile, '390 target');
  for (const selector of ['#tab-active', '#tab-all', '#tab-closed', '[data-request-id="release-current"] [data-action="confirm"]', '[data-request-id="release-current"] [data-action="cancel"]']) await hitTest(mobile, selector);
  await shot(mobile, '14-mobile-target-390.png');
  await mobile.locator('#tab-all').tap();
  await expect(mobile.locator('#tab-all')).toBeFocused();
});

await check('24 390px Dialog 双向圈定、44px 操作、busy 禁 Escape 与焦点恢复', async () => {
  const mobile = await fresh(390, 844, true);
  const trigger = mobile.locator('.request-card[data-request-id="release-current"] [data-action="confirm"]');
  await trigger.tap();
  await expect(mobile.locator('#actionDialog')).toBeVisible();
  await fit(mobile, '390 dialog');
  const rect = await mobile.locator('#actionDialog').boundingBox();
  assert.ok(rect.x >= 0 && rect.x + rect.width <= 390);
  await hitTest(mobile, '#dialogConfirm');
  await hitTest(mobile, '#dialogCancel');
  await shot(mobile, '15-mobile-dialog-390.png');
  await mobile.keyboard.press('Tab');
  await expect(mobile.locator('#dialogCancel')).toBeFocused();
  await mobile.keyboard.press('Shift+Tab');
  await expect(mobile.locator('#dialogConfirm')).toBeFocused();
  await mobile.keyboard.press('Escape');
  await expect(mobile.locator('#actionDialog')).toBeHidden();
  await expect(trigger).toBeFocused();
  await trigger.tap();
  await mobile.locator('#dialogConfirm').tap();
  await expect(mobile.locator('#actionDialog')).toHaveAttribute('aria-busy', 'true');
  await mobile.keyboard.press('Escape');
  await expect(mobile.locator('#actionDialog')).toBeVisible();
  await expect(mobile.locator('#actionDialog')).toBeHidden({ timeout: 5000 });
  await expect(mobile.locator('.request-card[data-request-id="release-current"]')).toHaveAttribute('data-effect-count', '1');
});

await check('25 长 Workspace/操作内容在桌面与移动均可换行且无横溢', async () => {
  const desktop = await fresh();
  await select(desktop, '#contextSelect', 'long');
  await expect(desktop.locator('#pageWorkspace')).toContainText('超长名称示例');
  await fit(desktop, 'desktop long target');
  await openConfirm(desktop);
  await expect(desktop.locator('#actionDialog')).toContainText('超长业务内容');
  await fit(desktop, 'desktop long dialog');
  await desktop.keyboard.press('Escape');
  const mobile = await fresh(390, 844, true);
  await select(mobile, '#contextSelect', 'long');
  await mobile.locator('#tab-all').tap();
  await fit(mobile, '390 long history');
  await hitTest(mobile, '[data-request-id="release-current"] [data-action="confirm"]');
  await shot(mobile, '16-mobile-long-history-390.png');
});

await check('26 本地 composer 不创建请求，最终无脚本错误和外部请求', async () => {
  await reset(page);
  await openLab(page);
  await page.locator('#demoOpenSource').click();
  await closeLab(page);
  await page.locator('#composerInput').fill('补充一个本地问题');
  await page.locator('#sendMessage').click();
  await expect(page.locator('#followupMessages')).toContainText('补充一个本地问题');
  await expect(page.locator('#followupMessages')).toContainText('没有创建新操作');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '6');
  assert.deepEqual(errors, []);
  assert.ok(requests.every((value) => value.startsWith(localPrefix)), JSON.stringify(requests));
});

console.log(JSON.stringify({
  chromium: browser.version(),
  playwright: '1.61.1',
  checks: passed.length,
  passed,
  pageErrors: errors,
  requests: requests.length,
  screenshots: 17,
}, null, 2));
for (const context of contexts) await context.close();
await browser.close();
