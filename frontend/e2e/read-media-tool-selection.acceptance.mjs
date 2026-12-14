import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium, expect } from '@playwright/test'
import yaml from 'js-yaml'

const required = (name) => {
  const value = process.env[name]
  if (!value) throw new Error(`${name} is required`)
  return value
}

const baseURL = required('UI_ACCEPTANCE_BASE_URL')
const output = required('UI_ACCEPTANCE_DIR')
const workspaceId = required('UI_ACCEPTANCE_WORKSPACE_ID')
const credentials = {
  username: required('UI_ACCEPTANCE_USERNAME'),
  password: required('UI_ACCEPTANCE_PASSWORD'),
}
const candidate = process.env.UI_ACCEPTANCE_CANDIDATE ?? 'working tree'
const issueDir = join(output, '1603-read-media-tool-selection')
const CSRF = { 'x-agent-legion-request': '1' }

async function responseOk(response, label) {
  if (!response.ok()) {
    throw new Error(
      `${label}: HTTP ${response.status()} ${await response.text()}`
    )
  }
  return response.json()
}

function definitionTools(active, nodeKey = 'inspect') {
  const definition = yaml.load(active.definition_yaml)
  return definition.nodes[nodeKey].tools ?? []
}

const initialDefinition = (id) => `schema_version: 2
key: ${id}
label: Issue 1603 acceptance
nodes:
  inspect:
    type: agent
    label: Inspect contact sheet
    capability: inspect
    inputs: []
    outputs: []
    execution:
      runtime: velites
      provider: vision-stub
      model: vision-model
    skill:
      key: content-video-source/resolve-speaker-characters
      ref: latest
edges: []
intake:
  modes:
    manual:
      label: Manual
      input_field: text
`

await mkdir(issueDir, { recursive: true })
const browser = await chromium.launch({ headless: true })
const context = await browser.newContext({
  baseURL,
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})
const page = await context.newPage()
const evidence = { candidate, workspaceId, screenshots: [] }

try {
  await responseOk(
    await page.request.post('/api/auth/login', {
      headers: CSRF,
      data: credentials,
    }),
    'login'
  )
  const createdWorkspace = await page.request.post('/api/workspaces', {
    headers: CSRF,
    data: { id: workspaceId, name: 'Issue 1603 UI acceptance' },
  })
  if (createdWorkspace.status() !== 409) {
    await responseOk(createdWorkspace, 'create workspace')
  }

  const activePath = `/api/workspaces/${workspaceId}/workflow-revisions/active`
  let activeResponse = await page.request.get(activePath)
  if (activeResponse.status() === 404) {
    const published = await responseOk(
      await page.request.post(
        `/api/workspaces/${workspaceId}/workflow-drafts/publish`,
        {
          headers: CSRF,
          data: { definition_yaml: initialDefinition(workspaceId) },
        }
      ),
      'publish initial revision'
    )
    expect(published.valid).toBe(true)
    activeResponse = await page.request.get(activePath)
  }
  let active = await responseOk(activeResponse, 'read active revision')
  if (definitionTools(active).length !== 0) {
    throw new Error('acceptance requires a fresh workspace with default tools')
  }

  const catalog = await responseOk(
    await page.request.get('/api/agent-runtimes'),
    'runtime tool catalog'
  )
  const tools = catalog.runtimes.velites.tools
  const defaults = tools
    .filter((tool) => tool.tier === 'default')
    .map((tool) => tool.name)
  const readMedia = tools.find((tool) => tool.name === 'read_media')
  expect(defaults).toEqual(['read', 'write', 'bash'])
  expect(readMedia).toMatchObject({ name: 'read_media', tier: 'opt-in' })
  evidence.catalog = { defaults, readMedia }

  await page.goto(`/workspaces/${workspaceId}/workflow-studio`)
  const node = page
    .locator('.react-flow__node')
    .filter({ hasText: 'Inspect contact sheet' })
    .first()
  await expect(node).toBeVisible({ timeout: 30_000 })
  await node.click()
  const runtime = page.locator('section[aria-label="运行配置"]')
  await expect(runtime).toBeVisible()
  await expect(runtime.getByText(/当前生效：read, write, bash/)).toBeVisible()
  await runtime.screenshot({
    path: join(issueDir, '01-default-tools.png'),
    animations: 'disabled',
  })
  evidence.screenshots.push('01-default-tools.png')

  await runtime.getByRole('button', { name: /添加工具/ }).click()
  await expect(
    page.getByRole('menuitem', { name: 'read_media', exact: true })
  ).toBeVisible()
  await page.screenshot({
    path: join(issueDir, '02-read-media-opt-in.png'),
    fullPage: true,
    animations: 'disabled',
  })
  evidence.screenshots.push('02-read-media-opt-in.png')
  await page.getByRole('menuitem', { name: 'read_media', exact: true }).click()
  await expect(
    runtime.getByRole('button', { name: '移除 read_media', exact: true })
  ).toBeVisible()

  const [saveResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .endsWith(`/api/workspaces/${workspaceId}/workflow-runtime`) &&
        response.request().method() === 'PATCH'
    ),
    (async () => {
      await runtime
        .getByRole('button', { name: '保存运行配置', exact: true })
        .click()
      await page
        .getByRole('dialog')
        .getByRole('button', { name: '保存并生效', exact: true })
        .click()
    })(),
  ])
  const saved = await responseOk(saveResponse, 'save runtime tools')
  expect(saved.runtime_version.changed_keys).toEqual(['nodes.inspect.tools'])
  await expect(page.getByText(/运行配置已保存并生效/).first()).toBeVisible({
    timeout: 30_000,
  })
  active = await responseOk(
    await page.request.get(activePath),
    'read saved revision'
  )
  expect(definitionTools(active)).toEqual(['read_media'])
  evidence.save = {
    changedKeys: saved.runtime_version.changed_keys,
    activeTools: definitionTools(active),
    revisionId: saved.revision.id,
    revisionVersion: saved.revision.version,
  }

  await page.reload()
  await expect(node).toBeVisible({ timeout: 30_000 })
  await node.click()
  await expect(runtime).toBeVisible()
  await expect(
    runtime.getByRole('button', { name: '移除 read_media', exact: true })
  ).toBeVisible()
  await expect(
    runtime.getByRole('button', { name: '保存运行配置', exact: true })
  ).toBeDisabled()
  await runtime.screenshot({
    path: join(issueDir, '03-saved-reloaded.png'),
    animations: 'disabled',
  })
  evidence.screenshots.push('03-saved-reloaded.png')
  evidence.reload = { tools: ['read_media'], saveDisabled: true }

  for (const label of [
    'Issue 1603 acceptance v2',
    'Issue 1603 acceptance v3',
  ]) {
    const definition = yaml.load(active.definition_yaml)
    definition.label = label
    const published = await responseOk(
      await page.request.post(
        `/api/workspaces/${workspaceId}/workflow-drafts/publish`,
        {
          headers: CSRF,
          data: { definition_yaml: yaml.dump(definition) },
        }
      ),
      `publish ${label}`
    )
    expect(published.valid).toBe(true)
    active = await responseOk(
      await page.request.get(activePath),
      `read ${label}`
    )
  }
  expect(active.revision.version).toBe(3)
  expect(definitionTools(active)).toEqual(['read_media'])

  await page.reload()
  await page.locator('button[aria-label^="版本 v"]').click()
  await page.getByRole('menuitem').filter({ hasText: /^v2/ }).click()
  await expect(node).toBeVisible({ timeout: 30_000 })
  await node.click()
  await expect(runtime).toBeVisible()
  await expect(
    runtime.getByText(/查看历史版本时不可修改运行配置/)
  ).toBeVisible()
  await expect(
    runtime.getByRole('button', { name: '移除 read_media', exact: true })
  ).toBeVisible()
  await expect(runtime.getByRole('button', { name: /添加工具/ })).toBeDisabled()
  await expect(
    runtime.getByRole('button', { name: '保存运行配置', exact: true })
  ).toBeDisabled()
  await expect(
    runtime.getByRole('button', { name: '移除 read_media', exact: true })
  ).toBeDisabled()
  await runtime.screenshot({
    path: join(issueDir, '04-read-only-revision.png'),
    animations: 'disabled',
  })
  evidence.screenshots.push('04-read-only-revision.png')
  evidence.readOnly = {
    revision: 2,
    chipVisible: true,
    addDisabled: true,
    saveDisabled: true,
    deleteDisabled: true,
  }

  await writeFile(
    join(issueDir, 'evidence.json'),
    JSON.stringify(evidence, null, 2) + '\n',
    'utf8'
  )
  await writeFile(
    join(issueDir, 'NOTES.md'),
    `# #1603 read_media 工具选择 UI 验收\n\n` +
      `- 状态：已验证（真实后端/前端 + Playwright，1440×900、deviceScaleFactor=2、zh-CN）。\n` +
      `- 候选：${candidate}；workspace：${workspaceId}。\n` +
      `- 目录假设：auto 模式无法提问，按 tower 的“桌面独立目录”要求使用 ${output}；创建前目录不存在。\n` +
      `- 内置浏览器：此 subagent 未启用，工具返回 unavailable；按本技能改用项目 @playwright/test。\n` +
      `- 环境例外：共享库一条既有 workspace 缺 default_entity 使 GET /api/workspaces 500；未修改历史数据，验收改用专用 workspace 直接创建/读取。\n` +
      `- 01：未选择时默认档仍是 read/write/bash。\n` +
      `- 02：现有“添加工具”菜单出现 read_media（opt-in），无新增 UI 组件。\n` +
      `- 03：PATCH changed_keys=nodes.inspect.tools；active revision 保存 read_media，重载后 chip 仍在、保存键禁用。\n` +
      `- 04：v2 历史 revision 中 read_media 可见，添加/保存禁用且 chip 删除按钮禁用。\n` +
      `- manifest：active definition 的 tools=[read_media]；dispatch/frozen manifest 映射由 tests/agent_runtime/test_runtime_tool_catalog.py 的真实目录/manifest_tools 契约测试交叉验证。未创建真实视觉 job，避免把 stub UI 验收冒充模型语义验收。\n` +
      `- 服务：按 tower 要求保留 ${baseURL}（后端经 Vite /api 代理），供维护者复核；验收账号 ${credentials.username} / ${credentials.password}（仅本机共享开发库）。\n`,
    'utf8'
  )
  await writeFile(
    join(output, 'README.md'),
    `# UI 验收包\n\n- [1603-read-media-tool-selection](1603-read-media-tool-selection/NOTES.md)：read_media opt-in、默认档、保存/重载与历史只读——已验证。\n`,
    'utf8'
  )
  console.log(JSON.stringify({ ok: true, output, evidence }, null, 2))
} finally {
  await context.close()
  await browser.close()
}
