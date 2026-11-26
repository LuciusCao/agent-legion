import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
} from '@mui/material'
import {
  releaseManifestConflict,
  updateWorkspaceReleaseManifest,
  type WorkspaceReleaseManifest,
} from '../../api/workspaceReleaseManifest'
import type { WorkflowDefinitionRecord } from '../../types'
import { extraQueryKeys } from '../../lib/queryKeysExtra'
import { toErrorMessage } from '../../lib/queryError'
import { useUiStore } from '../../stores/uiStore'
import { MaterialIcon } from '../MaterialIcon'
import { ReleaseManifestAddDialog } from './ReleaseManifestAddDialog'
import {
  groupReleaseManifestArtifacts,
  normalizeArtifactNames,
  sameArtifactNames,
} from './releaseManifestModel'
import styles from './ReleaseManifestSection.module.css'

interface Props {
  workspaceId: string
  manifest: WorkspaceReleaseManifest
  workflowDefinition: WorkflowDefinitionRecord | null
  readOnly: boolean
  isFetching: boolean
  onRefresh: () => void
}

export function ReleaseManifestEditor({
  workspaceId,
  manifest,
  workflowDefinition,
  readOnly,
  isFetching,
  onRefresh,
}: Props) {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<{
    base: WorkspaceReleaseManifest
    names: string[]
  } | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [addOpen, setAddOpen] = useState(false)
  const [conflict, setConflict] = useState<WorkspaceReleaseManifest | null>(
    null
  )
  const activeDraft =
    draft && !sameArtifactNames(draft.names, draft.base.artifact_names)
      ? draft
      : null
  const savedManifest = activeDraft?.base ?? manifest
  const draftNames = normalizeArtifactNames(
    activeDraft?.names ?? manifest.artifact_names
  )
  const isDirty = activeDraft !== null
  const refreshNote =
    isDirty && manifest.revision !== savedManifest.revision
      ? `已获取 revision ${manifest.revision}；未保存编辑仍基于 revision ${savedManifest.revision}，保存时会再次检查冲突。`
      : ''

  const nodes = workflowDefinition?.nodes ?? []
  const groups = groupReleaseManifestArtifacts(nodes, draftNames)

  function removeArtifact(name: string) {
    setDraft({
      base: savedManifest,
      names: draftNames.filter((item) => item !== name),
    })
    setError('')
  }

  function addArtifacts(names: string[]) {
    setDraft({
      base: savedManifest,
      names: normalizeArtifactNames([...draftNames, ...names]),
    })
    setAddOpen(false)
    setError('')
  }

  async function handleSave() {
    if (readOnly || !isDirty || saving || isFetching) return
    const payload = {
      artifact_names: normalizeArtifactNames(draftNames),
      expected_revision: savedManifest.revision,
    }
    const queryKey = extraQueryKeys.workspaceReleaseManifest(workspaceId)
    setSaving(true)
    setError('')
    try {
      await queryClient.cancelQueries({ queryKey })
      const result = await updateWorkspaceReleaseManifest(workspaceId, payload)
      queryClient.setQueryData(queryKey, result)
      setDraft(null)
      setConflict(null)
      useUiStore.getState().showToast('发布清单已保存', 'success')
    } catch (cause) {
      const current = releaseManifestConflict(cause)
      if (current) setConflict(current)
      else setError(toErrorMessage(cause))
    } finally {
      setSaving(false)
    }
  }

  function adoptConflict() {
    if (!conflict) return
    queryClient.setQueryData(
      extraQueryKeys.workspaceReleaseManifest(workspaceId),
      conflict
    )
    setDraft(null)
    setConflict(null)
    setError('')
  }

  return (
    <>
      <div className={styles.toolbar}>
        <div className={styles.summary}>
          <span className={styles.chip}>revision {savedManifest.revision}</span>
          <span className={styles.chip}>{draftNames.length} 个发布输出</span>
          {isDirty && !readOnly && (
            <span className={`${styles.chip} ${styles.dirtyChip}`}>未保存</span>
          )}
        </div>
        <div className={styles.actions}>
          <Button
            size="small"
            variant="text"
            startIcon={<MaterialIcon name="restart_alt" />}
            disabled={isFetching || saving}
            onClick={onRefresh}
          >
            {isFetching ? '正在刷新…' : '刷新'}
          </Button>
          {!readOnly && (
            <Button
              size="small"
              variant="outlined"
              startIcon={<MaterialIcon name="add" />}
              disabled={saving}
              onClick={() => setAddOpen(true)}
            >
              新增发布输出
            </Button>
          )}
        </div>
      </div>

      {isFetching && (
        <p className={styles.status} role="status">
          正在重新获取清单，当前内容与编辑保持不变…
        </p>
      )}
      {refreshNote && (
        <p className={styles.status} role="status">
          {refreshNote}
        </p>
      )}
      {error && <Alert severity="error">{error}</Alert>}

      {draftNames.length === 0 ? (
        <div className={styles.empty} data-testid="release-manifest-empty">
          <MaterialIcon name="inventory_2" sx={{ fontSize: 32 }} />
          <h3>发布清单为空</h3>
          <p>零个发布输出也是有效清单；可新增一个或多个 artifacts。</p>
          {!readOnly && (
            <Button
              size="small"
              variant="outlined"
              startIcon={<MaterialIcon name="add" />}
              disabled={saving}
              onClick={() => setAddOpen(true)}
            >
              新增发布输出
            </Button>
          )}
        </div>
      ) : (
        <div className={styles.groups}>
          {groups.map((group) => (
            <section key={group.key} className={styles.group}>
              <div className={styles.groupTitle}>
                <MaterialIcon name="account_tree" sx={{ fontSize: 18 }} />
                <strong>{group.label}</strong>
                {group.nodeKey && <code>{group.nodeKey}</code>}
                <span className={styles.chip}>
                  {group.artifactNames.length} 个 artifacts
                </span>
              </div>
              <ul className={styles.artifactList}>
                {group.artifactNames.map((name) => (
                  <li
                    key={name}
                    className={styles.artifactRow}
                    data-testid={`release-manifest-artifact-${name}`}
                  >
                    <div className={styles.artifactName}>
                      <MaterialIcon name="description" sx={{ fontSize: 20 }} />
                      <code>{name}</code>
                    </div>
                    {!readOnly && (
                      <IconButton
                        size="small"
                        aria-label={`从发布清单删除 ${name}`}
                        title="从清单删除"
                        disabled={saving}
                        onClick={() => removeArtifact(name)}
                      >
                        <MaterialIcon name="delete" sx={{ fontSize: 20 }} />
                      </IconButton>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}

      <div className={styles.footer}>
        <span className={styles.footerSummary}>
          {draftNames.length === 0
            ? isDirty
              ? '将保存空清单'
              : '当前为空清单'
            : `共 ${draftNames.length} 个发布输出`}
        </span>
        <div className={styles.actions}>
          {!readOnly && draftNames.length > 0 && (
            <Button
              size="small"
              variant="text"
              color="error"
              startIcon={<MaterialIcon name="delete" />}
              disabled={saving}
              onClick={() => {
                setDraft({ base: savedManifest, names: [] })
                setError('')
              }}
            >
              清空
            </Button>
          )}
          {!readOnly && (
            <Button
              size="small"
              variant="contained"
              startIcon={<MaterialIcon name="save" />}
              disabled={!isDirty || saving || isFetching}
              onClick={() => void handleSave()}
            >
              {saving ? '保存中…' : '保存发布清单'}
            </Button>
          )}
        </div>
      </div>

      {addOpen && !readOnly && (
        <ReleaseManifestAddDialog
          nodes={nodes}
          existingNames={draftNames}
          onClose={() => setAddOpen(false)}
          onAdd={addArtifacts}
        />
      )}

      <Dialog
        open={conflict !== null}
        onClose={() => setConflict(null)}
        aria-labelledby="release-manifest-conflict-title"
      >
        <DialogTitle id="release-manifest-conflict-title">
          发布清单已被其他修改更新
        </DialogTitle>
        <DialogContent>
          保存期间清单更新到 revision {conflict?.revision}。为避免覆盖其他修改，
          请刷新后基于最新内容重试；刷新将丢弃当前未保存的编辑。
        </DialogContent>
        <DialogActions>
          <Button variant="text" onClick={() => setConflict(null)}>
            继续编辑
          </Button>
          <Button variant="contained" onClick={adoptConflict}>
            刷新最新清单
          </Button>
        </DialogActions>
      </Dialog>
    </>
  )
}
