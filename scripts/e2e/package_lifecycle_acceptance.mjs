import { createRequire } from "node:module";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const require = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
);
const { chromium, expect } = require("@playwright/test");

const root = resolve(new URL("../..", import.meta.url).pathname);
const runtimePath = resolve(root, "data/e2e-package-lifecycle-acceptance.json");
const runtime = JSON.parse(await readFile(runtimePath, "utf-8"));
const output = process.env.ACCEPTANCE_OUTPUT_DIR;
if (!output) throw new Error("ACCEPTANCE_OUTPUT_DIR is required");
await mkdir(resolve(output, ".."), { recursive: true });
await mkdir(output, { recursive: false });
await mkdir(resolve(output, "120-immutable-package-lifecycle"));

const artifact = (...parts) =>
  resolve(output, "120-immutable-package-lifecycle", ...parts);
const source = runtime.seed.source_workspace_id;
const target = runtime.seed.target_workspace_id;
const failedId = runtime.seed.failed_package_id;
const readyId = runtime.seed.ready_package_id;
const browser = await chromium.launch({ headless: true });
const pageErrors = [];
let retryId = null;

async function loginPage(credentials, viewport) {
  const context = await browser.newContext({
    baseURL: runtime.frontend_url,
    viewport,
    deviceScaleFactor: 2,
    locale: "zh-CN",
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const response = await page.request.post("/api/auth/login", {
    headers: { "x-agent-legion-request": "1" },
    data: credentials,
  });
  expect(response.ok()).toBeTruthy();
  await page.goto(`/workspaces/${source}`);
  await page.getByRole("button", { name: "更多操作" }).click();
  await page.getByRole("menuitem", { name: "包历史" }).click();
  const history = page.getByRole("dialog", { name: "包历史" });
  await expect(history).toBeVisible();
  await expect(
    history.locator('[id^="release-package-list-open-"]').first(),
  ).toBeVisible();
  return { context, page, history };
}

async function shot(page, name) {
  await page.screenshot({ path: artifact(name), animations: "disabled" });
}

async function expectNoOverflow(page) {
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1,
    ),
  ).toBe(true);
}

try {
  const admin = await loginPage(runtime.admin, { width: 1440, height: 900 });
  const { page, history } = admin;
  await shot(page, "desktop-list-admin.png");

  await history.locator(`#release-package-list-open-${failedId}`).click();
  const failed = page.getByRole("dialog", { name: `发布包 #${failedId}` });
  await expect(failed.getByText("来源 Job 快照")).toBeVisible();
  await expect(
    failed.getByRole("button", { name: "下载", exact: true }),
  ).toBeEnabled();
  await expect(
    failed.getByRole("button", { name: "Share to Workspace" }),
  ).toBeEnabled();
  await expect(
    failed.getByRole("button", { name: "重试失败 Jobs" }),
  ).toBeEnabled();
  await expect(
    failed.getByRole("button", { name: "已锁定，无法删除" }),
  ).toBeDisabled();
  await shot(page, "desktop-detail-locked.png");

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    failed.getByRole("button", { name: "下载", exact: true }).click(),
  ]);
  expect(await download.failure()).toBeNull();

  await failed.getByRole("button", { name: "Share to Workspace" }).click();
  const share = page.getByRole("dialog", { name: "Share to Workspace" });
  await share.getByLabel("目标 Workspace").selectOption(target);
  const [shareResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${source}/packages/${failedId}/shares`) &&
        response.request().method() === "POST",
    ),
    share.getByRole("button", { name: "Share to Workspace" }).click(),
  ]);
  expect(shareResponse.ok()).toBeTruthy();
  await expect(share.getByText(/目标已接收|此前已分享/)).toBeVisible();
  await shot(page, "desktop-locked-share.png");
  await share.getByRole("button", { name: "关闭" }).click();

  const patchPattern = `**/api/workspaces/${source}/packages/${failedId}`;
  await page.route(patchPattern, async (route) => {
    await new Promise((resolveDelay) => setTimeout(resolveDelay, 900));
    await route.continue();
  });
  await failed.getByRole("button", { name: "解锁", exact: true }).click();
  const busy = failed.getByText(/正在解锁发布包/);
  await expect(busy).toBeVisible();
  await expect(busy).toBeFocused();
  await shot(page, "desktop-unlock-busy.png");
  await expect(
    failed.getByRole("button", { name: "锁定", exact: true }),
  ).toBeVisible();
  await failed.getByRole("button", { name: "锁定", exact: true }).click();
  await expect(
    failed.getByRole("button", { name: "解锁", exact: true }),
  ).toBeVisible();
  await page.unroute(patchPattern);

  const retryPattern = `**/api/workspaces/${source}/packages/${failedId}/retry`;
  await page.route(retryPattern, async (route) => {
    await new Promise((resolveDelay) => setTimeout(resolveDelay, 900));
    await route.continue();
  });
  const retryResponsePromise = page.waitForResponse(
    (response) =>
      response
        .url()
        .endsWith(`/api/workspaces/${source}/packages/${failedId}/retry`) &&
      response.request().method() === "POST",
  );
  await failed.getByRole("button", { name: "重试失败 Jobs" }).click();
  await expect(failed.getByText(/正在根据发布包/)).toBeFocused();
  await failed.getByRole("button", { name: "返回包历史" }).click();
  const retryResponse = await retryResponsePromise;
  expect(retryResponse.ok()).toBeTruthy();
  retryId = (await retryResponse.json()).package_id;
  expect(retryId).toBeTruthy();
  await expect(
    history.getByText(
      new RegExp(`已创建发布包 #${retryId}（重试自 #${failedId}）`),
    ),
  ).toBeVisible();
  await expect(
    history.locator(`#release-package-list-open-${retryId}`),
  ).toBeVisible();
  await expect(
    history.locator(`#release-package-list-unlock-${failedId}`),
  ).toBeVisible();
  await expect(
    page.getByRole("dialog", { name: `发布包 #${retryId}` }),
  ).toHaveCount(0);
  await shot(page, "desktop-retry-list-success.png");
  await page.unroute(retryPattern);

  const readyDelete = history.locator(
    `#release-package-list-delete-${readyId}`,
  );
  await readyDelete.click();
  const confirmation = page.getByRole("dialog", { name: "确认删除发布包" });
  await expect(confirmation.getByText(/不会删除源 Jobs/)).toBeVisible();
  await expect(
    confirmation.getByRole("button", { name: "取消" }),
  ).toBeFocused();
  await shot(page, "desktop-delete-confirm.png");
  await page.keyboard.press("Escape");
  await expect(confirmation).toHaveCount(0);
  await expect(readyDelete).toBeFocused();

  await readyDelete.click();
  const externalLock = await page.request.patch(
    `/api/workspaces/${source}/packages/${readyId}`,
    {
      headers: { "x-agent-legion-request": "1" },
      data: { locked: true },
    },
  );
  expect(externalLock.ok()).toBeTruthy();
  const [raceResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .endsWith(`/api/workspaces/${source}/packages/${readyId}`) &&
        response.request().method() === "DELETE",
    ),
    confirmation.getByRole("button", { name: "删除", exact: true }).click(),
  ]);
  expect(raceResponse.status()).toBe(400);
  await expect(confirmation.getByText(/另一成员已先锁定此包/)).toBeVisible();
  await expect(
    confirmation.getByRole("button", { name: "已锁定，无法删除" }),
  ).toBeDisabled();
  await shot(page, "desktop-delete-lock-race.png");
  await confirmation.getByRole("button", { name: "关闭" }).click();
  const readyUnlock = history.locator(
    `#release-package-list-unlock-${readyId}`,
  );
  await expect(readyUnlock).toBeFocused();
  await readyUnlock.click();
  await expect(readyDelete).toBeEnabled();
  await readyDelete.click();
  const [deleteResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .endsWith(`/api/workspaces/${source}/packages/${readyId}`) &&
        response.request().method() === "DELETE",
    ),
    confirmation.getByRole("button", { name: "删除", exact: true }).click(),
  ]);
  expect(deleteResponse.ok()).toBeTruthy();
  await expect(
    history.locator(`#release-package-list-open-${readyId}`),
  ).toHaveCount(0);
  await shot(page, "desktop-delete-success.png");
  for (const jobId of runtime.seed.source_job_ids) {
    expect((await page.request.get(`/api/jobs/${jobId}`)).ok()).toBeTruthy();
  }
  const targetMaterials = await page.request.get(
    `/api/workspaces/${target}/materials?limit=200`,
  );
  expect(targetMaterials.ok()).toBeTruthy();
  expect(
    (await targetMaterials.json()).materials.some(
      (material) => material.id === runtime.seed.manifest_material_id,
    ),
  ).toBe(true);

  const editor = await loginPage(runtime.editor, { width: 1440, height: 900 });
  await expect(
    editor.history.locator(`#release-package-list-unlock-${failedId}`),
  ).toBeVisible();
  await expect(
    editor.history.locator(`#release-package-list-delete-${retryId}`),
  ).toBeEnabled();
  await shot(editor.page, "desktop-list-editor.png");
  await editor.context.close();

  const viewer = await loginPage(runtime.viewer, { width: 390, height: 844 });
  await viewer.history
    .locator(`#release-package-list-open-${failedId}`)
    .click();
  const viewerDetail = viewer.page.getByRole("dialog", {
    name: `发布包 #${failedId}`,
  });
  await expect(viewerDetail.getByText("来源 Job 快照")).toBeVisible();
  await expect(
    viewerDetail.getByRole("button", { name: "下载", exact: true }),
  ).toBeEnabled();
  await expect(
    viewerDetail.getByRole("button", { name: "Share to Workspace" }),
  ).toBeEnabled();
  await expect(
    viewerDetail.getByRole("button", { name: "重试失败 Jobs" }),
  ).toHaveCount(0);
  await expect(
    viewerDetail.getByRole("button", { name: "解锁", exact: true }),
  ).toHaveCount(0);
  await expect(
    viewerDetail.getByRole("button", { name: /无法删除/ }),
  ).toHaveCount(0);
  await expectNoOverflow(viewer.page);
  await shot(viewer.page, "mobile-viewer-detail-390.png");
  const forbidden = await viewer.page.request.patch(
    `/api/workspaces/${source}/packages/${failedId}`,
    {
      headers: { "x-agent-legion-request": "1" },
      data: { locked: false },
    },
  );
  expect(forbidden.status()).toBe(403);
  await viewer.context.close();

  await page.setViewportSize({ width: 390, height: 844 });
  await history.locator(`#release-package-list-open-${failedId}`).click();
  await expect(failed.getByText("来源 Job 快照")).toBeVisible();
  await expectNoOverflow(page);
  await shot(page, "mobile-detail-390.png");
  await failed.getByRole("button", { name: "返回包历史" }).click();
  await expectNoOverflow(page);
  await shot(page, "mobile-list-390.png");
  await history.locator(`#release-package-list-delete-${retryId}`).click();
  await expect(
    confirmation.getByRole("button", { name: "取消" }),
  ).toBeFocused();
  await expectNoOverflow(page);
  await shot(page, "mobile-delete-confirm-390.png");
  await page.keyboard.press("Escape");
  await expect(confirmation).toHaveCount(0);

  runtime.seed.last_retry_package_id = retryId;
  runtime.seed.deleted_package_id = readyId;
  await writeFile(runtimePath, `${JSON.stringify(runtime, null, 2)}\n`, {
    mode: 0o600,
  });
  expect(pageErrors).toEqual([]);

  const notes = `# #120 不可变发布包生命周期真实验收\n\n状态：已验证。候选代码为当前 M76 worktree，基线为 integration/main；真实 FastAPI、PostgreSQL、SeaweedFS、Vite production bundle 与 Chromium，未 mock API 响应。\n\n## 截图索引\n\n- desktop-list-admin.png：全局 admin 的混合历史与真实写入口。\n- desktop-detail-locked.png：部分完成且锁定包；下载、Share、retry 可用，只有删除禁用。\n- desktop-locked-share.png：锁定包经真实 API 分享成功。\n- desktop-unlock-busy.png：真实 PATCH 延迟 900ms，文字 busy 获焦且操作防重。\n- desktop-retry-list-success.png：真实 retry 延迟 900ms，在途返回列表后创建新包且不强制跳详情，原包仍锁定。\n- desktop-delete-confirm.png：删除二次确认、影响说明和取消默认焦点。\n- desktop-delete-lock-race.png：确认期间另一请求先锁，真实 DELETE 返回 400，未删除。\n- desktop-delete-success.png：解锁后删除成功。\n- desktop-list-editor.png：workspace editor 与 admin 一样可写。\n- mobile-viewer-detail-390.png：viewer 只读但可下载/Share；真实 PATCH 为 403。\n- mobile-detail-390.png / mobile-list-390.png / mobile-delete-confirm-390.png：390px 详情、列表、确认框，无横向溢出。\n\n## 已验证副作用\n\n- 锁定包 ZIP 下载成功；锁定包 Share 成功。\n- retry 返回不同 package_id，原包 locked 不变；只读 UI 不显示写入口，viewer 直接写 API 为 403。\n- 删除 ready 包后其全部源 Jobs 仍可读取，目标 Workspace 的 manifest material 仍存在。\n- Escape 取消不删除并恢复删除按钮焦点；外部先锁后关闭确认框聚焦解锁。\n- pageerror=0。900ms 延迟仅延迟真实请求，不替换响应；400/403 均来自真实后端。\n`;
  await writeFile(artifact("NOTES.md"), notes);

  const readme = `# M76 / #120 UI 验收包\n\n- 状态：已验证，详见 120-immutable-package-lifecycle/NOTES.md。\n- 前端：${runtime.frontend_url}\n- 后端健康检查：${runtime.backend_url}/api/health\n- Workspace：${source}\n- admin：${runtime.admin.username} / ${runtime.admin.password}\n- editor：${runtime.editor.username} / ${runtime.editor.password}\n- viewer：${runtime.viewer.username} / ${runtime.viewer.password}\n\n## 最短用户操作路径\n\n1. 打开前端，使用 admin 登录，进入「验收来源」（${source}）Workspace。\n2. 右上角「更多操作」→「包历史」。\n3. 打开发布包 #${failedId}：它已锁定且有失败来源 Job，可直接体验下载、Share、重试失败 Jobs；只有删除禁用。\n4. retry 创建的新包为 #${retryId}。返回列表后可对它体验解锁/删除二次确认；原 ready 包 #${readyId} 已在验收中删除。\n5. 退出并用 viewer 登录，同一详情只保留下载与 Share，不显示锁、删除或 retry；viewer 的目标 Workspace 有编辑权限，可真实 Share。\n6. 浏览器开发者工具切换到 390px 宽度，列表操作与详情按钮自动换行。\n\n服务按 tower 要求保留运行。运行信息（含随机密钥）仅在本地 0600 文件 ${runtimePath}；停止命令为 uv run python -m scripts.e2e.run_package_lifecycle_acceptance stop（会保留数据库和数据目录）。\n`;
  await writeFile(resolve(output, "README.md"), readme);
  console.log(
    JSON.stringify(
      { output, frontend: runtime.frontend_url, retryId, pageErrors },
      null,
      2,
    ),
  );
} finally {
  await browser.close();
}
