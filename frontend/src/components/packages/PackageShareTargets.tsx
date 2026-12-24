import { useCallback, useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Chip } from '@mui/material'
import {
  fetchPackageShareTargets,
  type PackageShareLifecycleOperation,
} from '../../api/packageShares'
import type { ReleasePackage } from '../../api/releasePackages'
import { useWorkspaces } from '../../hooks/useWorkspaces'
import { formatRelativeTime } from '../../lib/formatters'
import { toErrorMessage } from '../../lib/queryError'
import { shareStatusLabel, shortHash } from './packagePresentation'
import { RevokePackageShareDialog } from './RevokePackageShareDialog'
import styles from './ReleasePackages.module.css'
import targetStyles from './PackageShareTargets.module.css'

export function PackageShareTargets({
  workspaceId,
  package: pkg,
  canEdit,
}: {
  workspaceId: string
  package: ReleasePackage
  canEdit: boolean
}) {
  const workspaces = useWorkspaces()
  const [revokeTargetId, setRevokeTargetId] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const noticeRef = useRef<HTMLDivElement>(null)
  const targetsQuery = useQuery({
    queryKey: ['package-share-targets', workspaceId, pkg.id],
    queryFn: ({ signal }) =>
      fetchPackageShareTargets(workspaceId, pkg.id, signal),
  })
  const refetchTargets = targetsQuery.refetch
  const targets = targetsQuery.data?.targets ?? []
  const revokeTarget = targets.find(
    (target) => target.target_workspace_id === revokeTargetId
  )
  const refreshTargets = useCallback(() => {
    void refetchTargets()
  }, [refetchTargets])
  const completeRevoke = useCallback(
    (operation: PackageShareLifecycleOperation) => {
      setRevokeTargetId(null)
      setNotice(
        `已撤回该目标的后续使用授权（generation ${operation.result?.generation ?? '已更新'}）；历史 Replay 与 lineage 保持不变。`
      )
      void refetchTargets()
    },
    [refetchTargets]
  )
  useEffect(() => {
    if (notice) noticeRef.current?.focus()
  }, [notice])

  const targetName = (targetId: string) =>
    workspaces.data?.find((workspace) => workspace.id === targetId)?.name ??
    targetId

  return (
    <section aria-labelledby="package-share-targets-heading">
      <div className={targetStyles.sectionHeading}>
        <div>
          <h4 id="package-share-targets-heading">共享目标</h4>
          <p className={styles.muted}>
            按目标管理后续使用权；撤回不改写历史 Share、run pins 或接收材料。
          </p>
        </div>
        <Button
          size="small"
          onClick={() => void targetsQuery.refetch()}
          disabled={targetsQuery.isFetching}
        >
          {targetsQuery.isFetching ? '正在刷新…' : '刷新目标'}
        </Button>
      </div>
      {notice && (
        <Alert severity="success" ref={noticeRef} tabIndex={-1}>
          {notice}
        </Alert>
      )}
      {targetsQuery.isLoading ? (
        <p role="status" className={styles.status}>
          正在读取共享目标与授权代次…
        </p>
      ) : targetsQuery.error ? (
        <Alert
          severity="error"
          action={
            <Button color="inherit" onClick={() => void targetsQuery.refetch()}>
              重试
            </Button>
          }
        >
          共享目标读取失败：{toErrorMessage(targetsQuery.error)}
        </Alert>
      ) : targets.length === 0 ? (
        <p className={styles.muted}>尚未分享到其他 Workspace。</p>
      ) : (
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>目标 Workspace</th>
                <th>Share / generation</th>
                <th>包 Hash</th>
                <th>授权状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {targets.map((target) => (
                <tr key={target.target_workspace_id}>
                  <td data-label="目标 Workspace">
                    <strong className={targetStyles.targetName}>
                      {targetName(target.target_workspace_id)}
                    </strong>
                    <div className={targetStyles.targetMeta}>
                      {target.target_workspace_id}
                    </div>
                  </td>
                  <td data-label="Share / generation">
                    {target.latest_share_id ?? '—'}
                    <div className={targetStyles.targetMeta}>
                      generation {target.generation}
                      {target.latest_share_generation !== null &&
                      target.latest_share_generation !== undefined
                        ? ` · 最新 Share 代次 ${target.latest_share_generation}`
                        : ''}
                    </div>
                    {target.latest_share_status && (
                      <div className={targetStyles.targetMeta}>
                        最新 Share：
                        {shareStatusLabel(target.latest_share_status)}
                      </div>
                    )}
                  </td>
                  <td data-label="包 Hash">
                    <code title={target.package_manifest_hash}>
                      {shortHash(target.package_manifest_hash)}
                    </code>
                  </td>
                  <td data-label="授权状态">
                    <Chip
                      size="small"
                      variant="outlined"
                      label={target.status === 'active' ? '可接收' : '已撤回'}
                    />
                    <div className={targetStyles.targetMeta}>
                      {target.status === 'revoked' && target.revoked_at
                        ? `${formatRelativeTime(target.revoked_at)}撤回`
                        : target.latest_available
                          ? '最新 Share 可用'
                          : '授权记录'}
                    </div>
                  </td>
                  <td data-label="操作">
                    {canEdit && target.status === 'active' ? (
                      <Button
                        size="small"
                        className={targetStyles.revokeButton}
                        variant="outlined"
                        color="error"
                        onClick={() =>
                          setRevokeTargetId(target.target_workspace_id)
                        }
                      >
                        撤回
                      </Button>
                    ) : (
                      <span className={targetStyles.targetMeta}>
                        {target.status === 'revoked'
                          ? '历史授权保持不变'
                          : '只读'}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {revokeTarget && (
        <RevokePackageShareDialog
          workspaceId={workspaceId}
          package={pkg}
          target={revokeTarget}
          targetName={targetName(revokeTarget.target_workspace_id)}
          onClose={() => setRevokeTargetId(null)}
          onRevoked={completeRevoke}
          onTargetsChanged={refreshTargets}
        />
      )}
    </section>
  )
}
