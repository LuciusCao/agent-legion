import { Alert, Button } from '@mui/material'
import type { usePackageCreationReceipt } from './packageCreationReceipt'
import { clearPackageCreationReceipt } from './packageCreationReceipt'
import { PackageIdCopyButton } from './PackageIdCopyButton'
import {
  releasePackageActionId,
  type PackageOpenOrigin,
} from './releasePackageLifecycle'
import styles from './PackageIdentity.module.css'

export function PackageCreationReceiptNotice({
  receipt,
  onOpenPackage,
}: {
  receipt: NonNullable<ReturnType<typeof usePackageCreationReceipt>>
  onOpenPackage: (id: number, origin?: PackageOpenOrigin) => void
}) {
  return (
    <Alert
      severity={receipt.packageId === null ? 'warning' : 'success'}
      sx={{ mb: 2 }}
    >
      <div className={styles.receipt}>
        <div className={styles.receiptHeading}>
          <div>
            <strong>
              {receipt.packageId !== null
                ? `发布包 #${receipt.packageId} ${receipt.accepted ? '创建已受理' : '已创建'}`
                : '创建已受理，编号等待回读'}
            </strong>
            <div>
              {receipt.name === undefined
                ? '名称由服务端默认规则生成。'
                : receipt.name === ''
                  ? '已按显式空白创建未命名发布包。'
                  : `批次名：${receipt.name}`}
            </div>
          </div>
          {receipt.packageId !== null && (
            <PackageIdCopyButton packageId={receipt.packageId} />
          )}
        </div>
        <span>
          打包完成不会自动下载。
          {receipt.operationId ? `操作编号：${receipt.operationId}。` : ''}
          同名不合并，请使用稳定编号检索。
        </span>
        <div className={styles.receiptActions}>
          {receipt.packageId !== null && (
            <Button
              id={releasePackageActionId('receipt', 'open', receipt.packageId)}
              size="small"
              onClick={() => onOpenPackage(receipt.packageId!, 'receipt')}
            >
              查看发布包 #{receipt.packageId}
            </Button>
          )}
          <Button
            size="small"
            color="inherit"
            onClick={clearPackageCreationReceipt}
          >
            关闭回执
          </Button>
        </div>
      </div>
    </Alert>
  )
}
