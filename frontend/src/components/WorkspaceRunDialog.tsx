import { RunExpansionDialog } from '../features/runExpansion/RunExpansionDialog'
import { RunDialogMessage } from './RunDialogMessage'
import { useRunExpansionRuntime } from '../features/runExpansion/useRunExpansionRuntime'
import { toErrorMessage } from '../lib/queryError'
import { AddItemsDialog } from './AddItemsDialog'

export function WorkspaceRunDialog({
  open,
  onClose,
  workspaceId,
}: {
  open: boolean
  onClose: () => void
  workspaceId?: string
}) {
  const runtimeQuery = useRunExpansionRuntime(workspaceId, open)
  const runtime = runtimeQuery.data
  if (open && workspaceId && runtimeQuery.isLoading) {
    return (
      <RunDialogMessage
        title="创建运行"
        message="正在读取运行配置…"
        onClose={onClose}
      />
    )
  }
  if (
    open &&
    workspaceId &&
    runtimeQuery.error &&
    (runtimeQuery.error as { status?: unknown }).status !== 404
  ) {
    return (
      <RunDialogMessage
        title="无法读取运行配置"
        message={toErrorMessage(runtimeQuery.error)}
        error
        onClose={onClose}
      />
    )
  }
  if (open && workspaceId && runtime?.run_expansion && runtime.node) {
    return (
      <RunExpansionDialog
        open={open}
        onClose={onClose}
        workspaceId={workspaceId}
        declaration={runtime.run_expansion}
        node={runtime.node}
      />
    )
  }
  return (
    <AddItemsDialog open={open} onClose={onClose} workspaceId={workspaceId} />
  )
}
