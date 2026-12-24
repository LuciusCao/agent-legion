import { useRef, useState } from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  TextField,
  useMediaQuery,
} from '@mui/material'
import { isJobBatchAccepted } from '../../api/jobBatchOperationsApi'
import type { JobActionBarProps } from '../job/JobActionBar'
import { toErrorMessage } from '../../lib/queryError'
import { PackageIdCopyButton } from './PackageIdCopyButton'
import {
  packageNameError,
  packageNameForCreation,
  PACKAGE_NAME_MAX_CODE_POINTS,
} from './packageName'
import styles from './PackageIdentity.module.css'

type Receipt = {
  packageId: number | null
  operationId: string | null
  accepted: boolean
  name: string | undefined
}

export function CreateReleasePackageDialog({
  open,
  count,
  onPackage,
  onClose,
  onOpenHistory,
}: {
  open: boolean
  count: number
  onPackage: JobActionBarProps['onPackage']
  onClose: () => void
  onOpenHistory: () => void
}) {
  const compact = useMediaQuery('(max-width:600px)')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [receipt, setReceipt] = useState<Receipt | null>(null)
  const busyRef = useRef(false)

  const validationError = packageNameError(name)
  const submit = async () => {
    if (busyRef.current || validationError) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    try {
      const result = await onPackage(name)
      if (!result) throw new Error('创建请求未返回发布包回执，请刷新包历史核实')
      const accepted = isJobBatchAccepted(result)
      const packageId = accepted
        ? (result.operation.package_id ?? null)
        : (result.package_id ?? null)
      setReceipt({
        packageId,
        operationId: accepted ? result.operation.id : null,
        accepted,
        name: packageNameForCreation(name),
      })
    } catch (submitError) {
      setError(submitError)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!busy) onClose()
      }}
      fullWidth
      maxWidth="sm"
      fullScreen={compact}
      disableEscapeKeyDown={busy}
      aria-labelledby="create-release-package-title"
    >
      <DialogTitle id="create-release-package-title" tabIndex={-1}>
        {receipt
          ? receipt.accepted
            ? '发布包创建已受理'
            : '发布包已创建'
          : '批量打包'}
      </DialogTitle>
      <DialogContent>
        {receipt ? (
          <div className={styles.receipt}>
            <div className={styles.receiptHeading}>
              <div>
                <h3 tabIndex={-1}>
                  {receipt.packageId !== null
                    ? `发布包 #${receipt.packageId}`
                    : '发布包编号等待回读'}
                </h3>
                <p>
                  {receipt.name === undefined
                    ? '名称由服务端默认规则生成。'
                    : receipt.name === ''
                      ? '已按显式空白创建未命名发布包。'
                      : `批次名：${receipt.name}`}
                </p>
              </div>
              {receipt.packageId !== null && (
                <PackageIdCopyButton packageId={receipt.packageId} />
              )}
            </div>
            <Alert
              severity={receipt.packageId === null ? 'warning' : 'success'}
            >
              {receipt.accepted
                ? `后台正在构建，打包完成不会自动下载。${
                    receipt.operationId
                      ? `操作编号：${receipt.operationId}`
                      : ''
                  }`
                : '打包完成不会自动下载，可在包历史中查看、检索和管理。'}
            </Alert>
            <p>同名发布包不会合并；请使用稳定编号复制与精确检索。</p>
          </div>
        ) : (
          <form
            id="create-release-package-form"
            onSubmit={(event) => {
              event.preventDefault()
              void submit()
            }}
          >
            <p>
              将为已选择的 <strong>{count} 个 Jobs</strong> 创建 1
              个不可变发布包。编号由服务端分配，生成后稳定不变。
            </p>
            <TextField
              label="批次名（可选）"
              value={name}
              onChange={(event) => setName(event.target.value)}
              error={Boolean(validationError)}
              helperText={
                validationError ??
                '留空使用服务端默认名；仅输入空白会创建未命名包。重名不会合并或覆盖。'
              }
              fullWidth
              margin="normal"
              autoFocus
              disabled={busy}
              inputProps={{
                'aria-label': '批次名（可选）',
                'aria-describedby': 'create-package-name-count',
              }}
            />
            <div id="create-package-name-count" className={styles.nameCount}>
              {Array.from(name).length} / {PACKAGE_NAME_MAX_CODE_POINTS}
            </div>
            {error !== null && (
              <Alert severity="error" role="alert">
                创建发布包失败：{toErrorMessage(error)}
                。相同名称与选择重试会复用请求键；改名后使用新请求键。
              </Alert>
            )}
            {busy && (
              <p role="status">正在创建发布包并等待服务端回执；请勿重复提交…</p>
            )}
          </form>
        )}
      </DialogContent>
      <DialogActions>
        {receipt ? (
          <>
            <Button onClick={onClose}>关闭</Button>
            <Button variant="contained" onClick={onOpenHistory}>
              查看包历史
            </Button>
          </>
        ) : (
          <>
            <Button onClick={onClose} disabled={busy}>
              取消
            </Button>
            <Button
              type="submit"
              form="create-release-package-form"
              variant="contained"
              disabled={busy || Boolean(validationError)}
            >
              {busy ? '正在创建…' : '创建发布包'}
            </Button>
          </>
        )}
      </DialogActions>
    </Dialog>
  )
}
