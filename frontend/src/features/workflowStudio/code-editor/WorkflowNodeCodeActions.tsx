import { Button } from '@mui/material'
import { DestructiveActionConfirmation } from '../../../components/DestructiveActionConfirmation'
import { NodeCodePublishControl } from './NodeCodePublishControl'
import styles from './WorkflowNodeCodeSection.module.css'

// Action row for the node code card: fork (builtin) or edit/publish/reset
// (custom), plus「从模板新建」(no custom draft yet) and the version-history
// toggle. A pathless node with a draft gets a plain 编辑 entry. Publishing and
// reset use the shared confirmation dialogs.
export function WorkflowNodeCodeActions(props: {
  nodeKey: string
  draftCode?: string | null
  isCustom: boolean
  hasBuiltin: boolean
  hasDraft: boolean
  busy: boolean
  // #749：有草稿但缺 CAS 令牌（draft_code_hash，旧后端不回）时禁用发布，
  // 禁用原因由 title 提示（title 挂在外层 span：禁用按钮不触发自身 hover）。
  publishDisabled?: boolean
  publishDisabledReason?: string
  confirmingReset: boolean
  onEdit: () => void
  onCreateFromTemplate: () => void
  onPublish: () => Promise<void>
  onToggleVersions: () => void
  onRequestReset: () => void
  onCancelReset: () => void
  onConfirmReset: () => Promise<void>
}) {
  return (
    <div className={styles.actions}>
      {(props.isCustom || props.hasBuiltin || props.hasDraft) && (
        <Button
          variant="outlined"
          size="small"
          onClick={props.onEdit}
          disabled={props.busy}
        >
          {props.isCustom || !props.hasBuiltin ? '编辑' : 'fork 为自定义节点'}
        </Button>
      )}
      {!props.isCustom && !props.hasDraft && (
        <Button
          variant="outlined"
          size="small"
          onClick={props.onCreateFromTemplate}
          disabled={props.busy}
        >
          从模板新建
        </Button>
      )}
      {props.hasDraft && (
        <NodeCodePublishControl
          nodeKey={props.nodeKey}
          codePreview={props.draftCode}
          busy={props.busy}
          disabled={props.publishDisabled}
          disabledReason={props.publishDisabledReason}
          onPublish={props.onPublish}
        />
      )}
      <Button
        variant="text"
        size="small"
        onClick={props.onToggleVersions}
        disabled={props.busy}
      >
        版本历史
      </Button>
      {props.isCustom && (
        <Button
          variant="text"
          size="small"
          color="error"
          onClick={props.onRequestReset}
          disabled={props.busy}
        >
          回落内置
        </Button>
      )}
      <DestructiveActionConfirmation
        open={props.confirmingReset}
        title="恢复内置节点代码"
        description={`将停用「${props.nodeKey}」的当前自定义实现并恢复内置实现；未发布草稿会被丢弃，历史版本保留。`}
        acknowledgement="我确认丢弃当前未发布代码，并恢复内置实现。"
        confirmLabel="回落内置"
        busy={props.busy}
        onClose={props.onCancelReset}
        onConfirm={props.onConfirmReset}
      />
    </div>
  )
}
