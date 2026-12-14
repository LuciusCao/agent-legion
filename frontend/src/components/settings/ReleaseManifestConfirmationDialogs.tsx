import { DialogContentText } from '@mui/material'
import type { WorkspaceReleaseManifest } from '../../api/workspaceReleaseManifest'
import { ConfirmDialog } from '../ConfirmDialog'

function ArtifactNames({ names }: { names: string[] }) {
  if (names.length === 0) return <p>清单中没有发布输出。</p>
  return (
    <ul style={{ marginBottom: 0, paddingLeft: 20, overflowWrap: 'anywhere' }}>
      {names.map((name) => (
        <li key={name}>{name}</li>
      ))}
    </ul>
  )
}

export function ReleaseManifestSaveConfirmation({
  open,
  saving,
  names,
  onClose,
  onConfirm,
}: {
  open: boolean
  saving: boolean
  names: string[]
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  return (
    <ConfirmDialog
      open={open}
      title="保存发布清单"
      confirmLabel="保存清单"
      busyLabel="保存中…"
      confirmColor="primary"
      busy={saving}
      onClose={onClose}
      onConfirm={onConfirm}
    >
      <DialogContentText>
        将把当前 {names.length} 个输出完整保存为当前 Workspace
        的发布清单，供之后发布使用；不会改动历史任务产物，也不会发布 Workflow
        或代码。
      </DialogContentText>
      <ArtifactNames names={names} />
    </ConfirmDialog>
  )
}

export function ReleaseManifestConflictDialog({
  conflict,
  onClose,
  onAdopt,
}: {
  conflict: WorkspaceReleaseManifest | null
  onClose: () => void
  onAdopt: () => void
}) {
  return (
    <ConfirmDialog
      open={conflict !== null}
      title="发布清单已被其他修改更新"
      confirmLabel="采用最新清单"
      confirmColor="primary"
      cancelLabel="继续编辑"
      onClose={onClose}
      onConfirm={async () => onAdopt()}
    >
      <DialogContentText>
        已读取最新发布清单（第 {conflict?.revision ?? '—'}{' '}
        版）。采用后会放弃当前未保存编辑，你需要重新修改并再次确认保存。
      </DialogContentText>
      <ArtifactNames names={conflict?.artifact_names ?? []} />
    </ConfirmDialog>
  )
}
