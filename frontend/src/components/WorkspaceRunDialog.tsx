import { useMemo } from 'react'
import { useActiveWorkflowRevisionQuery } from '../hooks/useActiveWorkflowRevisionQuery'
import { RunExpansionDialog } from '../features/runExpansion/RunExpansionDialog'
import { parseRunExpansionDeclaration } from '../features/runExpansion/runExpansionDefinition'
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
  const revisionQuery = useActiveWorkflowRevisionQuery(workspaceId, open)
  const declaration = useMemo(
    () => parseRunExpansionDeclaration(revisionQuery.data?.definition_yaml),
    [revisionQuery.data]
  )
  if (open && workspaceId && declaration) {
    return (
      <RunExpansionDialog
        open={open}
        onClose={onClose}
        workspaceId={workspaceId}
        declaration={declaration}
      />
    )
  }
  return (
    <AddItemsDialog open={open} onClose={onClose} workspaceId={workspaceId} />
  )
}
