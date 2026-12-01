import { useQuery } from '@tanstack/react-query'
import { Alert, Button } from '@mui/material'
import {
  fetchWorkspaceDag,
  fetchWorkspaceReleaseManifest,
} from '../../api/workspaceReleaseManifest'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import { extraQueryKeys } from '../../lib/queryKeysExtra'
import { toErrorMessage } from '../../lib/queryError'
import type { WorkflowDefinitionRecord } from '../../types'
import pageStyles from '../../pages/SettingsPage.module.css'
import { ReleaseManifestEditor } from './ReleaseManifestEditor'
import { releaseManifestNodes } from './releaseManifestDag'
import styles from './ReleaseManifestSection.module.css'

interface Props {
  workspaceId: string
  workflowDefinition: WorkflowDefinitionRecord | null
}

export function ReleaseManifestSection({
  workspaceId,
  workflowDefinition,
}: Props) {
  const access = useWorkspaceAccess(workspaceId)
  const dagQuery = useQuery({
    queryKey: extraQueryKeys.workspaceReleaseManifestDag(workspaceId),
    queryFn: ({ signal }) => fetchWorkspaceDag(workspaceId, signal),
    enabled: workflowDefinition === null,
  })
  const nodes = workflowDefinition?.nodes ?? releaseManifestNodes(dagQuery.data)
  const manifestQuery = useQuery({
    queryKey: extraQueryKeys.workspaceReleaseManifest(workspaceId),
    queryFn: ({ signal }) => fetchWorkspaceReleaseManifest(workspaceId, signal),
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const manifest = manifestQuery.data
  const readOnly = !access.canEdit
  const permissionPending = !access.isAdmin && access.isLoading

  return (
    <section id="release-manifest" className={pageStyles.section}>
      <h2 className={pageStyles.sectionTitle}>发布清单</h2>
      <hr className={pageStyles.sectionDivider} />
      <p className={styles.hint}>
        声明此 Workspace 发布的通用
        artifacts；保存全量清单后才生效，不会修改已有任务产物。
      </p>

      {permissionPending && (
        <p className={styles.status} role="status">
          正在确认编辑权限…
        </p>
      )}
      {!access.isAdmin && access.error && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          无法确认编辑权限，当前仅可查看。{toErrorMessage(access.error)}
        </Alert>
      )}
      {readOnly && !permissionPending && !access.error && (
        <p
          className={styles.permission}
          data-testid="release-manifest-readonly"
        >
          {access.isViewer
            ? '当前账号为只读成员，可查看和刷新清单，但不能编辑。'
            : '当前账号没有发布清单编辑权限。'}
        </p>
      )}
      {manifestQuery.isLoading ? (
        <p className={styles.status} role="status">
          正在加载发布清单…
        </p>
      ) : manifestQuery.error && !manifest ? (
        <Alert
          severity="error"
          action={
            <Button
              color="inherit"
              size="small"
              onClick={() => void manifestQuery.refetch()}
            >
              重试
            </Button>
          }
        >
          发布清单加载失败：{toErrorMessage(manifestQuery.error)}
        </Alert>
      ) : manifest ? (
        <>
          {manifestQuery.error && (
            <Alert severity="error" sx={{ mb: 2 }}>
              刷新失败：{toErrorMessage(manifestQuery.error)}
            </Alert>
          )}
          <ReleaseManifestEditor
            key={workspaceId}
            workspaceId={workspaceId}
            manifest={manifest}
            nodes={nodes}
            readOnly={readOnly}
            isFetching={manifestQuery.isFetching}
            onRefresh={() => void manifestQuery.refetch()}
          />
        </>
      ) : null}
    </section>
  )
}
