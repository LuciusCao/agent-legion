import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';

const playwrightModule = process.env.PLAYWRIGHT_MODULE
  ?? new URL('../../../frontend/node_modules/@playwright/test/index.mjs', import.meta.url).href;
const viteModule = process.env.VITE_MODULE
  ?? new URL('../../../frontend/node_modules/vite/dist/node/index.js', import.meta.url).href;
const [{ chromium, expect }, { createServer }] = await Promise.all([
  import(playwrightModule),
  import(viteModule),
]);
const browser = await chromium.launch({ headless: true });
const url = new URL('index.html', import.meta.url).href;
const localPrefix = new URL('./', import.meta.url).href;
const frontendRoot = new URL('../../../frontend/', import.meta.url).pathname;
const out = new URL('screenshots/', import.meta.url);
await mkdir(out, { recursive: true });
const passed = [];
const errors = [];
const requests = [];
const contexts = [];

async function check(name, fn) {
  await fn();
  passed.push(name);
  console.log(`PASS ${name}`);
}

await check('01 生产 ACP 归并与 actionRequestFromToolCall 接受合法 manifest 回执并拒绝无效回执', async () => {
  const server = await createServer({
    root: frontendRoot,
    configFile: false,
    appType: 'custom',
    server: { middlewareMode: true },
    optimizeDeps: { noDiscovery: true, include: [] },
    logLevel: 'silent',
  });
  try {
    const { actionRequestFromToolCall } = await server.ssrLoadModule('/src/features/workflowStudio/chat/studioAgentActionRequests.ts');
    const { groupToolCalls } = await server.ssrLoadModule('/src/features/workflowStudio/chat/studioChatMessages.ts');
    const request = {
      id: 'req-demo',
      target_workspace_id: 'A',
      action: {
        kind: 'release_manifest_update',
        artifact_names: ['课程介绍.pdf', '学习目标.md'],
        expected_revision: 3,
        expected_manifest_hash: 'b'.repeat(64),
      },
      status: 'pending',
      version: 1,
      requested_by: 'user-demo',
      confirmed_by: null,
      payload_hash: 'a'.repeat(64),
      result: null,
      created_at: '2026-12-17T08:00:00Z',
      expires_at: '2026-12-17T09:00:00Z',
      resolved_at: null,
    };
    const outputText = JSON.stringify({ request });
    const calls = groupToolCalls([
      { kind: 'tool_call', content: { toolCallId: 'call-demo', title: 'request_release_manifest_update', status: 'pending', rawInput: { target_workspace_id: 'A' } } },
      { kind: 'tool_call', content: { toolCallId: 'call-demo', title: 'request_release_manifest_update', status: 'completed', rawOutput: { content: [{ type: 'text', text: outputText }] } } },
    ]);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].status, 'completed');
    assert.equal(calls[0].outputText, outputText);
    const valid = actionRequestFromToolCall(calls[0]);
    assert.equal(valid?.id, 'req-demo');
    assert.equal(valid?.action.kind, 'release_manifest_update');
    const variants = {
      failed: { ...calls[0], status: 'failed' },
      wrongTool: { ...calls[0], title: 'request_package_share' },
      missingOwner: { ...calls[0], outputText: JSON.stringify({ request: { ...request, requested_by: undefined } }) },
      missingTarget: { ...calls[0], outputText: JSON.stringify({ request: { ...request, target_workspace_id: '' } }) },
      missingExpiry: { ...calls[0], outputText: JSON.stringify({ request: { ...request, expires_at: undefined } }) },
      badHash: { ...calls[0], outputText: JSON.stringify({ request: { ...request, payload_hash: 'bad' } }) },
      badVersion: { ...calls[0], outputText: JSON.stringify({ request: { ...request, version: '1' } }) },
      malformed: { ...calls[0], outputText: 'not json' },
    };
    for (const [name, call] of Object.entries(variants)) assert.equal(actionRequestFromToolCall(call), null, name);
  } finally {
    await server.close();
  }
});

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

async function reset(page) {
  if (await page.locator('#actionDialog').isVisible()) await page.keyboard.press('Escape');
  await page.evaluate(() => window.prototypeTest.reset());
}

async function shot(page, name) {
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

async function openConfirm(page) {
  await page.locator('.action-card[data-request-id="req-release-manifest"] [data-action="confirm"]').click();
  await expect(page.locator('#actionDialog')).toBeVisible();
}

async function finishDialog(page) {
  await expect(page.locator('#actionDialog')).toBeHidden({ timeout: 5000 });
}

const page = await fresh();
const dialog = page.locator('#actionDialog');
const card = page.locator('.action-card[data-request-id="req-release-manifest"]');

await check('02 默认仅有 B 原对话中的一张 target=A 待确认卡，无旧页面或演练区', async () => {
  await expect(page.locator('#pageWorkspace')).toHaveText('Workspace B');
  await expect(page.locator('.action-card')).toHaveCount(1);
  await expect(card).toHaveAttribute('data-target-workspace', 'A');
  await expect(card).toHaveAttribute('data-request-status', 'pending');
  await expect(card).toContainText('保存发布清单');
  await expect(card).toContainText('Workspace A');
  await expect(card).toContainText('课程介绍.pdf、学习目标.md');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '1');
  await expect(page.locator('#demoLab, #targetView, #requestPanel, #backToOrigin')).toHaveCount(0);
  const text = await page.locator('#product').innerText();
  for (const term of ['Home', 'Target', '任务记录', '历史重复', 'request ID', 'payload', 'hash', 'confirmation key']) assert.ok(!text.includes(term), term);
  assert.equal(page.url(), url);
  await fit(page, 'desktop original conversation');
  await shot(page, '01-conversation-pending-1440.png');
});

await check('03 原卡片打开现有确认 Dialog，Escape 零效果并恢复焦点', async () => {
  await openConfirm(page);
  await expect(dialog.locator('#dialogTitle')).toHaveText('保存发布清单');
  await expect(dialog.locator('#dialogDescription')).toContainText('2 个发布输出完整保存到「Workspace A」');
  await expect(dialog.locator('#dialogDescription')).toContainText('不会直接发布 Workflow 或代码');
  await expect(page.locator('#dialogConfirm')).toHaveText('保存清单');
  const text = await dialog.innerText();
  for (const term of ['request ID', 'payload', 'hash', 'version', 'confirmation key', 'Home', 'Target']) assert.ok(!text.includes(term), term);
  await shot(page, '02-confirmation-dialog-1440.png');
  await page.keyboard.press('Escape');
  await expect(dialog).toBeHidden();
  await expect(card.locator('[data-action="confirm"]')).toBeFocused();
  await expect(card).toHaveAttribute('data-effect-count', '0');
});

await check('04 Dialog 双向焦点圈定与 backdrop 取消', async () => {
  await openConfirm(page);
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(page.locator('#dialogCancel')).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  const box = await dialog.boundingBox();
  await page.mouse.click(Math.max(1, box.x - 10), Math.max(1, box.y - 10));
  await expect(dialog).toBeHidden();
  await expect(card.locator('[data-action="confirm"]')).toBeFocused();
});

await check('05 Enter 单次提交、busy 禁 Escape/backdrop，结果留在原对话原位置', async () => {
  const before = page.url();
  await openConfirm(page);
  await page.locator('#dialogConfirm').focus();
  await page.keyboard.press('Enter');
  await expect(dialog).toHaveAttribute('aria-busy', 'true');
  await expect(page.locator('#dialogCancel')).toBeDisabled();
  await page.keyboard.press('Escape');
  const box = await dialog.boundingBox();
  await page.mouse.click(Math.max(1, box.x - 10), Math.max(1, box.y - 10));
  await expect(dialog).toBeVisible();
  await expect(card).toHaveAttribute('data-request-status', 'confirming');
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-request-status', 'confirmed');
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(card).toContainText('发布清单已保存到「Workspace A」');
  await expect(page.locator('.action-card')).toHaveCount(1);
  await expect(page.locator('#sourceAgentMessage')).toContainText('操作已完成');
  assert.equal(page.url(), before);
  await shot(page, '03-conversation-confirmed-1440.png');
});

await check('06 重复确认和刷新只恢复同一结果', async () => {
  await card.locator('[data-action="refresh"]').click();
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await page.evaluate(() => window.prototypeTest.openDialog('req-release-manifest', 'confirm'));
  await expect(dialog).toBeHidden();
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await page.reload();
  await expect(card).toHaveAttribute('data-request-status', 'confirmed');
  await expect(card).toHaveAttribute('data-effect-count', '1');
});

await check('07 同 payload 复用原卡片并显示提示，pending 数不增加', async () => {
  await reset(page);
  const reused = await page.evaluate(() => window.prototypeTest.reuseSamePayload());
  assert.equal(reused, 'req-release-manifest');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '1');
  await expect(page.locator('#product')).toHaveAttribute('data-reused-request', 'req-release-manifest');
  await expect(page.locator('#dedupNote')).toContainText('已复用上方待确认卡片，没有新建操作');
  await expect(page.locator('.action-card')).toHaveCount(1);
  await shot(page, '04-dedup-reused-1440.png');
  await page.evaluate(() => window.prototypeTest.reuseSamePayload());
  const current = await page.evaluate(() => window.prototypeTest.getState());
  assert.equal(current.requests.length, 1);
  assert.equal(current.dedupReuseCount, 2);
});

await check('08 双击只有一次效果，独立历史场景不被自动确认或清理', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.seedDuplicates());
  await expect(page.locator('.action-card')).toHaveCount(4);
  await openConfirm(page);
  await page.locator('#dialogConfirm').dblclick();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('.action-card[data-request-id="release-pending"]')).toHaveAttribute('data-request-status', 'pending');
  await expect(page.locator('.action-card[data-request-id="release-cancelled"]')).toHaveAttribute('data-request-status', 'cancelled');
  await expect(page.locator('.action-card[data-request-id="release-expired"]')).toHaveAttribute('data-request-status', 'expired');
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '4');
});

await check('09 取消复用同一 Dialog 并在原位置留下取消结果', async () => {
  await reset(page);
  await card.locator('[data-action="cancel"]').click();
  await expect(dialog.locator('#dialogTitle')).toHaveText('取消这项操作？');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-request-status', 'cancelled');
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(card.locator('[data-action="confirm"]')).toHaveCount(0);
  await expect(page.locator('#sourceAgentMessage')).toContainText('操作已取消');
});

await check('10 confirming/confirmed/cancelled/expired 均保持只读结果边界', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setStatus('confirming'));
  await expect(card).toContainText('正在执行');
  await card.locator('[data-action="refresh"]').click();
  await expect(card).toHaveAttribute('data-request-status', 'confirmed');
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await card.locator('[data-action="refresh"]').click();
  await expect(card).toHaveAttribute('data-effect-count', '1');
  for (const status of ['cancelled', 'expired', 'confirmed']) {
    await page.evaluate((value) => window.prototypeTest.setStatus(value), status);
    await expect(card).toHaveAttribute('data-request-status', status);
    await expect(card.locator('[data-action="confirm"], [data-action="cancel"]')).toHaveCount(0);
  }
});

await check('11 owner viewer 可读但写操作禁用，直接调用也不能绕过', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setRole('owner-viewer'));
  await expect(card).toContainText('仅查看');
  await expect(card.locator('[data-action="confirm"]')).toBeDisabled();
  await expect(card.locator('[data-action="cancel"]')).toBeDisabled();
  await expect(card.locator('[data-action="refresh"]')).toBeEnabled();
  await page.evaluate(() => {
    window.prototypeTest.openDialog('req-release-manifest', 'confirm');
    window.prototypeTest.openDialog('req-release-manifest', 'cancel');
  });
  await expect(dialog).toBeHidden();
  await expect(card).toHaveAttribute('data-effect-count', '0');
});

await check('12 non-owner 与撤权不泄露内容或开放写操作', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setRole('non-owner'));
  await expect(page.locator('.action-card')).toHaveCount(0);
  await expect(page.locator('.empty-card')).toContainText('无法读取这项操作');
  await expect(page.locator('.empty-card')).not.toContainText('Workspace A');
  await page.evaluate(() => window.prototypeTest.openDialog('req-release-manifest', 'confirm'));
  await expect(dialog).toBeHidden();
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setRole('revoked'));
  await expect(page.locator('.empty-card')).toContainText('无法读取这项操作');
  await expect(page.locator('.empty-card')).not.toContainText('课程介绍.pdf');
  await page.locator('.empty-card [data-action="refresh"]').click();
  await expect(page.locator('#product')).toHaveAttribute('data-role', 'revoked');
});

await check('13 404 独立场景不创建替代请求或暴露协议细节', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setReadError('missing'));
  await expect(page.locator('.empty-card')).toContainText('找不到这项操作');
  await expect(page.locator('.empty-card')).not.toContainText('404');
  await expect(page.locator('.empty-card')).not.toContainText('missing');
  await expect(page.locator('.action-card')).toHaveCount(0);
  await page.locator('.empty-card [data-action="refresh"]').click();
  await expect(page.locator('#product')).toHaveAttribute('data-request-count', '1');
});

await check('14 暂时失败保留 Dialog 和请求，重试后原位置完成', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setFault('error'));
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('暂时无法完成确认');
  await expect(dialog).toContainText('本次没有执行操作');
  await expect(dialog).not.toContainText('500');
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-effect-count', '1');
});

await check('15 取消暂时失败保持 pending，重试后取消', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setFault('error'));
  await card.locator('[data-action="cancel"]').click();
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('暂时无法取消');
  await expect(card).toHaveAttribute('data-request-status', 'pending');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-request-status', 'cancelled');
});

await check('16 409 在原 Dialog 展示最新内容并再次人工确认', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setFault('conflict'));
  await openConfirm(page);
  await expect(dialog).not.toContainText('审核摘要.md');
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('data-conflict', 'true');
  await expect(dialog).toContainText('内容刚刚有更新');
  await expect(dialog).toContainText('审核摘要.md');
  await expect(dialog).toContainText('刚才没有执行任何操作');
  await expect(dialog).not.toContainText('409');
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(card).toContainText('发布输出（3 个）');
});

await check('17 确认时撤权零效果，Agent 不可用不影响已有原对话卡片', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setFault('revoked'));
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toHaveAttribute('aria-busy', 'false');
  await expect(dialog).toContainText('无法读取这项操作');
  await expect(dialog).not.toContainText('课程介绍.pdf');
  const current = await page.evaluate(() => window.prototypeTest.getState());
  assert.equal(current.requests[0].status, 'pending');
  assert.equal(current.requests[0].effectCount, 0);
  await page.locator('#dialogCancel').click();
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setContext('offline'));
  await expect(page.locator('#agentStatus')).toBeVisible();
  await openConfirm(page);
  await page.locator('#dialogConfirm').click();
  await finishDialog(page);
  await expect(card).toHaveAttribute('data-effect-count', '1');
});

await check('18 长 Workspace 与操作内容在桌面自然换行且无横溢', async () => {
  await reset(page);
  await page.evaluate(() => window.prototypeTest.setContext('long'));
  await expect(page.locator('#pageWorkspace')).toContainText('超长名称示例');
  await expect(card).toContainText('超长名称示例');
  await fit(page, 'desktop long conversation');
  await openConfirm(page);
  await expect(dialog).toContainText('超长名称示例');
  await expect(dialog).toContainText('长业务内容自然换行');
  await fit(page, 'desktop long dialog');
  await page.keyboard.press('Escape');
});

await check('19 390px 原对话与 Dialog 无横溢，44px 命中、焦点和 busy 正常', async () => {
  const mobile = await fresh(390, 844, true);
  const mobileCard = mobile.locator('.action-card[data-request-id="req-release-manifest"]');
  await fit(mobile, '390 conversation');
  await hitTest(mobile, '[data-request-id="req-release-manifest"] [data-action="confirm"]');
  await hitTest(mobile, '[data-request-id="req-release-manifest"] [data-action="cancel"]');
  await shot(mobile, '05-mobile-conversation-390.png');
  await mobileCard.locator('[data-action="confirm"]').tap();
  await expect(mobile.locator('#actionDialog')).toBeVisible();
  await fit(mobile, '390 dialog');
  const rect = await mobile.locator('#actionDialog').boundingBox();
  assert.ok(rect.x >= 0 && rect.x + rect.width <= 390);
  await hitTest(mobile, '#dialogConfirm');
  await hitTest(mobile, '#dialogCancel');
  await shot(mobile, '06-mobile-dialog-390.png');
  await mobile.keyboard.press('Tab');
  await expect(mobile.locator('#dialogCancel')).toBeFocused();
  await mobile.keyboard.press('Shift+Tab');
  await expect(mobile.locator('#dialogConfirm')).toBeFocused();
  await mobile.keyboard.press('Escape');
  await expect(mobileCard.locator('[data-action="confirm"]')).toBeFocused();
  await mobileCard.locator('[data-action="confirm"]').tap();
  await mobile.locator('#dialogConfirm').tap();
  await expect(mobile.locator('#actionDialog')).toHaveAttribute('aria-busy', 'true');
  await mobile.keyboard.press('Escape');
  await expect(mobile.locator('#actionDialog')).toBeVisible();
  await expect(mobile.locator('#actionDialog')).toBeHidden({ timeout: 5000 });
  await expect(mobileCard).toHaveAttribute('data-effect-count', '1');
});

await check('20 无旧目标页面遗留、脚本错误或外部请求', async () => {
  await reset(page);
  await expect(page.locator('#demoLab, #targetView, #requestPanel, #backToOrigin, #openCenterFromChat')).toHaveCount(0);
  const text = await page.locator('#product').innerText();
  for (const term of ['Home', 'Target', '任务记录', '历史重复']) assert.ok(!text.includes(term), term);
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
  screenshots: 6,
}, null, 2));
for (const context of contexts) await context.close();
await browser.close();
