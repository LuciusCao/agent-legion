import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';

const playwrightModule = process.env.PLAYWRIGHT_MODULE ?? new URL('../../../frontend/node_modules/@playwright/test/index.mjs', import.meta.url).href;
const { chromium, expect } = await import(playwrightModule);
const browser = await chromium.launch({ headless: true });
const url = new URL('index.html', import.meta.url).href;
const out = new URL('screenshots/', import.meta.url);
await mkdir(out, { recursive: true });
const passed = [], errors = [], requests = [], contexts = [];

async function fresh(width = 1440, height = 1000, touch = false) {
  const context = await browser.newContext({ viewport: { width, height }, locale: 'zh-CN', offline: true, ...(touch ? { isMobile: true, hasTouch: true } : {}) });
  contexts.push(context);
  const page = await context.newPage();
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('request', (request) => requests.push(request.url()));
  await page.goto(url);
  await expect(page.locator('#product')).toBeVisible();
  return page;
}
async function check(name, fn) { await fn(); passed.push(name); console.log(`PASS ${name}`); }
async function openLab(page) { await page.locator('#demoLab').evaluate((node) => { node.open = true; }); }
async function closeLab(page) { await page.locator('#demoLab').evaluate((node) => { node.open = false; }); }
async function openSecurity(page) { await openLab(page); await page.locator('#securityHarness').evaluate((node) => { node.open = true; }); }
async function select(page, selector, value) { await openLab(page); await page.locator(selector).selectOption(value); await closeLab(page); }
async function reset(page) {
  if (await page.locator('#actionDialog').isVisible()) await page.keyboard.press('Escape');
  if (await page.locator('#diffDialog').isVisible()) await page.keyboard.press('Escape');
  await openLab(page); await page.locator('#resetPrototype').click(); await closeLab(page);
}
async function confirm(page) { await page.locator('#dialogConfirm').click(); await expect(page.locator('#actionDialog')).toBeHidden(); }
async function fit(page, label) {
  const dimensions = await page.evaluate(() => ({ width: innerWidth, documentWidth: document.documentElement.scrollWidth, productWidth: document.querySelector('#product').scrollWidth, productClient: document.querySelector('#product').clientWidth }));
  assert.ok(dimensions.documentWidth <= dimensions.width, `${label}: ${JSON.stringify(dimensions)}`);
  assert.ok(dimensions.productWidth <= dimensions.productClient, `${label}: ${JSON.stringify(dimensions)}`);
}
async function productShot(page, name) {
  await closeLab(page);
  await page.locator('#product').screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
}
async function pageShot(page, name) {
  await closeLab(page);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
}
async function elementShot(page, selector, name) {
  await closeLab(page);
  await page.locator(selector).screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
}
async function hitTest(page, selector) {
  const locator = page.locator(selector);
  await locator.scrollIntoViewIfNeeded();
  const hit = await locator.evaluate((node) => {
    const box = node.getBoundingClientRect();
    const target = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
    return node.contains(target);
  });
  assert.ok(hit, `${selector} center must be clickable`);
}

const page = await fresh();
const cardB = page.locator('#card-B'), cardC = page.locator('#card-C'), cardD = page.locator('#card-D');
const actionDialog = page.locator('#actionDialog'), diffDialog = page.locator('#diffDialog');

await check('01 默认对话直接呈现单节点、多节点、版本与 Workflow 提醒', async () => {
  await expect(page.locator('#demoLab')).not.toHaveAttribute('open', '');
  for (const card of [cardB, cardC, cardD]) {
    await expect(card).toBeVisible();
    await expect(card).toContainText('Workspace A');
    await expect(card).toContainText('capability');
    await expect(card).toContainText('节点代码发布');
    await expect(card).toHaveAttribute('data-effect-count', '0');
    await expect(card).toHaveAttribute('data-status', 'pending');
  }
  await expect(cardB).toContainText('text.normalize');
  await expect(cardC).toContainText('result.validate');
  await expect(cardD).toContainText('output.format');
  await expect(page.locator('#publish-B')).toBeVisible();
  await expect(page.locator('#publish-C')).toBeVisible();
  await expect(page.locator('#publish-D')).toBeVisible();
  await expect(page.locator('#product select')).toHaveCount(0);
  await expect(page.locator('#product')).not.toContainText('全部发布');
  await cardB.locator('.version-details summary').click();
  await expect(cardB).toContainText('fd4bb8c4a0846c0664f7bbaa444e8a6aa693f9332602869f08766331f566c6b1');
  await expect(cardB).toContainText('8dc065a0f2f3101202ab05b08defc7b1b1573d0b1414313fab66cc2e67abdf2d');
  await cardB.locator('.version-details summary').click();
  await expect(page.locator('#workflowReminder')).toContainText('Workflow 已更新');
  await expect(page.locator('#workflowReminder')).toContainText('不会随 Workflow 自动发布');
  await expect(page.locator('#workflowReminder')).toHaveAttribute('data-pending-nodes', 'B,C,D');
  await page.locator('#title-B').scrollIntoViewIfNeeded();
  await fit(page, 'desktop-default');
  await productShot(page, '01-single-pending-desktop.png');
});

await check('02 代码 diff 只读且 Escape 恢复焦点', async () => {
  await page.locator('#diff-B').click();
  await expect(diffDialog).toBeVisible();
  await expect(diffDialog).toContainText('当前生效 v3');
  await expect(diffDialog).toContainText('待发布草稿 v4');
  await expect(diffDialog).toContainText('ctx.input.get');
  await expect(diffDialog).toContainText('此处只读，不会保存或发布');
  await pageShot(page, '02-code-diff-desktop.png');
  await page.keyboard.press('Escape');
  await expect(diffDialog).toBeHidden();
  await expect(page.locator('#diff-B')).toBeFocused();
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
});

await check('03 Dialog 双向焦点圈定与 Escape 零副作用', async () => {
  await page.locator('#publish-B').click();
  await expect(actionDialog).toBeVisible();
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  await expect(actionDialog).toContainText('只发布节点 B');
  await page.keyboard.press('Tab');
  await expect(actionDialog.locator('.version-details summary')).toBeFocused();
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(actionDialog).toBeHidden();
  await expect(page.locator('#publish-B')).toBeFocused();
  await expect(cardB).toContainText('已取消本次确认');
  await expect(cardB).toContainText('草稿仍可继续编辑');
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
});

await check('04 backdrop 取消保留草稿与生效版本', async () => {
  await page.locator('#publish-B').click();
  await expect(actionDialog).toBeVisible();
  await page.mouse.click(3, 3);
  await expect(actionDialog).toBeHidden();
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await expect(cardB).toHaveAttribute('data-active-hash', 'fd4bb8c4a0846c0664f7bbaa444e8a6aa693f9332602869f08766331f566c6b1');
});

await check('05 发布结果、双击、刷新与重复确认均只有一份效果', async () => {
  await page.locator('#publish-B').click();
  await page.locator('#dialogConfirm').dblclick({ delay: 20 });
  await expect(actionDialog).toHaveAttribute('data-busy', 'true');
  await expect(page.locator('#dialogConfirm')).toBeDisabled();
  await expect(actionDialog.locator('[data-dialog-close]')).toBeDisabled();
  await page.keyboard.press('Escape');
  await page.mouse.click(3, 3);
  await expect(actionDialog).toBeVisible();
  await expect(actionDialog).toBeHidden();
  await expect(cardB).toHaveAttribute('data-status', 'published');
  await expect(cardB).toHaveAttribute('data-effect-count', '1');
  await expect(cardB).toHaveAttribute('data-active-version', '4');
  await expect(cardB).toHaveAttribute('data-active-hash', '8dc065a0f2f3101202ab05b08defc7b1b1573d0b1414313fab66cc2e67abdf2d');
  await expect(cardC).toHaveAttribute('data-effect-count', '0');
  await expect(cardD).toHaveAttribute('data-effect-count', '0');
  await page.locator('#title-B').scrollIntoViewIfNeeded();
  await productShot(page, '03-single-result-desktop.png');
  await page.locator('#result-B').click();
  await expect(actionDialog).toContainText('重复确认只返回这份结果');
  await expect(actionDialog).toContainText('v4');
  await page.keyboard.press('Escape');
  await page.reload();
  await expect(page.locator('#card-B')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#card-B')).toHaveAttribute('data-status', 'published');
  await openSecurity(page);
  await page.locator('#securityTarget').selectOption('B');
  await page.locator('#replayConfirm').click();
  await expect(page.locator('#securityResult')).toHaveAttribute('data-new-effects', '0');
  await expect(page.locator('#securityResult')).toContainText('原发布结果');
  await expect(page.locator('#card-B')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#card-B')).toHaveAttribute('data-duplicate-count', '1');
  await closeLab(page);
});

await check('06 多节点逐项发布，不隐式绑定成原子操作', async () => {
  await page.locator('#publish-C').click();
  await expect(actionDialog).toContainText('本次只操作节点 C');
  await expect(actionDialog).toContainText('不会同时发布 Workflow A、节点 B或节点 D');
  await confirm(page);
  await expect(cardC).toHaveAttribute('data-status', 'published');
  await expect(cardC).toHaveAttribute('data-active-version', '8');
  await expect(cardC).toHaveAttribute('data-effect-count', '1');
  await expect(cardD).toHaveAttribute('data-status', 'pending');
  await expect(cardD).toHaveAttribute('data-active-version', '2');
  await expect(cardD).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#workflowReminder')).toHaveAttribute('data-pending-nodes', 'D');
  await page.locator('#multiRequests').scrollIntoViewIfNeeded();
  await productShot(page, '04-multi-independent-desktop.png');
});

await check('07 Workflow 提醒只定位待发布代码，不代替确认', async () => {
  await page.locator('#workflowReminder').scrollIntoViewIfNeeded();
  await expect(page.locator('#workflowReminder')).toContainText('节点 D');
  await elementShot(page, '#workflowReminder', '05-workflow-reminder-desktop.png');
  await page.locator('#locateDraft').click();
  await expect(page.locator('#title-D')).toBeFocused();
  await expect(actionDialog).toBeHidden();
  await expect(cardD).toHaveAttribute('data-effect-count', '0');
});

await check('08 expected_draft_hash 不匹配先零发布，再确认最新草稿', async () => {
  await reset(page);
  await select(page, '#conditionSelect', 'hash-mismatch');
  await page.locator('#publish-B').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogReviewAlert')).toBeVisible();
  await expect(actionDialog).toContainText('expected_draft_hash 不匹配');
  await expect(actionDialog).toContainText('最新草稿 v5');
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await expect(cardB).toHaveAttribute('data-draft-version', '5');
  await pageShot(page, '06-hash-mismatch-desktop.png');
  await confirm(page);
  await expect(cardB).toHaveAttribute('data-active-version', '5');
  await expect(cardB).toHaveAttribute('data-active-hash', '31384a3c905189b62a7fe0054c04845d01cf4be223df8ec8d29255999f955c97');
  await expect(cardB).toHaveAttribute('data-effect-count', '1');
});

await check('09 草稿被替换后摘要与 diff 同步到同一最新版本', async () => {
  await reset(page);
  await select(page, '#conditionSelect', 'draft-replaced');
  await page.locator('#publish-C').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogReviewAlert')).toContainText('原草稿已被另一份草稿替换');
  await expect(cardC).toHaveAttribute('data-active-version', '7');
  await expect(cardC).toHaveAttribute('data-draft-version', '10');
  await expect(cardC).toHaveAttribute('data-effect-count', '0');
  await page.keyboard.press('Escape');
  await page.locator('#diff-C').click();
  await expect(diffDialog).toContainText('替换后的草稿只保留必填字段检查');
  await expect(diffDialog).toContainText('待发布草稿 v10');
  await expect(diffDialog.locator('.diff-code')).toContainText('return {"valid": False, "field": "text"}');
  await expect(diffDialog.locator('.diff-code')).not.toContainText('"reason": "type"');
  await page.keyboard.press('Escape');
  await page.locator('#publish-C').click();
  await confirm(page);
  await expect(cardC).toHaveAttribute('data-active-version', '10');
  await expect(cardC).toHaveAttribute('data-effect-count', '1');
});

await check('10 capability 变化使旧请求失效且草稿保留', async () => {
  await reset(page);
  await select(page, '#conditionSelect', 'capability-changed');
  await page.locator('#publish-D').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogErrorAlert')).toContainText('capability 已变化');
  await expect(actionDialog).toContainText('output.format.strict');
  await expect(page.locator('#dialogConfirm')).toHaveCount(0);
  await expect(cardD).toHaveAttribute('data-status', 'blocked');
  await expect(cardD).toHaveAttribute('data-active-version', '2');
  await expect(cardD).toHaveAttribute('data-draft-version', '3');
  await expect(cardD).toHaveAttribute('data-effect-count', '0');
  await pageShot(page, '07-capability-changed-desktop.png');
  await page.keyboard.press('Escape');
  await expect(page.locator('#diff-D')).toBeFocused();
  await expect(cardD).toContainText('草稿仍可编辑');
});

await check('11 过期零发布，可重新准备并再次独立确认', async () => {
  await reset(page);
  await select(page, '#conditionSelect', 'expired');
  await page.locator('#publish-B').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogErrorAlert')).toContainText('发布请求已过期');
  await expect(cardB).toHaveAttribute('data-status', 'expired');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await page.keyboard.press('Escape');
  await expect(page.locator('#reprepare-B')).toBeFocused();
  await page.locator('#reprepare-B').click();
  await expect(cardB).toHaveAttribute('data-status', 'pending');
  await expect(cardB).toHaveAttribute('data-request-generation', '2');
  await expect(cardB).toContainText('仍需你确认');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await page.locator('#publish-B').click();
  await confirm(page);
  await expect(cardB).toHaveAttribute('data-active-version', '4');
  await expect(cardB).toHaveAttribute('data-effect-count', '1');
});

await check('12 暂时失败可取消并保留草稿，恢复后可重试', async () => {
  await reset(page);
  await select(page, '#conditionSelect', 'error');
  await page.locator('#publish-B').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogErrorAlert')).toContainText('暂时无法发布');
  await expect(page.locator('#dialogConfirm')).toHaveText('重试发布');
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await pageShot(page, '08-publish-error-desktop.png');
  await page.keyboard.press('Escape');
  await expect(cardB).toContainText('草稿仍可继续编辑');
  await select(page, '#conditionSelect', 'normal');
  await page.locator('#publish-B').click();
  await confirm(page);
  await expect(cardB).toHaveAttribute('data-active-version', '4');
  await expect(cardB).toHaveAttribute('data-effect-count', '1');
});

await check('13 viewer 可审阅但所有发布入口禁用', async () => {
  await reset(page);
  await select(page, '#roleSelect', 'viewer');
  await expect(page.locator('#roleBadge')).toHaveText('仅查看');
  for (const id of ['B', 'C', 'D']) {
    await expect(page.locator(`#publish-${id}`)).toBeDisabled();
    await expect(page.locator(`#diff-${id}`)).toBeEnabled();
    await expect(page.locator(`#card-${id}`)).toHaveAttribute('data-effect-count', '0');
  }
  await expect(page.locator('#composerInput')).toBeDisabled();
  await page.locator('#title-B').scrollIntoViewIfNeeded();
  await productShot(page, '09-viewer-desktop.png');
  await page.locator('#diff-B').click();
  await expect(diffDialog).toBeVisible();
  await page.keyboard.press('Escape');
});

await check('14 确认前撤权不发布也不泄露目标状态', async () => {
  await select(page, '#roleSelect', 'editor');
  await select(page, '#conditionSelect', 'revoked');
  await page.locator('#publish-B').click();
  await page.locator('#dialogConfirm').click();
  await expect(page.locator('#dialogErrorAlert')).toContainText('当前无法访问 Workspace A');
  await expect(page.locator('#dialogConfirm')).toHaveCount(0);
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await expect(cardB).toHaveAttribute('data-effect-count', '0');
  await expect(cardB).toHaveAttribute('data-status', 'blocked');
});

await check('15 scoped token 直发被拒绝且版本/hash 不变', async () => {
  await reset(page);
  await openSecurity(page);
  await page.locator('#securityTarget').selectOption('B');
  await page.locator('#scopedAttempt').click();
  await expect(page.locator('#securityResult')).toContainText('scoped token 只能创建待确认请求');
  await expect(page.locator('#securityResult')).toHaveAttribute('data-new-effects', '0');
  await expect(page.locator('#securityResult')).toHaveAttribute('data-effect-count', '0');
  await expect(cardB).toHaveAttribute('data-active-version', '3');
  await expect(cardB).toHaveAttribute('data-active-hash', 'fd4bb8c4a0846c0664f7bbaa444e8a6aa693f9332602869f08766331f566c6b1');
  await expect(actionDialog).toBeHidden();
  await closeLab(page);
});

const mobile = await fresh(390, 844, true);
await check('16 390px 单节点、Dialog、44px 操作与键盘可用', async () => {
  await mobile.locator('#title-B').scrollIntoViewIfNeeded();
  await fit(mobile, 'mobile-single');
  await productShot(mobile, '10-mobile-single-390.png');
  await mobile.locator('#diff-B').tap();
  await expect(mobile.locator('#diffDialog')).toBeVisible();
  const diffHeight = await mobile.locator('#diffClose').evaluate((node) => node.getBoundingClientRect().height);
  assert.ok(diffHeight >= 44, `diff close height ${diffHeight}`);
  await fit(mobile, 'mobile-diff');
  await mobile.locator('#diffClose').tap();
  await mobile.locator('#publish-B').tap();
  await expect(mobile.locator('#actionDialog')).toBeVisible();
  await expect(mobile.locator('#dialogConfirm')).toBeFocused();
  for (const selector of ['#dialogConfirm', '#actionDialog [data-dialog-close]']) {
    const height = await mobile.locator(selector).evaluate((node) => node.getBoundingClientRect().height);
    assert.ok(height >= 44, `${selector} height ${height}`);
  }
  await hitTest(mobile, '#dialogConfirm');
  await fit(mobile, 'mobile-confirm');
  await pageShot(mobile, '11-mobile-confirm-390.png');
  await mobile.keyboard.press('Tab');
  await expect(mobile.locator('#actionDialog .version-details summary')).toBeFocused();
  await mobile.keyboard.press('Shift+Tab');
  await expect(mobile.locator('#dialogConfirm')).toBeFocused();
  await mobile.locator('#actionDialog [data-dialog-close]').tap();
  await expect(mobile.locator('#actionDialog')).toBeHidden();
  await expect(mobile.locator('#publish-B')).toBeFocused();
  await expect(mobile.locator('#card-B')).toHaveAttribute('data-effect-count', '0');
});

await check('17 390px 多节点独立结果与提醒无横向溢出', async () => {
  await mobile.locator('#multiRequests').scrollIntoViewIfNeeded();
  await mobile.locator('#publish-C').tap();
  await expect(mobile.locator('#actionDialog')).toContainText('本次只操作节点 C');
  await mobile.locator('#dialogConfirm').tap();
  await expect(mobile.locator('#actionDialog')).toBeHidden();
  await expect(mobile.locator('#card-C')).toHaveAttribute('data-effect-count', '1');
  await expect(mobile.locator('#card-D')).toHaveAttribute('data-effect-count', '0');
  await mobile.locator('#multiRequests').scrollIntoViewIfNeeded();
  await fit(mobile, 'mobile-multi');
  await productShot(mobile, '12-mobile-multi-390.png');
  await mobile.locator('#workflowReminder').scrollIntoViewIfNeeded();
  await fit(mobile, 'mobile-reminder');
  await expect(mobile.locator('#workflowReminder')).toContainText('节点 D');
});

assert.deepEqual(errors, [], `browser errors: ${errors.join('\n')}`);
const externalRequests = requests.filter((request) => !request.startsWith('file:'));
assert.deepEqual(externalRequests, [], `external requests: ${externalRequests.join('\n')}`);
for (const context of contexts) await context.close();
await browser.close();
console.log(`\n${passed.length}/${passed.length} checks passed; pageerror=0; console error=0; external requests=0.`);
