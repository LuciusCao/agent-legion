import { chromium, expect } from '../../../frontend/node_modules/@playwright/test/index.mjs';
import assert from 'node:assert/strict';

const browser = await chromium.launch({ headless: true });
const url = new URL('index.html', import.meta.url).href;
const out = new URL('screenshots/', import.meta.url);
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
async function select(page, selector, value) { await openLab(page); await page.locator(selector).selectOption(value); await closeLab(page); }
async function role(page, value) { await openLab(page); await page.locator('#roleSelect').selectOption(value); await closeLab(page); }
async function reset(page) {
  if (await page.locator('#actionDialog').isVisible()) await page.keyboard.press('Escape');
  if (await page.locator('#changesDialog').isVisible()) await page.keyboard.press('Escape');
  await openLab(page); await page.locator('#resetPrototype').click(); await closeLab(page);
}
async function openEntry(page, selector) { await page.locator(selector).click(); await expect(page.locator('#actionDialog')).toBeVisible(); }
async function confirm(page) { await page.locator('#dialogConfirm').click(); await expect(page.locator('#actionDialog')).toBeHidden(); }
async function fit(page, label) {
  const dimensions = await page.evaluate(() => ({ width: innerWidth, scrollWidth: document.documentElement.scrollWidth }));
  assert.ok(dimensions.scrollWidth <= dimensions.width, `${label}: ${JSON.stringify(dimensions)}`);
}
async function shot(page, name) {
  await closeLab(page);
  await page.locator('#product').screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
}
async function labShot(page, name) {
  await page.locator('#demoLab').screenshot({ path: new URL(name, out).pathname, animations: 'disabled' });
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
async function simpleDialog(page, confirmLabel) {
  const dialog = page.locator('#actionDialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.locator('#dialogConfirm')).toHaveText(confirmLabel);
  await expect(dialog.locator('.dialog-summary')).toBeVisible();
  await expect(dialog.locator('.audit-details, .dialog-target, .card-summary, select')).toHaveCount(0);
  return dialog;
}
const page = await fresh();
const dialog = page.locator('#actionDialog'), card = page.locator('#agentProposal');

await check('01 默认只呈现真实任务与完整建议，无类型选择器或测试控件', async () => {
  await expect(page.locator('#demoLab')).not.toHaveAttribute('open', '');
  await expect(page.locator('.demo-controls')).toBeHidden();
  await expect(card.locator('select')).toHaveCount(0);
  await expect(page.locator('#sceneSelect')).toHaveCount(0);
  for (const selector of ['#saveDraft', '#saveCodeDraft', '#publishCode', '#saveWorkflowDraft', '#agentPublishButton', '#promptSaveButton', '#manifestSaveButton', '#studioActionButton']) await expect(page.locator(selector)).toBeVisible();
  await expect.poll(() => page.evaluate(() => {
    const messages = document.querySelector('#messages').getBoundingClientRect();
    return ['proposalTitle', 'saveDraft', 'saveWorkflowDraft', 'agentPublishButton', 'saveCodeDraft', 'publishCode'].every((id) => {
      const rect = document.getElementById(id).getBoundingClientRect();
      return rect.top >= messages.top - 1 && rect.bottom <= messages.bottom + 1;
    });
  })).toBe(true);
  await expect(page.locator('#publishCode')).toBeDisabled(); await expect(page.locator('#agentPublishButton')).toBeDisabled();
  await expect(page.locator('#studioActionButton')).toBeEnabled();
  await expect(page.locator('#workflowActionCard')).toContainText('发布后新任务使用新版本');
  await expect(page.locator('#codeActionCard')).toContainText('保存只更新未发布代码草稿');
  await expect(card).toContainText('保存到 视频i18n');
  await expect(card).toContainText('5 个节点、4 条连接');
  await expect(card).toContainText('2 段节点代码');
  await expect(card).toContainText('会覆盖同名未发布草稿');
  await expect(card).toContainText('跟随最新版本的节点会在以后运行时使用新版本');
  await expect(card).toContainText('不会复制原值');
  const text = await page.locator('#product').innerText();
  for (const term of ['定向保存内容', 'effective_role', 'request ID', 'confirmation key', 'payload', 'Target', 'Home：', '审计详情']) assert.ok(!text.includes(term), term);
  await shot(page, '01-task-proposal.png');
});

await check('02 查看具体变更与 diff，Escape 后焦点返回', async () => {
  await page.locator('#viewChanges').click();
  const changes = page.locator('#changesDialog');
  await expect(changes).toBeVisible();
  await expect(changes).toContainText('新增「术语一致性检查」');
  await expect(changes).toContainText('检查术语一致性、年龄适配与字幕长度');
  await expect(changes).toContainText('2 个密钥配置保留为待选择');
  await expect(changes).toContainText('术语表.md');
  await shot(page, '02-task-changes.png');
  await page.keyboard.press('Escape');
  await expect(changes).toBeHidden();
  await expect(page.locator('#viewChanges')).toBeFocused();
  await expect(card).toHaveAttribute('data-effect-count', '0');
});

await check('03 主按钮一次确认，正常 Dialog 只有简洁业务说明', async () => {
  await openEntry(page, '#saveDraft');
  await simpleDialog(page, '保存草稿');
  await expect(dialog.locator('.dialog-content')).toContainText('保存到「视频i18n」');
  await expect(dialog.locator('.dialog-content')).toContainText('覆盖同名未发布草稿');
  await expect(dialog.locator('.dialog-content')).toContainText('不会发布，也不会运行');
  assert.equal(await dialog.locator('.dialog-content').evaluate((node) => node.children.length), 1);
  await expect(page.locator('dialog:visible')).toHaveCount(1);
  await shot(page, '03-save-confirmation.png');
  await page.keyboard.press('Escape');
  await expect(page.locator('#saveDraft')).toBeFocused();
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await openEntry(page, '#saveDraft'); await page.locator('[data-dialog-close]').click();
  await expect(dialog).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '0');
});

await check('04 保存结果、后台记录与刷新后幂等', async () => {
  await openEntry(page, '#saveDraft'); await confirm(page);
  await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#agentResult')).toContainText('草稿已保存到「视频i18n」');
  await expect(page.locator('#agentResult')).toContainText('没有发布或运行');
  await expect(page.locator('#saveDraft')).toBeDisabled();
  await expect(page.locator('#taskCount')).toHaveText('2');
  await shot(page, '04-save-result.png');
  await page.reload();
  await expect(page.locator('#agentProposal')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#saveDraft')).toBeDisabled();
  await page.locator('#saveDraft').evaluate((node) => node.dispatchEvent(new MouseEvent('click', { bubbles: true })));
  await expect(dialog).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '1');
});

await check('05 双击保存只产生一份结果', async () => {
  await reset(page); await openEntry(page, '#saveDraft');
  await page.locator('#dialogConfirm').dblclick();
  await expect(dialog).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#taskCount')).toHaveText('2');
});

await check('06 Dialog 双向焦点圈定、backdrop 取消与恢复', async () => {
  await reset(page); await openEntry(page, '#saveDraft');
  await expect(page.locator('#dialogConfirm')).toBeFocused();
  await page.keyboard.press('Tab'); await expect(page.locator('[data-dialog-close]')).toBeFocused();
  await page.keyboard.press('Shift+Tab'); await expect(page.locator('#dialogConfirm')).toBeFocused();
  const box = await dialog.boundingBox();
  await page.mouse.click(Math.max(2, box.x - 8), Math.max(2, box.y - 8));
  await expect(dialog).toBeHidden(); await expect(page.locator('#saveDraft')).toBeFocused();
  await expect(card).toHaveAttribute('data-effect-count', '0');
});

await check('07 409 以自然语言给出最新内容并重新确认，身份随内容更新', async () => {
  await reset(page); await select(page, '#conditionSelect', 'conflict');
  await expect(card).toHaveAttribute('data-node-count', '5'); await expect(card).toHaveAttribute('data-edge-count', '4');
  await openEntry(page, '#saveDraft');
  await expect(dialog).toContainText('5 个节点、4 条连接');
  const before = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, base: node.dataset.intentBase, payload: node.dataset.canonicalPayload }));
  await page.locator('#dialogConfirm').click();
  await expect(dialog).toBeVisible(); await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(dialog).toContainText('这份草稿刚刚有更新');
  await expect(dialog).toContainText('保留同事新增的「字幕长度检查」');
  await expect(dialog).toContainText('6 个节点、5 条连接');
  await expect(dialog).toHaveAttribute('data-node-count', '6'); await expect(dialog).toHaveAttribute('data-edge-count', '5');
  await expect(card).toHaveAttribute('data-node-count', '6'); await expect(card).toHaveAttribute('data-edge-count', '5');
  await expect(card).toContainText('6 个节点、5 条连接');
  await expect(dialog).not.toContainText('409'); await expect(dialog).not.toContainText('hash');
  const after = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, base: node.dataset.intentBase, payload: node.dataset.canonicalPayload }));
  assert.notEqual(before.id, after.id); assert.notEqual(before.hash, after.hash); assert.notEqual(before.base, after.base); assert.notEqual(before.payload, after.payload);
  const latestWorkflow = JSON.parse(after.payload).find((step) => step.kind === 'workflow_draft_save');
  assert.equal(latestWorkflow.payload.nodes.length, 6); assert.equal(latestWorkflow.payload.edges.length, 5);
  await shot(page, '10-content-conflict.png');
  await confirm(page); await expect(card).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#agentResult')).toContainText('6 个节点、5 条连接');
  await expect(page.locator('#toast')).toContainText('6 个节点、5 条连接');
  await page.locator('#viewChanges').click(); await expect(page.locator('#latestDiff')).toBeVisible();
  await expect(page.locator('#latestDiff')).toContainText('6 个节点、5 条连接');
  await page.keyboard.press('Escape'); await page.reload();
  await expect(card).toHaveAttribute('data-node-count', '6'); await expect(card).toHaveAttribute('data-edge-count', '5');
  await expect(page.locator('#agentResult')).toContainText('6 个节点、5 条连接');
});

await check('08 暂时失败保留建议与输入，错误文案不暴露协议', async () => {
  await reset(page); await select(page, '#conditionSelect', 'error');
  await page.locator('#composerInput').fill('保留这段补充要求');
  await openEntry(page, '#saveDraft'); await page.locator('#dialogConfirm').click();
  await expect(dialog).toBeVisible(); await expect(dialog).toContainText('暂时无法保存');
  await expect(dialog).toContainText('本次没有保存任何内容');
  await expect(dialog).not.toContainText('500'); await expect(card).toHaveAttribute('data-effect-count', '0');
  await page.locator('[data-dialog-close]').click();
  await expect(page.locator('#composerInput')).toHaveValue('保留这段补充要求');
});

await check('09 撤权与降级零效果，摘要、结果和按钮权限语义一致', async () => {
  await reset(page); await select(page, '#conditionSelect', 'revoked'); await openEntry(page, '#saveDraft'); await confirm(page);
  await expect(card).toHaveAttribute('data-effect-count', '0'); await expect(page.locator('#saveDraft')).toBeDisabled();
  await expect(page.locator('#toast')).toContainText('无法访问');
  await expect(page.locator('#proposalSource')).toContainText('无法访问');
  await expect(page.locator('#agentResult')).toContainText('无法访问');
  await expect(page.locator('#saveDraft')).toHaveAttribute('title', /无法访问/);
  await expect(card).not.toContainText('仅查看');
  await expect(page.locator('#toast')).not.toContainText('403'); await shot(page, '11-permission-revoked.png');
  await reset(page); await select(page, '#conditionSelect', 'downgrade'); await openEntry(page, '#saveDraft'); await confirm(page);
  await expect(card).toHaveAttribute('data-effect-count', '0'); await expect(page.locator('#agentResult')).toContainText('仅可查看');
  await expect(page.locator('#proposalSource')).toContainText('仅可查看');
  await expect(page.locator('#saveDraft')).toHaveAttribute('title', /仅可查看/);
  await expect(card).not.toContainText('无法访问');
});

await check('10 viewer 只读但可查看变更，所有权限均为用户语言', async () => {
  await reset(page); await role(page, 'viewer');
  await expect(page.locator('#saveDraft')).toBeDisabled(); await expect(page.locator('#viewChanges')).toBeEnabled();
  await expect(page.locator('#composerInput')).toBeDisabled(); await expect(page.locator('#composerHint')).toContainText('仅可查看');
  await page.getByRole('tab', { name: '创作 Workspace', exact: true }).click();
  for (const id of ['migration-hub', 'workspace-a', 'workspace-b']) {
    const workspace = page.locator(`[data-workspace-id="${id}"]`);
    await expect(workspace).toContainText('仅查看');
    const switchButton = workspace.getByRole('button', { name: '切到这里创作', exact: true });
    if (await switchButton.count()) await expect(switchButton).toBeDisabled();
  }
  const text = await page.locator('#product').innerText(); assert.ok(!text.includes('viewer')); assert.ok(!text.includes('effective_role'));
  await shot(page, '12-viewer-readonly.png');
});

await check('11 Home 以当前创作 Workspace 表达，切换保留上下文且建议去向不变', async () => {
  await reset(page);
  await openEntry(page, '#saveDraft');
  const proposalIdentity = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, target: node.dataset.targetWorkspace }));
  await page.keyboard.press('Escape');
  await page.locator('#agentPicker').selectOption('velites'); await page.locator('#composerInput').fill('切换后保留这段未发送内容');
  await page.locator('#manageWorkspaces').click();
  await expect(page.locator('#workspaceContent')).toContainText('当前创作');
  await openEntry(page, '#switchHomeRequest'); await simpleDialog(page, '切到这里创作');
  await expect(dialog).toContainText('当前对话与未发送内容会保留'); await expect(dialog).toContainText('本次保存建议的去向不变');
  await shot(page, '09-home-switch.png');
  const first = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, generation: node.dataset.generation }));
  await confirm(page);
  await expect(page.locator('#homeScope')).toContainText('视频i18n');
  await page.getByRole('tab', { name: '对话', exact: true }).click();
  await expect(page.locator('#composerInput')).toHaveValue('切换后保留这段未发送内容'); await expect(page.locator('#agentPicker')).toHaveValue('velites');
  await expect(card).toHaveAttribute('data-target-workspace', 'workspace-b'); await expect(card).toHaveAttribute('data-effect-count', '0');
  await openEntry(page, '#saveDraft');
  const afterSwitch = await dialog.evaluate((node) => ({ id: node.dataset.intentId, hash: node.dataset.intentHash, target: node.dataset.targetWorkspace }));
  assert.deepEqual(afterSwitch, proposalIdentity); await page.keyboard.press('Escape');
  await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switch-migration-hub');
  const second = await dialog.evaluate((node) => ({ id: node.dataset.intentId, generation: node.dataset.generation }));
  assert.notEqual(first.id, second.id); await confirm(page);
  await expect(page.locator('#homeScope')).toContainText('内容移植协调');
  await page.reload(); await page.getByRole('tab', { name: '对话', exact: true }).click(); await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switchHomeRequest');
  const third = await dialog.evaluate((node) => ({ id: node.dataset.intentId, generation: node.dataset.generation }));
  assert.notEqual(first.id, third.id); assert.notEqual(first.hash, third.hash); assert.equal(third.generation, '3');
  await confirm(page); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '4');
});

await check('12 Home 双击只推进一次代次', async () => {
  await reset(page); await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switchHomeRequest');
  await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '2');
  await expect(page.locator('#homeScope')).toContainText('视频i18n');
});

await check('13 Workflow 草稿保存与 Agent/人工发布共享一次确认和权威结果', async () => {
  await role(page, 'admin');
  await openEntry(page, '#saveWorkflowDraft'); await simpleDialog(page, '保存草稿');
  await expect(dialog).toContainText('未发布 Workflow 草稿'); await expect(dialog).toContainText('不会改变已发布版本');
  await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#workflowActionCard')).toContainText('尚未发布'); await expect(page.locator('#agentPublishButton')).toBeEnabled();
  await openEntry(page, '#agentPublishButton'); await simpleDialog(page, '发布新版本');
  await expect(dialog).toContainText('之后的新任务会使用它'); await expect(dialog).toContainText('正在运行的任务不受影响');
  const identity = await dialog.evaluate((node) => node.dataset.intentHash); await shot(page, '05-workflow-publish.png');
  await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v13');
  await page.reload(); await expect(page.locator('#agentPublishButton')).toBeDisabled(); await expect(page.locator('#agentPublishButton')).toHaveText('已发布');
  await expect(page.locator('#studioActionButton')).toBeDisabled(); await expect(page.locator('#studioSurface')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#studioSurface')).toContainText('Workflow v13 已发布');
  await reset(page); await openEntry(page, '#studioActionButton'); await simpleDialog(page, '发布新版本');
  assert.equal(await dialog.evaluate((node) => node.dataset.intentHash), identity); await confirm(page);
  await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v13');
  await expect(page.locator('#agentPublishButton')).toBeDisabled(); await expect(page.locator('#agentPublishButton')).toHaveText('已发布');
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '1');
});

await check('14 正常对话保存代码后可独立发布，双击与刷新均幂等', async () => {
  await role(page, 'admin'); await expect(page.locator('#publishCode')).toBeDisabled();
  await openEntry(page, '#saveCodeDraft'); await simpleDialog(page, '保存草稿');
  await expect(dialog).toContainText('未发布草稿'); await expect(dialog).toContainText('现有已发布代码和运行任务都不会改变');
  await shot(page, '06-code-save.png'); await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#codeActionCard')).toContainText('尚未发布'); await expect(page.locator('#toast')).toContainText('尚未发布');
  await expect(page.locator('#publishCode')).toBeEnabled(); await page.reload();
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-save-effect-count', '1'); await expect(page.locator('#publishCode')).toBeEnabled();
  await openEntry(page, '#publishCode'); await simpleDialog(page, '发布代码');
  await expect(dialog).toContainText('之后的新执行会立即使用'); await expect(dialog).toContainText('不会发布 Workflow 或其他节点');
  await page.locator('#dialogConfirm').dblclick(); await expect(dialog).toBeHidden();
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-effect-count', '1'); await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v12');
  await page.reload(); await expect(page.locator('#codeActionCard')).toHaveAttribute('data-effect-count', '1');
  await expect(page.locator('#publishCode')).toBeDisabled(); await expect(page.locator('#publishCode')).toHaveText('已发布');
});

await check('15 Prompt 与清单从正常对话进入同一 Dialog，文案保持业务差异', async () => {
  await role(page, 'admin'); await openEntry(page, '#promptSaveButton'); await simpleDialog(page, '保存并生效');
  await expect(dialog).toContainText('之后的新执行会立即使用'); await expect(dialog).toContainText('不会创建 Workflow 新版本');
  await shot(page, '07-prompt-runtime.png'); await confirm(page);
  await expect(page.locator('#promptActionCard')).toHaveAttribute('data-effect-count', '1');
  await reset(page); await openEntry(page, '#manifestSaveButton'); await simpleDialog(page, '保存清单');
  await expect(dialog).toContainText('完整保存'); await expect(dialog).toContainText('不会改动历史任务产物'); await expect(dialog).toContainText('不会发布 Workflow 或代码');
  await shot(page, '08-manifest-save.png'); await confirm(page);
  await expect(page.locator('#manifestActionCard')).toHaveAttribute('data-effect-count', '1');
});

await check('16 破坏性操作在同一 Dialog 显式选择，不出现第三层', async () => {
  await role(page, 'admin'); await openEntry(page, '#resetDraftButton'); await simpleDialog(page, '重置草稿');
  await expect(page.locator('#dialogConfirm')).toBeDisabled(); await expect(page.locator('dialog:visible')).toHaveCount(1);
  await page.locator('#destructiveAck').check(); await expect(page.locator('#dialogConfirm')).toBeEnabled();
  await confirm(page); await expect(page.locator('#studioSurface')).toHaveAttribute('data-reset-effect-count', '1');
  await expect(page.locator('dialog:visible')).toHaveCount(0);
});

await check('17 权限加载、读取失败、空列表与恢复均暂停写入', async () => {
  await role(page, 'editor'); await select(page, '#accessSelect', 'loading');
  await expect(page.locator('#saveDraft')).toBeDisabled(); await page.getByRole('tab', { name: '创作 Workspace', exact: true }).click();
  await expect(page.getByLabel('正在加载 Workspace')).toBeVisible();
  await select(page, '#accessSelect', 'error'); await expect(page.locator('.error-card')).toContainText('暂时无法确认你的 Workspace 权限');
  await shot(page, '15-access-error.png'); await page.locator('[data-access-retry]').click();
  await expect(page.locator('.error-card')).toHaveCount(0); await expect(page.locator('#workspaceContent')).toBeFocused();
  await select(page, '#accessSelect', 'empty'); await expect(page.locator('.empty-state')).toContainText('没有其他可访问的 Workspace');
  await expect(page.locator('#saveDraft')).toBeDisabled();
});

await check('18 同对话读取已发布内容，敏感值不泄露', async () => {
  await reset(page); await page.locator('#manageWorkspaces').click();
  await page.locator('[data-read-target="workspace-a"]').click();
  const result = page.locator('.read-result'); await expect(result).toBeFocused();
  await expect(result).toContainText('视频课程本地化'); await expect(result).toContainText('可以读取「字幕翻译」「译文审核」Skill');
  await expect(result).toContainText('仅显示“已设置”'); await expect(result).not.toContainText('secret_set');
});

await check('19 长名称与长业务说明自然换行', async () => {
  await reset(page); await select(page, '#accessSelect', 'long'); await openEntry(page, '#saveDraft');
  await expect(dialog).toContainText('超长 Workspace 名称示例'); await expect(dialog).toContainText('长业务摘要能够自然换行');
  await fit(page, 'desktop long content');
  const rect = await dialog.evaluate((node) => { const box = node.getBoundingClientRect(); return { left: box.left, right: box.right }; });
  assert.ok(rect.left >= 0 && rect.right <= 1440);
  await page.keyboard.press('Escape');
});

await check('20 三个页签的键盘模型与后台结果', async () => {
  await reset(page); const chat = page.getByRole('tab', { name: '对话', exact: true }), tasks = page.getByRole('tab', { name: /后台任务/ }), workspace = page.getByRole('tab', { name: '创作 Workspace', exact: true });
  await chat.focus(); await page.keyboard.press('ArrowRight'); await expect(tasks).toBeFocused();
  await page.keyboard.press('ArrowRight'); await expect(workspace).toBeFocused();
  await page.keyboard.press('Home'); await expect(chat).toBeFocused(); await page.keyboard.press('End'); await expect(workspace).toBeFocused();
  await page.keyboard.press('ArrowLeft'); await expect(tasks).toBeFocused(); await expect(page.locator('#tasksList')).toContainText('已发布流程、节点配置与 Skill');
});

await check('21 390px 真实点击查看变更、保存、取消与焦点', async () => {
  const mobile = await fresh(390, 844);
  await fit(mobile, '390 proposal'); await hitTest(mobile, '#saveDraft');
  await shot(mobile, '13-mobile-proposal-390.png');
  await mobile.locator('#viewChanges').click(); await expect(mobile.locator('#changesDialog')).toBeVisible();
  await fit(mobile, '390 changes'); await mobile.locator('#changesClose').click();
  await expect(mobile.locator('#viewChanges')).toBeFocused();
  await hitTest(mobile, '#saveDraft'); await mobile.locator('#saveDraft').click();
  const current = mobile.locator('#actionDialog'); await expect(current).toBeVisible(); await fit(mobile, '390 dialog');
  const rect = await current.evaluate((node) => { const box = node.getBoundingClientRect(); return { left: box.left, right: box.right }; });
  assert.ok(rect.left >= 0 && rect.right <= 390);
  const actions = await current.locator('.dialog-actions').boundingBox(); assert.ok(actions.y >= 0 && actions.y + actions.height <= 844);
  await hitTest(mobile, '#dialogConfirm'); await shot(mobile, '14-mobile-confirmation-390.png');
  await mobile.locator('[data-dialog-close]').click(); await expect(mobile.locator('#saveDraft')).toBeFocused();
  await mobile.locator('#saveDraft').click(); await mobile.keyboard.press('Tab');
  assert.ok(await current.evaluate((node) => node.contains(document.activeElement)));
  await mobile.locator('#dialogConfirm').click(); await expect(current).toBeHidden();
  await expect(mobile.locator('#agentProposal')).toHaveAttribute('data-effect-count', '1');
});

await check('22 390px 管理员工具 Dock 可真实关闭与重开', async () => {
  const mobile = await fresh(390, 844); await role(mobile, 'admin');
  const close = mobile.locator('#dockClose'); await expect(close).toBeVisible(); await hitTest(mobile, '#dockClose');
  await close.click(); await expect(mobile.locator('#agentFrame')).toBeHidden(); await expect(mobile.locator('#adminReopen')).toBeFocused();
  await mobile.locator('#adminReopen').click(); await expect(mobile.locator('#agentFrame')).toBeVisible(); await expect(mobile.locator('#agentPicker')).toBeFocused();
  await fit(mobile, '390 admin');
});

await check('23 多内容建议保留五类独立安全身份与冻结 base', async () => {
  await reset(page); await openEntry(page, '#saveDraft');
  const value = await dialog.evaluate((node) => ({ kind: node.dataset.intentKind, target: node.dataset.targetWorkspace, origin: node.dataset.originHome, payload: JSON.parse(node.dataset.canonicalPayload) }));
  assert.equal(value.kind, 'cross_workspace_authoring_plan'); assert.equal(value.target, 'workspace-b'); assert.equal(value.origin, 'migration-hub');
  assert.equal(value.payload.length, 5);
  assert.deepEqual(value.payload.map((step) => step.kind).sort(), ['node_code_draft_save', 'node_prompt_save', 'shared_materials_save', 'skill_version_save', 'workflow_draft_save'].sort());
  const prompt = value.payload.find((step) => step.kind === 'node_prompt_save'); assert.equal(prompt.base, 'expected_base_generation=7');
  assert.ok(value.payload.every((step) => step.base && step.payload));
  const text = await page.locator('#product').innerText(); assert.ok(!text.includes('expected_base_generation'));
  await page.keyboard.press('Escape');
});

await check('24 清单 409 后对话卡预览、Dialog、结果与 Toast 全部使用最新 4 个输出', async () => {
  await role(page, 'admin'); await select(page, '#conditionSelect', 'conflict'); await openEntry(page, '#manifestSaveButton');
  const manifestCard = page.locator('#manifestActionCard'), preview = page.locator('#manifestCardPreview');
  await expect(manifestCard).toHaveAttribute('data-output-count', '3'); await expect(dialog).toHaveAttribute('data-output-count', '3');
  await expect(dialog).toContainText('当前 3 个输出'); await expect(preview).not.toContainText('审核摘要.md');
  const before = await dialog.evaluate((node) => node.dataset.intentHash);
  await page.locator('#dialogConfirm').click(); await expect(dialog).toBeVisible();
  await expect(manifestCard).toHaveAttribute('data-output-count', '4'); await expect(manifestCard).toHaveAttribute('data-effect-count', '0');
  await expect(dialog).toHaveAttribute('data-output-count', '4'); await expect(dialog).toContainText('最新 4 个输出');
  await expect(dialog).toContainText('审核摘要.md'); await expect(preview).toContainText('审核摘要.md');
  assert.equal(JSON.parse(await dialog.evaluate((node) => node.dataset.canonicalPayload)).artifact_names.length, 4);
  assert.notEqual(await dialog.evaluate((node) => node.dataset.intentHash), before);
  await confirm(page);
  await expect(manifestCard).toHaveAttribute('data-output-count', '4'); await expect(manifestCard).toHaveAttribute('data-effect-count', '1');
  await expect(manifestCard).toContainText('包含 4 个发布输出'); await expect(manifestCard).not.toContainText('包含 3 个发布输出');
  await expect(page.locator('#toast')).toContainText('包含 4 个发布输出'); await expect(page.locator('#toast')).toContainText('审核摘要.md');
  await expect(preview).toContainText('审核摘要.md'); await shot(page, '17-manifest-latest-result.png');
});

await check('25 Agent Workflow 发布暂时失败使用发布动作并可恢复', async () => {
  await role(page, 'admin'); await openEntry(page, '#saveWorkflowDraft'); await confirm(page);
  await select(page, '#conditionSelect', 'error'); await openEntry(page, '#agentPublishButton');
  await page.locator('#dialogConfirm').click(); await expect(dialog).toBeVisible();
  const error = dialog.locator('.dialog-note.error');
  await expect(error).toContainText('暂时无法发布'); await expect(error).toContainText('本次没有发布任何内容');
  await expect(error).toContainText('请稍后再点「发布新版本」'); await expect(error).not.toContainText('保存草稿');
  await expect(page.locator('#dialogConfirm')).toHaveText('发布新版本');
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '0'); await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v12');
  await page.locator('[data-dialog-close]').click(); await select(page, '#conditionSelect', 'normal');
  await openEntry(page, '#agentPublishButton'); await confirm(page);
  await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v13'); await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '1');
});

await check('26 Home 切换暂时失败使用切换动作且不改当前会话', async () => {
  await role(page, 'editor'); await select(page, '#conditionSelect', 'error'); await page.locator('#composerInput').fill('失败后保留输入');
  await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switchHomeRequest');
  await page.locator('#dialogConfirm').click(); await expect(dialog).toBeVisible();
  const error = dialog.locator('.dialog-note.error');
  await expect(error).toContainText('暂时无法切换'); await expect(error).toContainText('本次没有切换任何内容');
  await expect(error).toContainText('请稍后再点「切到这里创作」'); await expect(error).not.toContainText('保存草稿');
  await expect(page.locator('#dialogConfirm')).toHaveText('切到这里创作');
  await expect(page.locator('#homeScope')).toContainText('内容移植协调'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '1');
  await page.locator('[data-dialog-close]').click(); await page.getByRole('tab', { name: '对话', exact: true }).click();
  await expect(page.locator('#composerInput')).toHaveValue('失败后保留输入');
  await select(page, '#conditionSelect', 'normal'); await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switchHomeRequest'); await confirm(page);
  await expect(page.locator('#homeScope')).toContainText('视频i18n'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '2');
});

await check('27 新对话为空白独立会话，往返不串消息、请求、Home 或结果', async () => {
  await reset(page); await page.locator('#composerInput').fill('旧会话的未发送输入');
  await openEntry(page, '#saveDraft'); const oldIdentity = await dialog.evaluate((node) => node.dataset.intentId); await page.keyboard.press('Escape');
  await page.locator('#newChat').click();
  await expect(page.locator('#product')).toHaveAttribute('data-session-id', 'blank-1');
  await expect(page.locator('#migrationConversation')).toBeHidden(); await expect(page.locator('#emptyConversation')).toBeVisible();
  await expect(page.locator('#composerInput')).toHaveValue(''); await expect(page.locator('#saveDraft')).toBeHidden(); await expect(page.locator('#saveDraft')).toBeDisabled();
  await expect(card).toHaveAttribute('data-effect-count', '0'); await expect(page.locator('#taskCount')).toHaveText('0');
  await expect(page.locator('#sessionPicker')).toHaveValue('blank-1'); await shot(page, '18-new-session.png');
  await page.locator('#saveDraft').evaluate((node) => { node.disabled = false; node.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
  await expect(dialog).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '0');
  await page.locator('#composerInput').fill('新会话的独立任务'); await page.locator('#sendButton').click();
  await expect(page.locator('#followupMessages')).toContainText('新会话的独立任务'); await expect(page.locator('#followupMessages')).toContainText('请继续补充内容来源');
  await expect(page.locator('#emptyConversation')).toBeHidden();
  await page.locator('#sessionPicker').selectOption('migration');
  await expect(page.locator('#migrationConversation')).toBeVisible(); await expect(page.locator('#composerInput')).toHaveValue('旧会话的未发送输入');
  await openEntry(page, '#saveDraft'); assert.equal(await dialog.evaluate((node) => node.dataset.intentId), oldIdentity); await confirm(page);
  await expect(card).toHaveAttribute('data-effect-count', '1'); await expect(page.locator('#agentResult')).toContainText('草稿已保存到');
  await page.locator('#sessionPicker').selectOption('blank-1');
  await expect(page.locator('#migrationConversation')).toBeHidden(); await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#taskCount')).toHaveText('0'); await expect(page.locator('#followupMessages')).toContainText('新会话的独立任务');
  await expect(page.locator('#toast')).toBeHidden();
  assert.ok(!(await page.locator('#product').innerText()).includes('草稿已保存到'));
  await page.locator('#manageWorkspaces').click(); await openEntry(page, '#switchHomeRequest'); await confirm(page);
  await expect(page.locator('#homeScope')).toContainText('视频i18n'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '2');
  await page.locator('#sessionPicker').selectOption('migration');
  await expect(page.locator('#homeScope')).toContainText('内容移植协调'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '1');
  await expect(page.locator('#agentResult')).toContainText('草稿已保存到'); await expect(page.locator('#composerInput')).toHaveValue('旧会话的未发送输入');
  await page.locator('#sessionPicker').selectOption('blank-1');
  await expect(page.locator('#homeScope')).toContainText('视频i18n'); await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '2');
  await expect(page.locator('#followupMessages')).toContainText('新会话的独立任务');
  await page.reload(); await expect(page.locator('#product')).toHaveAttribute('data-session-id', 'blank-1');
  await expect(page.locator('#migrationConversation')).toBeHidden(); await expect(page.locator('#homeScope')).toContainText('视频i18n');
  await expect(page.locator('#product')).toHaveAttribute('data-runtime-generation', '2'); await expect(page.locator('#taskCount')).toHaveText('1');
  await expect(page.locator('#tasksList')).toContainText('已切到「视频i18n」创作'); await expect(page.locator('#tasksList')).not.toContainText('草稿已保存到');
  await expect(page.locator('#followupMessages')).toContainText('新会话的独立任务');
  await page.locator('#sessionPicker').selectOption('migration');
  await expect(page.locator('#homeScope')).toContainText('内容移植协调'); await expect(page.locator('#agentResult')).toContainText('草稿已保存到');
});

await check('28 全部消息流动作在错误会话或卡片失效时零效果，原会话仍可发布', async () => {
  await reset(page);
  await openEntry(page, '#promptSaveButton');
  await expect(dialog).toHaveAttribute('data-session-id', 'migration'); await expect(dialog).toHaveAttribute('data-suggestion-id', 'prompt:migration-hub');
  await page.locator('#migrationConversation').evaluate((node) => { node.hidden = true; });
  await page.locator('#dialogConfirm').click(); await expect(dialog).toBeHidden();
  await expect(page.locator('#promptActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#toast')).toContainText('这条建议已不在当前对话中');
  await openEntry(page, '#promptSaveButton'); await page.locator('#dialogConfirm').click();
  await page.locator('#migrationConversation').evaluate((node) => { node.hidden = true; });
  await expect(dialog).toBeHidden(); await expect(page.locator('#promptActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#toast')).toContainText('本次没有执行任何操作');

  await openEntry(page, '#saveWorkflowDraft'); await confirm(page); await openEntry(page, '#saveCodeDraft'); await confirm(page);
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await page.locator('#newChat').click(); await expect(page.locator('#product')).toHaveAttribute('data-session-id', 'blank-1');
  for (const selector of ['#saveDraft', '#saveWorkflowDraft', '#saveCodeDraft', '#promptSaveButton', '#manifestSaveButton', '#agentPublishButton', '#publishCode']) {
    const trigger = page.locator(selector); await expect(trigger).toBeHidden();
    await trigger.evaluate((node) => { node.disabled = false; node.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
    if (await dialog.isVisible()) { await page.locator('#dialogConfirm').click(); await expect(dialog).toBeHidden(); }
    await expect(dialog).toBeHidden(); await expect(page.locator('#taskCount')).toHaveText('0');
  }
  await expect(card).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#promptActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#manifestActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v12');

  await page.locator('#sessionPicker').selectOption('migration');
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#codeActionCard')).toHaveAttribute('data-save-effect-count', '1');
  await expect(page.locator('#promptActionCard')).toHaveAttribute('data-effect-count', '0');
  await expect(page.locator('#manifestActionCard')).toHaveAttribute('data-effect-count', '0');
  await openEntry(page, '#agentPublishButton'); await confirm(page);
  await expect(page.locator('#workflowActionCard')).toHaveAttribute('data-effect-count', '1'); await expect(page.locator('#canvasActiveVersion')).toHaveText('已发布 v13');
  await openEntry(page, '#publishCode'); await confirm(page); await expect(page.locator('#codeActionCard')).toHaveAttribute('data-effect-count', '1');
});

await check('29 390px admin/member/viewer 选择器可命中、聚焦并进入各自 Dialog 路径', async () => {
  for (const currentRole of ['admin', 'editor', 'viewer']) {
    const mobile = await fresh(390, 844, true); await role(mobile, currentRole); await fit(mobile, `390 ${currentRole}`);
    const geometry = await mobile.evaluate(() => {
      const title = document.querySelector('.agent-titlebar').getBoundingClientRect();
      const tabs = document.querySelector('.tabs').getBoundingClientRect();
      const session = document.querySelector('#sessionPicker').getBoundingClientRect();
      const agent = document.querySelector('#agentPicker').getBoundingClientRect();
      return { titleBottom: title.bottom, tabsTop: tabs.top, sessionBottom: session.bottom, agentBottom: agent.bottom };
    });
    assert.ok(geometry.titleBottom <= geometry.tabsTop + 1, JSON.stringify(geometry));
    assert.ok(geometry.sessionBottom <= geometry.tabsTop + 1 && geometry.agentBottom <= geometry.tabsTop + 1, JSON.stringify(geometry));
    for (const selector of ['#sessionPicker', '#agentPicker']) {
      await hitTest(mobile, selector); await mobile.locator(selector).focus(); await expect(mobile.locator(selector)).toBeFocused();
    }
    await mobile.locator('#agentPicker').tap(); await mobile.locator('#agentPicker').selectOption('velites');
    await expect(mobile.locator('#agentPicker')).toHaveValue('velites');
    await mobile.locator('#sessionPicker').tap(); await expect(mobile.locator('#sessionPicker')).toHaveValue('migration');
    if (currentRole === 'admin') {
      await hitTest(mobile, '#saveWorkflowDraft'); await mobile.locator('#saveWorkflowDraft').tap();
      await expect(mobile.locator('#actionDialog')).toBeVisible(); await mobile.locator('[data-dialog-close]').tap();
      await expect(mobile.locator('#saveWorkflowDraft')).toBeFocused();
    } else if (currentRole === 'editor') {
      await hitTest(mobile, '#saveDraft'); await mobile.locator('#saveDraft').tap();
      await expect(mobile.locator('#actionDialog')).toBeVisible(); await mobile.locator('[data-dialog-close]').tap();
      await expect(mobile.locator('#saveDraft')).toBeFocused();
    } else {
      await mobile.locator('#viewChanges').tap(); await expect(mobile.locator('#changesDialog')).toBeVisible();
      await mobile.locator('#changesClose').tap(); await expect(mobile.locator('#viewChanges')).toBeFocused();
    }
    if (currentRole !== 'viewer') {
      await mobile.locator('#newChat').tap(); await expect(mobile.locator('#product')).toHaveAttribute('data-session-id', 'blank-1');
      await hitTest(mobile, '#sessionPicker'); await mobile.locator('#sessionPicker').tap();
      await mobile.locator('#sessionPicker').selectOption('migration');
      await expect(mobile.locator('#product')).toHaveAttribute('data-session-id', 'migration');
      await expect(mobile.locator('#agentPicker')).toHaveValue('velites');
    }
    await fit(mobile, `390 ${currentRole} after interaction`);
  }
});

await check('30 离线 confirmed 回放与 owner/hash/key 负例均零新增效果', async () => {
  await openLab(page);
  for (const scenario of ['valid', 'wrong-owner', 'wrong-hash', 'wrong-key']) {
    await page.locator('#securityHarness').evaluate((node) => { node.open = true; });
    await page.locator('#securityCase').selectOption(scenario); await page.locator('#runSecurityCase').click();
    const output = page.locator('#securityResult'); await expect(output).toHaveAttribute('data-new-effects', '0');
    await expect(output).toHaveAttribute('data-allowed', scenario === 'valid' ? 'true' : 'false');
    if (scenario === 'valid') await expect(output).toContainText('恢复原结果'); else await expect(output).toContainText('不恢复原回执');
  }
  await labShot(page, '16-offline-security.png');
  assert.deepEqual(errors, []); assert.ok(requests.every((value) => value === url));
});

console.log(JSON.stringify({ chromium: browser.version(), playwright: '1.61.1', checks: passed.length, passed, pageErrors: errors, requests: requests.length }, null, 2));
for (const context of contexts) await context.close();
await browser.close();
