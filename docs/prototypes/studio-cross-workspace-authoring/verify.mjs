import { chromium, expect } from '../../../frontend/node_modules/@playwright/test/index.mjs';
import assert from 'node:assert/strict';

const browser = await chromium.launch({ headless: true });
const url = new URL('index.html', import.meta.url).href;
const out = new URL('screenshots/', import.meta.url);
const passed = [], errors = [], requests = [], contexts = [];
async function fresh(width = 1440, height = 1000) {
  const context = await browser.newContext({ viewport: { width, height }, locale: 'zh-CN', offline: true });
  contexts.push(context);
  const page = await context.newPage();
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => { if (message.type() === 'error') errors.push(message.text()); });
  page.on('request', (request) => requests.push(request.url()));
  await page.goto(url);
  await page.locator('#resetPrototype').click();
  return page;
}
async function check(name, fn) { await fn(); passed.push(name); console.log(`PASS ${name}`); }
async function reset(page) { if (await page.locator('#actionDialog').isVisible()) await page.keyboard.press('Escape'); await expect(page.locator('#actionDialog')).toBeHidden(); await page.locator('#resetPrototype').click(); }
async function openEntry(page, selector) { await page.locator(selector).click(); await expect(page.locator('#actionDialog')).toBeVisible(); }
async function confirm(page) { await page.locator('#dialogConfirm').click(); await expect(page.locator('#actionDialog')).toBeHidden(); }
async function fit(page, label) { const dimensions = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth })); assert.ok(dimensions.scrollWidth <= dimensions.width, `${label}: ${JSON.stringify(dimensions)}`); }
async function scene(page, name) { await page.locator('#sceneSelect').selectOption(name); await openEntry(page, '#studioActionButton'); }
async function unified(page, kind) {
  const dialog = page.locator('#actionDialog');
  await expect(dialog.locator('.dialog-target')).toBeVisible();
  await expect(dialog.locator('.card-summary')).toContainText(kind);
  await expect(dialog.locator('.risk-note')).toBeVisible();
  assert.equal(await dialog.locator('.audit-details').evaluate((node) => node.open), false);
}
async function shot(page, name) { await page.screenshot({ path: new URL(name, out).pathname, fullPage: true }); }
const page = await fresh();
const dialog = page.locator('#actionDialog'), card = page.locator('#agentProposal');

await check('01 Workflow 发布统一路径与结果', async () => {
  await scene(page, 'workflow-publish'); await unified(page, 'Workflow 发布');
  await expect(dialog).toContainText('当前 active v12 → 新 revision v13');
  await expect(dialog).toContainText('进行中的任务保持原快照');
  await expect(dialog).not.toContainText('完整会话确认');
  await shot(page, '01-unified-workflow-publish.png');
  await page.keyboard.press('Escape'); await expect(dialog).toBeHidden();
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '0');
  await openEntry(page, '#studioActionButton'); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#toast')).toContainText('revision v13 已发布');
});
await check('02 节点代码保存草稿不误称生效', async () => {
  await reset(page); await scene(page, 'code-save'); await unified(page, '节点代码 · 保存草稿');
  await expect(dialog).toContainText('只保存草稿'); await expect(dialog).toContainText('之后需要单独发布代码');
  await confirm(page); await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#toast')).toContainText('未发布');
});
await check('03 节点代码发布不创建 Workflow revision', async () => {
  await reset(page); await scene(page, 'code-publish'); await unified(page, '节点代码 · 发布');
  await expect(dialog).toContainText('发布后新执行立即使用'); await expect(dialog).toContainText('不创建 Workflow revision');
  await shot(page, '03-unified-code-publish.png'); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
});
await check('04 Prompt 运行配置区别于 Agent 草稿', async () => {
  await reset(page); await scene(page, 'prompt-save'); await unified(page, '节点 Prompt · 保存运行配置');
  await expect(dialog).toContainText('保存后立即对新执行生效'); await expect(dialog).toContainText('不同于 Agent 的跨 Workspace Prompt 草稿');
  await shot(page, '05-unified-prompt-save.png'); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
});
await check('05 发布清单全量保存且不直接发布', async () => {
  await reset(page); await scene(page, 'manifest-save'); await unified(page, '发布清单 · 全量保存');
  await expect(dialog).toContainText('不修改已有任务产物'); await expect(dialog).toContainText('不直接发布 Workflow');
  await shot(page, '04-unified-manifest-save.png'); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
});
await check('06 Agent 发布共享 Workflow 风险与结果', async () => {
  await reset(page); await openEntry(page, '#agentPublishButton'); await unified(page, 'Workflow 发布');
  await expect(dialog).toContainText('Agent 建议'); await expect(dialog).toContainText('新 revision v13');
  await confirm(page); await expect(page.locator('#agentResult')).toContainText('Workflow revision v13 已发布');
  await expect(page.locator('#taskCount')).toHaveText('2');
});
await check('07 五类跨 Workspace 写入的统一骨架与独立风险', async () => {
  for (const [type, label, risk] of [
    ['workflow', 'Workflow 草稿', '不发布、不运行'],
    ['code', '节点代码草稿', '不改变新执行使用的已发布代码'],
    ['prompt', '节点 Prompt 草稿', '不改变 active 运行配置'],
    ['skill', 'Skill 版本', 'latest 节点后续 dispatch 跟随新 HEAD'],
    ['shared', '共享材料', '不自动传播到 skill']
  ]) {
    await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#targetWriteType').selectOption(type);
    await openEntry(page, '#targetWriteButton'); await unified(page, `跨 Workspace 写入 · ${label}`);
    await expect(dialog).toContainText('下游 · 课程制作'); await expect(dialog).toContainText(risk);
    if (type === 'workflow') await shot(page, '02-unified-target-draft.png');
    await confirm(page); await expect(card).toHaveAttribute('data-effect-count', '1');
    await expect(page.locator('#agentResult')).toContainText('目标 下游 · 课程制作');
  }
});
await check('08 Home 一键切换与通用往返保留上下文', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#agentPicker').selectOption('velites');
  await page.locator('#composerInput').fill('切换后保留此输入'); await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click();
  await openEntry(page, '#switchHomeRequest'); await unified(page, '会话 Home 切换');
  await expect(dialog).toContainText('42 条对话与未发送输入保留'); await expect(dialog).toContainText('不保存草稿、不发布、不运行');
  await shot(page, '06-unified-home-switch.png');
  const first = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash }));
  await confirm(page); await expect(page.locator('#homeScope')).toContainText('下游 · 课程制作');
  await expect(page.locator('#composerInput')).toHaveValue('切换后保留此输入'); await expect(page.locator('#agentPicker')).toHaveValue('velites');
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click(); await openEntry(page, '#switch-migration-hub');
  const second = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash }));
  assert.notEqual(first.id, second.id); assert.notEqual(first.hash, second.hash);
  await confirm(page); await expect(page.locator('#homeScope')).toContainText('内容移植协调');
});
await check('09 破坏性操作显式选择且无第三层确认', async () => {
  await reset(page); await scene(page, 'draft-reset'); await unified(page, '破坏性操作 · 重置草稿');
  await expect(page.locator('#dialogConfirm')).toBeDisabled(); await expect(page.locator('dialog')).toHaveCount(1);
  await shot(page, '07-destructive-choice.png'); await page.locator('#destructiveAck').check();
  await expect(page.locator('#dialogConfirm')).toBeEnabled(); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1'); await expect(page.locator('dialog')).toHaveCount(1);
});
await check('10 双击只执行一次', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await openEntry(page, '#targetWriteButton');
  await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(card).toHaveAttribute('data-effect-count', '1'); await expect(page.locator('#taskCount')).toHaveText('2');
});
await check('11 刷新保留完成态且重复提交不多做', async () => {
  await reset(page); await scene(page, 'workflow-publish'); await confirm(page);
  await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1'); await page.reload();
  await expect(page.locator('#studioActionButton')).toBeDisabled(); await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
  await page.locator('#studioActionButton').evaluate((node) => node.dispatchEvent(new MouseEvent('click', { bubbles: true })));
  await expect(dialog).toBeHidden(); await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
  await shot(page, '09-result-feedback.png');
});
await check('12 409 展示最新权威摘要并重新确认', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#conditionSelect').selectOption('conflict');
  await openEntry(page, '#targetWriteButton'); await expect(dialog).toContainText('Agent 移植建议'); await page.locator('#dialogConfirm').click();
  await expect(dialog).toBeVisible(); await expect(dialog).toContainText('内容已更新，请查看最新内容并重新确认');
  await expect(dialog).toContainText('最新内容已由协作成员更新'); await expect(card).toHaveAttribute('data-effect-count', '0');
  await shot(page, '08-content-updated.png'); await page.locator('#dialogConfirm').click();
  await expect(dialog).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '1');
});
await check('13 撤权零效果与后续禁用', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#conditionSelect').selectOption('revoked');
  await openEntry(page, '#targetWriteButton'); await confirm(page); await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#targetWriteButton')).toBeDisabled(); await expect(page.locator('#toast')).toContainText('访问权限已变更');
  await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click();
  await expect(page.locator('[data-workspace-id="workspace-b"]')).toHaveCount(0);
});
await check('14 降级 viewer 零效果且原因清楚', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#conditionSelect').selectOption('downgrade');
  await openEntry(page, '#targetWriteButton'); await confirm(page); await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#targetWriteButton')).toBeDisabled(); await expect(page.locator('#agentResult')).toContainText('降为 viewer');
});
await check('15 viewer 全程只读并显示禁用原因', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('viewer');
  await expect(page.locator('#targetWriteButton')).toBeDisabled(); await expect(page.locator('#targetWriteButton')).toHaveAttribute('title', /viewer/);
  await expect(page.locator('#agentPublishButton')).toBeDisabled(); await expect(page.locator('#agentPublishButton')).toHaveAttribute('title', /viewer/);
  await expect(page.locator('#newChat')).toBeDisabled(); await expect(page.locator('#composerInput')).toBeDisabled();
  await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click();
  for (const id of ['workspace-a', 'workspace-b']) {
    const target = page.locator(`[data-workspace-id="${id}"]`);
    await expect(target.getByRole('button', { name: '读取', exact: true })).toBeEnabled();
    await expect(target.getByRole('button', { name: '切换 Home', exact: true })).toBeDisabled();
  }
  await shot(page, '10-viewer-readonly.png');
});
await check('16 权限 loading/error/empty 与恢复', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#accessSelect').selectOption('loading');
  await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click(); await expect(page.getByLabel('正在加载 workspaces')).toBeVisible();
  await expect(page.locator('#targetWriteButton')).toBeDisabled(); await page.locator('#accessSelect').selectOption('error');
  await expect(page.locator('.error-card')).toContainText('所有写操作暂停'); await expect(page.locator('#targetWriteButton')).toBeDisabled();
  await shot(page, '14-access-error.png'); await page.locator('[data-access-retry]').click();
  await expect(page.locator('.error-card')).toHaveCount(0); await expect(page.locator('#workspaceContent')).toBeFocused();
  await page.locator('#accessSelect').selectOption('empty'); await expect(page.locator('.empty-state')).toContainText('没有可访问的 target');
  await expect(page.locator('#targetWriteButton')).toBeDisabled();
});
await check('17 长名称与长摘要自然换行', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#accessSelect').selectOption('long');
  await openEntry(page, '#targetWriteButton'); await expect(dialog).toContainText('超长 Workspace 名称示例');
  await expect(dialog).toContainText('长内容在确认框中自然换行'); await fit(page, 'desktop long dialog');
  await shot(page, '13-long-content.png');
});
await check('18 未建模 session 不继承当前状态', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#composerInput').fill('migration-only');
  await page.locator('#sessionTrigger').click(); const review = page.locator('[data-session="review"]'); await expect(review).toBeDisabled();
  await review.evaluate((node) => { node.disabled = false; node.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
  await expect(page.locator('#sessionTrigger')).toContainText('A → B 跨 Workspace 移植'); await expect(page.locator('#composerInput')).toHaveValue('migration-only');
  await expect(page.locator('#homeScope')).toContainText('内容移植协调'); await expect(card).toHaveAttribute('data-effect-count', '0');
});
await check('19 三 tab 键盘模型与顶部控件', async () => {
  await reset(page); const chat = page.getByRole('tab', { name: '对话', exact: true }), tasks = page.getByRole('tab', { name: /后台任务/ }), workspace = page.getByRole('tab', { name: 'Workspace 权限', exact: true });
  await chat.focus(); await page.keyboard.press('ArrowRight'); await expect(tasks).toBeFocused(); await page.keyboard.press('ArrowRight'); await expect(workspace).toBeFocused();
  await page.keyboard.press('Home'); await expect(chat).toBeFocused(); await page.keyboard.press('End'); await expect(workspace).toBeFocused();
  await expect(page.locator('#agentPicker')).toBeVisible(); await expect(page.locator('#sessionTrigger')).toBeVisible();
});
await check('20 Dialog 焦点圈定、Escape/backdrop 与焦点恢复', async () => {
  await reset(page); await scene(page, 'workflow-publish'); await expect(page.locator('#dialogConfirm')).toBeFocused();
  await page.keyboard.press('Tab'); assert.ok(await dialog.evaluate((node) => node.contains(document.activeElement)));
  await page.keyboard.press('Shift+Tab'); assert.ok(await dialog.evaluate((node) => node.contains(document.activeElement)));
  await page.keyboard.press('Escape'); await expect(dialog).toBeHidden(); await expect(page.locator('#studioActionButton')).toBeFocused();
  await openEntry(page, '#studioActionButton'); const box = await dialog.boundingBox(); await page.mouse.click(Math.max(2, box.x - 8), Math.max(2, box.y - 8));
  await expect(dialog).toBeHidden(); await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '0');
});
await check('21 390px Dialog、长内容与焦点', async () => {
  const mobile = await fresh(390, 844); await mobile.locator('#roleSelect').selectOption('editor'); await mobile.locator('#accessSelect').selectOption('long');
  await openEntry(mobile, '#targetWriteButton'); const current = mobile.locator('#actionDialog'); await fit(mobile, '390 dialog');
  const rect = await current.evaluate((node) => { const box = node.getBoundingClientRect(); return { left: box.left, right: box.right }; });
  assert.ok(rect.left >= 0 && rect.right <= 390); const actions = await current.locator('.dialog-actions').boundingBox();
  assert.ok(actions.y >= 0 && actions.y + actions.height <= 844); await mobile.keyboard.press('Tab');
  assert.ok(await current.evaluate((node) => node.contains(document.activeElement))); await shot(mobile, '11-mobile-dialog-390.png');
  await confirm(mobile); await expect(mobile.locator('#agentProposal')).toHaveAttribute('data-effect-count', '1');
});
await check('22 390px admin 命中、真实关闭/重开与焦点', async () => {
  const mobile = await fresh(390, 844); const close = mobile.locator('#dockClose'), dock = mobile.getByRole('dialog', { name: 'Agent 助手', exact: true });
  await expect(close).toBeVisible(); const hit = await close.evaluate((node) => {
    const box = node.getBoundingClientRect(), target = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2), tabs = document.querySelector('.tabs').getBoundingClientRect();
    return { contained: node.contains(target), closeBottom: box.bottom, tabsTop: tabs.top };
  });
  assert.ok(hit.contained); assert.ok(hit.closeBottom <= hit.tabsTop + 1); await fit(mobile, '390 admin');
  await shot(mobile, '12-mobile-admin-390.png'); await close.click({ timeout: 2000 }); await expect(dock).toBeHidden();
  await expect(mobile.locator('#adminReopen')).toBeFocused(); await mobile.locator('#adminReopen').click(); await expect(dock).toBeVisible();
  await expect(mobile.locator('#agentPicker')).toBeFocused();
});
await check('23 member 与 admin 保持各自真实载体', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await expect(page.locator('.member-header')).toBeVisible();
  await expect(page.locator('.studio-canvas')).toBeHidden(); await expect(page.locator('#agentFrame')).not.toHaveAttribute('role', 'dialog');
  await page.locator('#roleSelect').selectOption('admin'); await expect(page.locator('.member-header')).toBeHidden();
  await expect(page.locator('.studio-canvas')).toBeVisible(); await expect(page.locator('#agentFrame')).toHaveAttribute('aria-modal', 'false');
});
await check('24 同 tab 读取 A 的脱敏配置与 skill', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click();
  await page.locator('[data-read-target="workspace-a"]').click(); const read = page.locator('.read-result');
  await expect(read).toContainText('active v12'); await expect(read).toContainText('secret_set');
  await expect(read).toContainText('workspace-a/understand_question'); await expect(read).toContainText('config_schema');
  await expect(read).toBeFocused(); await shot(page, '15-workspace-read.png');
});
await check('25 全流程无错误与无外部请求', async () => { assert.deepEqual(errors, []); assert.ok(requests.every((value) => value === url)); });
await check('26 五类 target-write 身份绑定 kind、payload、target 与 base', async () => {
  const ids = new Set(), hashes = new Set(), kinds = new Set();
  for (const type of ['workflow', 'code', 'prompt', 'skill', 'shared']) {
    await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#targetWriteType').selectOption(type);
    await openEntry(page, '#targetWriteButton');
    const value = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, kind: node.dataset.intentKind, base: node.dataset.intentBase, payload: node.dataset.canonicalPayload }));
    ids.add(value.id); hashes.add(value.hash); kinds.add(value.kind); assert.ok(value.base.length > 0); assert.ok(value.payload.length > 20);
    assert.equal(await dialog.locator('.audit-details').evaluate((node) => node.open), false);
    if (type === 'workflow') {
      await dialog.locator('.audit-details summary').click();
      await expect(dialog.locator('.audit-details')).toContainText('workflow_draft_save');
      await expect(dialog.locator('.audit-details')).toContainText('expected_base_generation=7');
      await shot(page, '18-target-write-audit.png');
    }
  }
  assert.equal(ids.size, 5); assert.equal(hashes.size, 5);
  assert.deepEqual([...kinds].sort(), ['node_code_draft_save', 'node_prompt_save', 'shared_materials_save', 'skill_version_save', 'workflow_draft_save']);
});
await check('27 内容变化后的替代 pending 获得新身份', async () => {
  await reset(page); await page.locator('#conditionSelect').selectOption('conflict'); await openEntry(page, '#targetWriteButton');
  const before = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, base: node.dataset.intentBase, payload: node.dataset.canonicalPayload }));
  await page.locator('#dialogConfirm').click(); await expect(dialog).toContainText('内容已更新');
  const after = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, base: node.dataset.intentBase, payload: node.dataset.canonicalPayload }));
  assert.notEqual(before.id, after.id); assert.notEqual(before.hash, after.hash); assert.notEqual(before.base, after.base); assert.notEqual(before.payload, after.payload);
  assert.equal(await dialog.locator('.audit-details').evaluate((node) => node.open), false);
});
await check('28 人工与 Agent 发布共享权威 active、CAS 与完成结果', async () => {
  await reset(page); await scene(page, 'workflow-publish'); const firstIdentity = await dialog.evaluate((node) => node.dataset.intentHash);
  await confirm(page); await expect(page.locator('#agentPublishButton')).toBeDisabled(); await expect(page.locator('#agentPublishButton')).toHaveText('已发布');
  await expect(page.locator('#canvasActiveVersion')).toHaveText('Active v13'); await expect(page.locator('#taskCount')).toHaveText('2');
  await expect(page.locator('#agentResult')).toContainText('Workflow revision v13 已发布');
  await reset(page); await openEntry(page, '#agentPublishButton');
  assert.equal(await dialog.evaluate((node) => node.dataset.intentHash), firstIdentity); await confirm(page);
  await expect(page.locator('#studioActionButton')).toBeDisabled(); await expect(page.locator('#canvasActiveVersion')).toHaveText('Active v13');
  await expect(page.locator('#taskCount')).toHaveText('2'); await shot(page, '09-result-feedback.png');
});
await check('29 Skill 准确区分 pinned lock 与 latest HEAD', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor'); await page.locator('#targetWriteType').selectOption('skill'); await openEntry(page, '#targetWriteButton');
  await expect(dialog).toContainText('已 pin 节点的 DB lock 不变'); await expect(dialog).toContainText('latest 节点后续 dispatch 跟随新 HEAD');
  await expect(dialog).toContainText('不自动 re-pin/relock'); await shot(page, '16-skill-version-risk.png');
});
await check('30 Home 往返后再次切换使用新 runtime generation 与 intent', async () => {
  await reset(page); await page.locator('#roleSelect').selectOption('editor');
  async function switchTo(target) {
    await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click();
    await openEntry(page, target === 'workspace-b' ? '#switchHomeRequest' : '#switch-migration-hub');
    const value = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, generation: document.querySelector('#product').dataset.runtimeGeneration }));
    await confirm(page); return value;
  }
  const first = await switchTo('workspace-b'); const second = await switchTo('migration-hub'); await page.reload(); const third = await switchTo('workspace-b');
  assert.notEqual(first.id, second.id); assert.notEqual(first.id, third.id); assert.notEqual(first.hash, third.hash);
  assert.equal(third.generation, '3'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '4');
});
await check('31 离线安全负例与合法 confirmed 回放均保持零新增效果', async () => {
  for (const scenario of ['valid', 'wrong-owner', 'wrong-hash', 'wrong-key']) {
    await page.locator('#securityHarness').evaluate((node) => { node.open = true; }); await page.locator('#securityCase').selectOption(scenario);
    await page.locator('#runSecurityCase').click(); const output = page.locator('#securityResult');
    await expect(output).toHaveAttribute('data-new-effects', '0'); await expect(output).toHaveAttribute('data-allowed', scenario === 'valid' ? 'true' : 'false');
    if (scenario === 'valid') await expect(output).toContainText('恢复原结果'); else await expect(output).toContainText('不恢复原回执');
  }
  await shot(page, '17-offline-security.png');
  assert.deepEqual(errors, []); assert.ok(requests.every((value) => value === url));
});

console.log(JSON.stringify({ chromium: browser.version(), playwright: '1.61.1', checks: passed.length, passed, pageErrors: errors, requests: requests.length }, null, 2));
for (const context of contexts) await context.close();
await browser.close();
