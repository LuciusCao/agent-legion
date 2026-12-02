import { useCallback, useState } from 'react'
import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
} from '@mui/material'
import { useQueryClient } from '@tanstack/react-query'
import { createRunAsync } from '../../api'
import type {
  RunExpansionRuntimeNodeResponse,
  WorkflowRunExpansionResponse,
} from '../../api/runExpansionApi'
import type { ConfigSchema } from '../../types'
import { useRunSharedResources } from '../sharedResources/useRunSharedResources'
import { SharedResourceRunConfirmation } from '../sharedResources/SharedResourceRunConfirmation'
import { runBatchKeys } from '../taskCenter/useRunBatches'
import { useTaskCenterStore } from '../../stores/taskCenterStore'
import { toErrorMessage } from '../../lib/queryError'
import { RunExpansionSourcePanel } from './RunExpansionSourcePanel'
import {
  RunExpansionConfigCard,
  type RunConfigState,
} from './RunExpansionConfigCard'
import styles from './RunExpansionDialog.module.css'

export function RunExpansionDialog({
  open,
  onClose,
  workspaceId,
  declaration,
  node,
}: {
  open: boolean
  onClose: () => void
  workspaceId: string
  declaration: WorkflowRunExpansionResponse
  node: RunExpansionRuntimeNodeResponse
}) {
  const queryClient = useQueryClient()
  const showAcceptedNotice = useTaskCenterStore(
    (state) => state.showAcceptedNotice
  )
  const sharedResources = useRunSharedResources(workspaceId, open)
  const [selectedId, setSelectedId] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [configState, setConfigState] = useState<RunConfigState>({
    dirty: false,
    saving: false,
    ready: false,
  })
  const handleSelect = useCallback((materialId: string) => {
    setSelectedId(materialId)
    setError('')
  }, [])
  const handleConfigState = useCallback((state: RunConfigState) => {
    setConfigState(state)
  }, [])

  const submit = async () => {
    if (
      !selectedId ||
      !configState.ready ||
      configState.dirty ||
      configState.saving
    )
      return
    setSubmitting(true)
    setError('')
    try {
      const accepted = await createRunAsync(workspaceId, {
        items: [{ type: 'material', material_id: selectedId }],
      })
      showAcceptedNotice({
        workspaceId,
        itemsTotal: 0,
        runId: accepted.run.id,
        preparing: true,
      })
      await queryClient.invalidateQueries({
        queryKey: runBatchKeys.all(workspaceId),
      })
      onClose()
    } catch (submitError) {
      setError(toErrorMessage(submitError))
    } finally {
      setSubmitting(false)
    }
  }

  const disabled =
    !selectedId ||
    !configState.ready ||
    submitting ||
    configState.dirty ||
    configState.saving ||
    sharedResources.isFetching ||
    sharedResources.isError ||
    sharedResources.hasUnavailable

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!submitting) onClose()
      }}
      fullWidth
      maxWidth="sm"
      scroll="paper"
      disableEscapeKeyDown={submitting}
      PaperProps={{ sx: { width: '100%', m: { xs: 1, sm: 3 } } }}
    >
      <DialogTitle>创建运行</DialogTitle>
      <DialogContent dividers>
        <div className={styles.content}>
          <p className={styles.intro}>
            选择共享包后，系统会先准备条目。预览并确认之前，不会创建目标任务。
          </p>
          <RunExpansionSourcePanel
            workspaceId={workspaceId}
            selectedId={selectedId}
            onSelect={handleSelect}
          />
          <RunExpansionConfigCard
            workspaceId={workspaceId}
            nodeKey={declaration.node}
            label={node.label}
            schema={node.config_schema as ConfigSchema}
            onStateChange={handleConfigState}
          />
          <SharedResourceRunConfirmation state={sharedResources} />
          {error && (
            <p className={styles.error} role="alert">
              创建运行失败：{error}
            </p>
          )}
        </div>
      </DialogContent>
      <DialogActions>
        <Button variant="text" onClick={onClose} disabled={submitting}>
          取消
        </Button>
        <Button
          variant="contained"
          onClick={() => void submit()}
          disabled={disabled}
        >
          {submitting ? '正在受理…' : '创建运行'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
