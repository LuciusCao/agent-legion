import { useState } from 'react'
import { api } from '../../../api'
import type { components } from '../../../generated/api'
import { useSettingStore } from '../../../stores/settingStore'
import { useUiStore } from '../../../stores/uiStore'
import type { WorkflowNodeRecord } from '../../../types'
import { WorkflowNodeCodeActions } from './WorkflowNodeCodeActions'
import { WorkflowNodeCodeEditor } from './WorkflowNodeCodeEditor'
import { WorkflowNodeCodePreview } from './WorkflowNodeCodePreview'
import { WorkflowNodeCodeVersions } from './WorkflowNodeCodeVersions'
import inspectorStyles from '../inspector/WorkflowNodeInspector.module.css'
import styles from './WorkflowNodeCodeSection.module.css'
import {
  isConflictError,
  NO_DRAFT_HASH_HINT,
  nodeCodeErrorMessage,
  nodeCodePublishErrorMessage,
} from './nodeCodeErrors'
import { fetchNodeCodeTemplate, nodeCodeUrl } from './workflowNodeCodeLookup'
import { useWorkflowNodeCodeLoader } from './workflowNodeCodeLoader'

type NodeCodeVersionResponse =
  components['schemas']['WorkflowNodeCodeVersionResponse']

export function WorkflowNodeCodeSection(props: {
  node: WorkflowNodeRecord
  readOnly?: boolean
}) {
  const workspaceId = useSettingStore((s) => s.workspaceId)
  // 防御门控（nodeTypeSections 注册表之外的独立保证）：节点代码是
  // code 池专属，非 code 类型一律不渲染——组件被直接渲染时也不得
  // 对 agent/approval 节点发节点代码请求。
  const codeBound = (props.node.node_type ?? 'code') === 'code'

  const [editing, setEditing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [showVersions, setShowVersions] = useState(false)
  const [versionsToken, setVersionsToken] = useState(0)
  const [confirmingReset, setConfirmingReset] = useState(false)

  const url = workspaceId ? nodeCodeUrl(workspaceId, props.node.key) : null
  const { loadState, data, setData, error, setError, reload } =
    useWorkflowNodeCodeLoader(url, codeBound)

  if (!url || !codeBound) return null

  const toast = useUiStore.getState().showToast
  const run = async (
    action: () => Promise<unknown>,
    success: string,
    errorForFn: (err: unknown) => string = nodeCodeErrorMessage,
    reloadOnConflict = false
  ) => {
    setBusy(true)
    setError('')
    try {
      await action()
      toast(success, 'success')
      setEditing(false)
      setConfirmingReset(false)
      setVersionsToken((token) => token + 1)
      reload()
    } catch (err) {
      setError(errorForFn(err))
      if (reloadOnConflict && isConflictError(err)) reload()
    } finally {
      setBusy(false)
    }
  }

  const putDraft = (code: string, changeNote: string | null = null) =>
    api<NodeCodeVersionResponse>(url, {
      method: 'PUT',
      body: JSON.stringify({ code, change_note: changeNote }),
    })
  // #749 修：保存/从模板创建后同步回填草稿 hash——PUT 响应（code_hash）
  // 就是刚写入的草稿身份，发布闭包立即拿到新令牌，消灭「保存→立即发布
  // 拿旧 hash 撞假 409」的窗口（reload 仍后台刷新其余字段）。
  const runSavingDraft = (
    action: () => Promise<NodeCodeVersionResponse>,
    success: string
  ) =>
    run(async () => {
      const saved = await action()
      setData((prev) =>
        prev
          ? {
              ...prev,
              has_draft: true,
              draft_code: saved.code,
              draft_version: saved.version,
              draft_code_hash: saved.code_hash,
            }
          : prev
      )
    }, success)
  const saveDraft = (code: string, changeNote: string) =>
    runSavingDraft(() => putDraft(code, changeNote || null), '草稿已保存')
  const createFromTemplate = () =>
    runSavingDraft(
      async () => putDraft((await fetchNodeCodeTemplate()).code),
      '已从模板创建草稿'
    )
  // #749：发布带 expected_hash（详情读取的 draft_code_hash，或自己保存
  // 草稿时保存响应同步回填的新 hash），服务端在发布事务内 CAS 核对，
  // 不匹配 409 零副作用。无 hash 的口子改由按钮 disabled 封死（见
  // publishDisabled），不走到可点的 reject。
  const publish = () =>
    run(
      () =>
        api(`${url}/publish`, {
          method: 'POST',
          body: JSON.stringify({ expected_hash: data?.draft_code_hash }),
        }),
      '已发布，新执行立即生效',
      nodeCodePublishErrorMessage,
      true
    )
  const rollback = (version: number) =>
    run(
      () =>
        api(`${url}/rollback`, {
          method: 'POST',
          body: JSON.stringify({ version }),
        }),
      `已回滚到 v${version} 的代码（新版本）`
    )
  const resetToBuiltin = () =>
    run(() => api(url, { method: 'DELETE' }), '已回落到内置实现')

  const writable = !props.readOnly
  const isCustom = data?.origin === 'custom'

  return (
    <section className={inspectorStyles.section} aria-label="节点代码">
      <div className={inspectorStyles.sectionTitle}>节点代码</div>
      <div className={styles.path}>
        {isCustom
          ? `自定义 v${data?.version}`
          : data?.origin === 'builtin'
            ? '出厂版本（全局种子）'
            : '无代码版本'}
        {data?.has_draft && <span className={styles.badge}>有未发布草稿</span>}
      </div>
      {props.readOnly && (
        <div className={styles.hint}>
          当前为历史版本查看模式，节点代码不属于 revision。
        </div>
      )}
      {loadState === 'loading' && (
        <div className={styles.hint}>加载代码中...</div>
      )}
      {loadState === 'error' && (
        <div role="alert" className={styles.error}>
          {error}
        </div>
      )}
      {loadState === 'ready' && data && (
        <>
          {editing ? (
            <WorkflowNodeCodeEditor
              // An unpublished draft wins over the effective code, so
              // re-editing never clobbers it blindly.
              nodeKey={props.node.key}
              initialCode={data.draft_code ?? data.code}
              busy={busy}
              maxCodeBytes={data.max_code_bytes}
              onSave={(code, note) => saveDraft(code, note)}
              onCancel={() => setEditing(false)}
            />
          ) : (
            <WorkflowNodeCodePreview nodeKey={props.node.key} data={data} />
          )}
          {error && (
            <div role="alert" className={styles.error}>
              {error}
            </div>
          )}
          {writable && !editing && (
            <WorkflowNodeCodeActions
              nodeKey={props.node.key}
              draftCode={data.draft_code}
              isCustom={isCustom}
              hasBuiltin={data?.origin === 'builtin'}
              hasDraft={data.has_draft}
              busy={busy}
              // #749：有草稿但拿不到 hash（旧后端 GET 不回 draft_code_hash）
              // 时禁用发布并给 tooltip 说明——无 CAS 令牌的发布会退回无
              // 核对语义（对齐 EntityDraftPublishButton 的 null-hash 立场）。
              publishDisabled={Boolean(data.has_draft) && !data.draft_code_hash}
              publishDisabledReason={NO_DRAFT_HASH_HINT}
              confirmingReset={confirmingReset}
              onEdit={() => setEditing(true)}
              onCreateFromTemplate={() => void createFromTemplate()}
              onPublish={publish}
              onToggleVersions={() => setShowVersions((value) => !value)}
              onRequestReset={() => setConfirmingReset(true)}
              onCancelReset={() => setConfirmingReset(false)}
              onConfirmReset={async () => {
                await resetToBuiltin()
                setConfirmingReset(false)
              }}
            />
          )}
          {showVersions && (
            <WorkflowNodeCodeVersions
              key={versionsToken}
              url={`${url}/versions`}
              onRollback={(version) => void rollback(version)}
              disabled={busy || !writable}
            />
          )}
        </>
      )}
    </section>
  )
}
