import { useState } from 'react'
import type { PackageShare } from '../../api/packageShares'
import type { PackageHistoryEntry } from './packageHistoryTypes'
import { SharePackageDialog, shareSessionKey } from './SharePackageDialog'

export function PackageShareDialogHost({
  workspaceId,
  packageId,
  entries,
  onClose,
}: {
  workspaceId: string
  packageId: number | null
  entries: PackageHistoryEntry[]
  onClose: () => void
}) {
  const [receipts, setReceipts] = useState<Record<string, PackageShare>>({})
  const pkg = entries.find((entry) => entry.detail?.id === packageId)?.detail
  if (pkg?.kind !== 'immutable') return null
  return (
    <SharePackageDialog
      workspaceId={workspaceId}
      package={pkg}
      receipts={receipts}
      onReceipt={(targetWorkspaceId, share) =>
        setReceipts((current) => ({
          ...current,
          [shareSessionKey(pkg.id, targetWorkspaceId)]: share,
        }))
      }
      onClose={onClose}
    />
  )
}
