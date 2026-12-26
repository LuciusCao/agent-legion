import { usePackageCreationReceipt } from './packageCreationReceipt'
import { PackageCreationReceiptNotice } from './PackageCreationReceiptNotice'
import type { PackageOpenOrigin } from './releasePackageLifecycle'

export function PackageHistoryCreationReceipt({
  workspaceId,
  onOpenPackage,
}: {
  workspaceId: string
  onOpenPackage: (id: number, origin?: PackageOpenOrigin) => void
}) {
  const receipt = usePackageCreationReceipt(workspaceId)
  return receipt ? (
    <PackageCreationReceiptNotice
      receipt={receipt}
      onOpenPackage={onOpenPackage}
    />
  ) : null
}
