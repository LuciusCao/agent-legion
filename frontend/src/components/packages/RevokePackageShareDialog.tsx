import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  useMediaQuery,
} from '@mui/material'
import {
  confirmPackageShareRevokeOperation,
  createPackageShareRevokeOperation,
  type PackageShareLifecycleOperation,
  type PackageShareTarget,
} from '../../api/packageShares'
import type { ReleasePackage } from '../../api/releasePackages'
import { toErrorMessage } from '../../lib/queryError'
import { useAuthStore } from '../../stores/authStore'
import { packageRevokeAttempt } from './packageRevokeAttempts'
import { shortHash } from './packagePresentation'
import styles from './PackageShareTargets.module.css'

export function RevokePackageShareDialog({
  workspaceId,
  package: pkg,
  target,
  targetName,
  onClose,
  onRevoked,
  onTargetsChanged,
}: {
  workspaceId: string
  package: ReleasePackage
  target: PackageShareTarget
  targetName: string
  onClose: () => void
  onRevoked: (operation: PackageShareLifecycleOperation) => void
  onTargetsChanged: () => void
}) {
  const compact = useMediaQuery('(max-width:600px)')
  const user = useAuthStore((state) => state.user)
  const [operation, setOperation] =
    useState<PackageShareLifecycleOperation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [now, setNow] = useState(0)
  const busyRef = useRef(false)
  const titleRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const status = (error as { status?: unknown } | null)?.status

  const prepare = useCallback(
    async (renew = false) => {
      if (!user || busyRef.current) return
      busyRef.current = true
      setBusy(true)
      setError(null)
      try {
        const attempt = packageRevokeAttempt(
          user.id,
          workspaceId,
          pkg.id,
          target.target_workspace_id,
          target.generation,
          renew
        )
        const response = await createPackageShareRevokeOperation(
          workspaceId,
          target.source_package_id,
          target.target_workspace_id,
          {
            expectedGeneration: target.generation,
            idempotencyKey: attempt.idempotencyKey,
            ttlSeconds: 300,
          }
        )
        setOperation(response.operation)
        setNow(Date.now())
        if (response.operation.status === 'confirmed') {
          onRevoked(response.operation)
        }
      } catch (prepareError) {
        setError(prepareError)
        if ((prepareError as { status?: unknown } | null)?.status === 409) {
          onTargetsChanged()
        }
      } finally {
        busyRef.current = false
        setBusy(false)
      }
    },
    [
      onRevoked,
      onTargetsChanged,
      pkg.id,
      target.generation,
      target.source_package_id,
      target.target_workspace_id,
      user,
      workspaceId,
    ]
  )

  useEffect(() => {
    const timer = window.setTimeout(() => void prepare(), 0)
    return () => window.clearTimeout(timer)
  }, [prepare])

  useEffect(() => {
    if (!operation || operation.status !== 'pending') return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [operation])

  useLayoutEffect(() => {
    if (busy) titleRef.current?.focus()
    else if (operation || error) closeRef.current?.focus()
  }, [busy, error, operation])

  const confirm = async () => {
    if (!user || !operation || busyRef.current || expired) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    try {
      const attempt = packageRevokeAttempt(
        user.id,
        workspaceId,
        pkg.id,
        target.target_workspace_id,
        target.generation
      )
      const response = await confirmPackageShareRevokeOperation(
        workspaceId,
        target.source_package_id,
        operation,
        attempt.confirmationKey
      )
      setOperation(response.operation)
      if (response.operation.status === 'confirmed')
        onRevoked(response.operation)
    } catch (confirmError) {
      setError(confirmError)
      if ((confirmError as { status?: unknown } | null)?.status === 409) {
        onTargetsChanged()
      }
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const expired = Boolean(
    operation &&
    (operation.status === 'expired' || Date.parse(operation.expires_at) <= now)
  )
  const remaining = operation
    ? Math.max(0, Math.ceil((Date.parse(operation.expires_at) - now) / 1000))
    : 0
  const remainingLabel = `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, '0')}`

  return (
    <Dialog
      open
      onClose={() => {
        if (!busy) onClose()
      }}
      fullWidth
      maxWidth="sm"
      fullScreen={compact}
      disableEscapeKeyDown={busy}
      aria-labelledby="revoke-package-share-title"
    >
      <DialogTitle id="revoke-package-share-title" ref={titleRef} tabIndex={-1}>
        确认撤回分享
      </DialogTitle>
      <DialogContent className={styles.confirmContent}>
        {error !== null && (
          <Alert severity={status === 409 ? 'warning' : 'error'}>
            {status === 403
              ? '来源编辑权限已撤销或当前会话不可写；未执行撤回。'
              : status === 409
                ? `目标代次或操作状态已变化：${toErrorMessage(error)}。未自动重试，请读取最新状态。`
                : `撤回请求失败：${toErrorMessage(error)}。可用原请求键恢复，不会产生第二次撤回。`}
          </Alert>
        )}
        {expired && (
          <Alert severity="warning">
            确认已过期，未执行任何写操作。请读取最新目标并新建确认。
          </Alert>
        )}
        <div className={styles.identity}>
          <strong>{pkg.name || '未命名'}</strong>
          <span>
            发布包 #{target.source_package_id} → {targetName}
          </span>
          <span className={styles.targetMeta}>
            {target.target_workspace_id} · Share {target.latest_share_id ?? '—'}{' '}
            · generation {target.generation}
          </span>
        </div>
        <div className={styles.confirmColumns}>
          <section className={styles.confirmImpact} aria-label="撤回影响">
            <p className={styles.warning}>
              <strong>撤回后，目标不能再创建新的输入引用或新 Job。</strong>
            </p>
            <p>
              既有历史 Job 的精确 generation、输入 Hash、Replay 与 lineage
              保持不变。 不会删除目标已接收材料，也不会删除源包；立即物理释放为
              0 B。
            </p>
            <dl className={styles.metrics}>
              <div>
                <dt>当前授权代次</dt>
                <dd>{target.generation}</dd>
              </div>
              <div>
                <dt>目标材料</dt>
                <dd>保留</dd>
              </div>
              <div>
                <dt>立即物理释放</dt>
                <dd>0 B</dd>
              </div>
            </dl>
          </section>
          <aside
            className={styles.confirmProtection}
            aria-label="操作保护与审计"
          >
            <div className={styles.protection}>
              <h5>操作保护与审计详情</h5>
              <dl>
                <dt>登录要求</dt>
                <dd>完整登录会话 + CSRF；Studio scoped token 不可提交</dd>
                <dt>Expected generation</dt>
                <dd>{target.generation}（服务端提交时重新校验）</dd>
                <dt>Payload hash</dt>
                <dd>
                  <code>
                    {operation
                      ? shortHash(operation.payload_hash)
                      : '正在读取…'}
                  </code>
                </dd>
                <dt>确认有效期</dt>
                <dd>
                  {operation
                    ? expired
                      ? '已过期'
                      : `${remainingLabel}（5 分钟 TTL）`
                    : '正在创建…'}
                </dd>
                <dt>幂等恢复</dt>
                <dd>同一请求键返回原回执；重复点击只提交一次</dd>
              </dl>
            </div>
          </aside>
        </div>
        {busy && <p role="status">正在创建或确认撤回操作；请勿重复提交…</p>}
      </DialogContent>
      <DialogActions>
        <Button
          ref={closeRef}
          onClick={onClose}
          disabled={busy}
          autoFocus={!busy}
        >
          关闭
        </Button>
        {status === 409 && (
          <Button onClick={onTargetsChanged} disabled={busy}>
            读取最新目标
          </Button>
        )}
        {expired ? (
          <Button
            variant="contained"
            onClick={() => void prepare(true)}
            disabled={busy}
          >
            新建确认
          </Button>
        ) : !operation && error !== null ? (
          <Button
            variant="contained"
            onClick={() => void prepare()}
            disabled={busy || status === 403}
          >
            重试创建
          </Button>
        ) : (
          <Button
            variant="contained"
            color="error"
            onClick={() => void confirm()}
            disabled={
              busy ||
              !operation ||
              operation.status !== 'pending' ||
              status === 403 ||
              status === 409
            }
          >
            {busy
              ? '正在处理…'
              : error !== null
                ? '恢复并继续确认'
                : '撤回分享'}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  )
}
