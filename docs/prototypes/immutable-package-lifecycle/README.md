# 不可变发布包生命周期 HTML 原型（#120）

状态：**等待 owner 明确验收**。本目录只提供可交互 HTML 原型，不包含生产 UI/API 修改，不关闭 issue，也不创建 tag 或 Release；owner 确认原型前不得开始生产实现。

## 打开方式

直接用浏览器打开 [`index.html`](index.html)，或在仓库根目录运行：

```bash
open docs/prototypes/immutable-package-lifecycle/index.html
```

HTML 内联全部样式、Material 风格 SVG 图标和脚本，无需安装依赖或启动服务。它不会发起网络请求，不会生成真实下载，也不会删除、锁定、重试或分享任何真实发布包。页面中的 Workspace、Job、artifact、hash 和时间均为通用虚构数据。

顶部「角色 / 写操作结果 / 读取结果 / 服务端竞态 / 视口」是**原型演练工具，不是拟上线 UI**。下方 Package History 才是本次需确认的界面。

## 已核实的真实 API 语义

依据 issue [#120](https://github.com/LuciusCao/agent-legion/issues/120)、`server/app/routes/packages.py`、`server/app/routes/release_packages.py`、`server/app/routes/package_shares.py`、`server/app/services/workspace_package_lifecycle.py`、`server/app/services/release_package_intake.py`、`server/app/services/release_package_records.py`、`server/app/auth/dependencies.py` 与 `docs/architecture/backend.md` 的不可变发布包章节。

### 角色 × 动作矩阵

| 动作 | viewer | editor | 全局 admin | 状态与锁定约束 |
| --- | --- | --- | --- | --- |
| 查看历史、详情、来源 Jobs、实际 artifacts | 可以 | 可以 | 可以 | 所有不可变包状态；锁定不影响 |
| 下载 ZIP | 可以 | 可以 | 可以 | 仅 `ready` / `ready_with_failures`；锁定不影响 |
| Share to Workspace | 可以 | 可以 | 可以 | 源 workspace 至少 viewer，且目标 workspace 为 editor/admin；仅 `ready` / `ready_with_failures` 且有 `package_manifest_hash`；锁定不影响 |
| 锁定 / 解锁 | 不可以（403） | 可以 | 可以 | `PATCH /api/workspaces/{workspace_id}/packages/{package_id}`，body 为 `{"locked": true|false}`；API 不额外限制包状态 |
| 删除 | 不可以（403） | 可以 | 可以 | `DELETE` 同一路径；仅未锁定包；删除时后端重新读取锁定状态，已锁定返回 `400 Package is locked` |
| 重试失败 Jobs | 不可以（403） | 可以 | 可以 | 原包必须至少有一条 `status=failed` 的来源 Job；创建关联的新不可变包，不修改原包；锁定不影响 |

补充边界：

- 全局 admin 由共享鉴权 guard 放行；普通非成员得到 enumeration-safe 404，viewer 的写操作得到 403。Studio scoped token 不能直接 lock/delete/retry/Share。
- 本原型不新增 rename 入口。通用 PATCH 虽支持 `name`，但它不是 #120 这次待验收的不可变包生命周期缺口。
- 删除不可变包会删除其记录、包自有 raw snapshots 和 ZIP 缓存；不会删除源 Jobs。已经分享到目标 workspace 的材料有独立身份，不随源包删除而撤回。
- 重试只纳入原包的失败 Jobs，沿用原包的 release manifest revision/hash 作为发布范围，创建 `retry_of_package_id` 指向原包的新包；不会重打成功项，也不会改写原包 hash 或锁定状态。它不是回放原包旧字节：API 在 retry 受理时重新读取并冻结这些失败 Jobs 的当前状态、workflow revision 与精确 artifact rows。原型未模拟源 Job 在两次发布之间发生变化，因此示例 revision 保持不变。
- Legacy 行只用于混合历史列表的视觉对照；不会为它虚构不可变内容清单、Share 或 retry 能力。

### 状态 × 动作矩阵

「重试」一列的唯一数据前提是原包当前有失败 Job，而不是单看包级状态。

| 包级状态 | 查看 | 下载 | Share | 锁定 / 解锁 | 删除 | 重试失败 Jobs |
| --- | --- | --- | --- | --- | --- | --- |
| `queued` / `building` | 可以 | 不可以 | 不可以 | editor/admin | 未锁定时 editor/admin | 有失败 Job 时 editor/admin |
| `ready` | 可以 | 可以 | 可以 | editor/admin | 未锁定时 editor/admin | 通常无失败 Job，按钮不出现 |
| `ready_with_failures` | 可以 | 可以 | 可以，仅分享成功 artifacts | editor/admin | 未锁定时 editor/admin | 有失败 Job 时 editor/admin |
| `failed` | 可以 | 不可以 | 不可以 | editor/admin | 未锁定时 editor/admin | 有失败 Job 时 editor/admin |
| `cancelled` | 可以 | 不可以 | 不可以 | editor/admin | 未锁定时 editor/admin | 有失败 Job 时 editor/admin；未执行 Job 不等于失败 |

**锁定的完整影响面只有删除。** 原型不会把锁定描述为“禁止分享”“禁止下载”“禁止重试”或“内容变得不可变”；不可变性来自创建时冻结的 Jobs、workflow revision、artifact version/hash，而不是 `locked` 标志。

## 建议验收路径

### 1. 列表与详情两种入口

1. 默认以 editor 打开混合包历史。点击行主体进入详情，使用「返回包历史」返回。
2. 在列表行和详情顶部分别核对锁定/解锁、下载与删除入口；Share 和失败项重试保留在详情。
3. 打开「标准发布 · 部分完成批次」。它已锁定但仍可下载、Share 和重试失败 Jobs，只有删除禁用；锁定说明明确写出这一影响面。
4. 打开失败或已取消批次，核对失败原因与「重试失败 Jobs」。停留在原详情时，成功后进入一个新 `building` 包，详情显示「重试自 #…」，原包保持不变；慢 retry 在途返回列表则保留用户选择，完成后只在列表提示并出现新包，不强制重新打开详情。
5. `building`、无可用包 Hash 的失败/取消包均不开放下载或 Share；Legacy 不出现不可变详情、Share 或 retry。

### 2. 权限

1. 切换 viewer：可进入全部不可变详情；可下载 ready/部分完成包；Share 对话框说明“源只读 + 目标 editor”。锁定、解锁、删除和重试入口不出现。
2. 切换 editor：上述写操作出现；无失败 Jobs 的 ready 包仍不显示重试。
3. 切换全局 admin：有效写权限与 editor 相同。这里不虚构“admin 可删除已锁定包”；后端仍返回 400。
4. viewer 的 Share 不是跨 workspace 权限绕过：目标下拉只列出当前用户有编辑权限的其他 workspace。

### 3. 删除确认、慢、错误与竞态

1. 对未锁定包点击删除。确认框核对包名、ID、类型和状态，说明不可撤销、删除包快照/ZIP 缓存、不影响源 Jobs 和已接收的 Share 材料。
2. 取消按钮、Escape 和 backdrop 都关闭且不删除，焦点返回原删除按钮。确认按钮不是默认焦点。
3. 「写操作结果 = 慢响应后成功 / 慢响应后失败」：列表与详情都显示带文字的 `role=status` busy 公告并同步聚焦；行主体、刷新、关闭和动作按钮在途禁用，不出现可聚焦但静默无效的控件。慢成功恢复到对应动作或结果，慢失败转到可重试错误；删除确认也保持取消、Escape、backdrop 和重复提交不可用。
4. 「写操作结果 = 失败 / 慢响应后失败」：确认框或当前页面显示可重试错误，包仍在；lock/unlock/download/Share/retry 同样保留旧状态并提供错误反馈。
5. 「服务端竞态 = 删除前被其他成员锁定」：即使打开确认框时按钮可用，最终删除仍返回 400，确认框更新为已锁定且禁止继续确认；关闭后焦点到解锁按钮。将竞态恢复为「无」后可继续演练。
6. 「读取结果 = 慢加载 / 加载失败」：刷新列表或打开详情时显示保留现有摘要的加载/错误状态；错误可重试，不把旧快照伪装成最新成功结果。

### 4. 键盘与 390px

- Tab / Shift+Tab 可到达行主体、行操作和详情操作；焦点样式清晰。慢写开始即同步聚焦可见 busy 公告，成功/失败和用户在途返回列表后均明确接管焦点，不留 `BODY` 空窗。删除和 Share 使用原生 modal `<dialog>`，Tab / Shift+Tab 圈定在顶层对话框内，关闭后恢复触发点焦点。
- 「视口 = 390px」或直接把浏览器缩到 390px：列表操作换到行下方，详情按钮换行，摘要转单列，Jobs/Artifacts 表格转带字段名的卡片。页面本身无横向溢出。
- 所有图标按钮有包含包 ID 的 `aria-label` 与 `title`；锁定原因同时以 chip、禁用文案和说明文字呈现，不只依赖颜色。

## 视觉来源

样式直接对照当前项目的 MUI 中性黑白主题与 Package History：

- `frontend/src/theme.ts`：主按钮黑色、危险色 `#ba1a1a`、文本 `#1a1c1e/#43474e`、2px 圆角。
- `frontend/src/components/PackageHistoryDialog.tsx` 与 `PackageHistoryDialog.module.css`：对话框标题/底部操作、列表行、间距与空/加载/错误状态。
- `frontend/src/components/packages/ReleasePackageRow.tsx`、`ReleasePackageDetails.tsx`、`ReleasePackageContents.tsx` 与 `ReleasePackages.module.css`：不可变 chip、详情摘要、Jobs/Artifacts 表格、移动卡片布局。
- `LegacyPackageRow.tsx`：锁定/解锁/下载/删除图标和锁定禁删交互。
- `ConfirmDialog.tsx` 与 `SharePackageDialog.tsx`：MUI 风格确认/分享对话框、危险按钮、在途不可取消语义。

## 浏览器证据

截图保存在 [`screenshots/`](screenshots/)：

- `desktop-list.png`：桌面混合包历史与两种生命周期入口。
- `desktop-list-busy.png`：桌面列表慢写公告、焦点圈与禁用静默控件。
- `desktop-retry-list-success.png`：慢 retry 在途返回列表后，完成仍保留列表并提示新包。
- `desktop-detail-locked.png`：已锁定、部分完成包的详情，下载/Share/retry 仍可用而删除禁用。
- `desktop-detail-contents.png`：桌面来源 Jobs 与实际 artifact 内容清单。
- `desktop-delete-confirm.png`：删除二次确认与影响说明。
- `mobile-list-390.png`：390px 列表和换行操作。
- `mobile-list-busy-390.png`：390px 慢写公告与焦点圈，无横向溢出。
- `mobile-detail-390.png`：390px 详情、按钮和摘要。
- `mobile-contents-390.png`：390px 实际 artifact 内容清单的卡片布局。
- `mobile-delete-390.png`：390px 删除确认。

已使用项目现有 Playwright 1.61.1 驱动真实 Chromium 重跑原有 18 组交互检查：列表/详情 lock/unlock、锁定包下载/Share/retry、原包不变的新包、viewer/editor/admin、慢锁定、写失败保留旧状态、删除 Tab/Shift+Tab 双向焦点圈定、Escape/backdrop 取消、在途防重复与焦点恢复、500、400 锁定竞态、慢/失败读取、慢读取关闭后重开、building/cancelled 状态、Share 键盘，以及真实 390×844 视口下的列表/详情/Share/删除/viewer 溢出检查。R1 返工后这 18 组全部再次通过，全部在 `file://` + `offline=true` 下运行，`pageerror=0`，无 file:// 之外网络请求。

R1 对抗评审新增回归严格执行先失败后修复：完整 R1 集在旧提交 `034f9311a` 上为 8 个缺陷场景失败、1 个未导航 retry 对照通过；列表 slow lock 实测 `active=BODY`、status 为空、行主体与关闭仍可聚焦，详情键盘 busy、retry 鼠标/键盘返回列表的在途焦点也失败。修复后 9 组 R1 回归全部通过，覆盖列表与详情 lock/unlock/download 的慢成功/慢失败、busy 文字公告与同步焦点、禁用静默控件、retry 鼠标/键盘返回列表后的慢成功/慢失败，以及未返回时仍进入新详情；390px 的 busy 与 retry 返回列表也通过。全部 11 张截图已逐张人工查看，无视觉变化的原截图未重拍，新增 busy 与 retry 保留列表 3 张证据。

早期键盘检查还发现 Chromium 在原生 dialog 的末位按钮继续 Tab 时会把焦点落到 `BODY`；原型已增加显式双向焦点圈定，并为在途全禁用状态把焦点移到对话框标题，相关与后续全部检查通过。

## Quality Impact

- 对照真实 API 和现有组件检查角色、包状态、锁定和删除副作用，不虚构 unlock 之外的锁行为。
- 真实浏览器覆盖列表/详情、viewer/editor/admin、锁定/解锁、删除取消/成功/失败/400 竞态、下载、Share、失败项重试新包、慢读写、键盘焦点圈定与恢复；R1 回归在旧 HTML 先失败后修复复绿，并重跑全部既有检查。
- 桌面与 390px 均检查 `document.documentElement.scrollWidth <= clientWidth`，并检查原生 modal 的 Tab / Shift+Tab、Escape/backdrop、在途防重复提交。
- 独立 fresh reviewer 按 API 与现有组件做对抗评审；修正目标问题后仍需 owner 明确确认，才可另开生产实现工作。
