import { usePackageCreationReceipt } from './packageCreationReceipt'
import { PackageCreationReceiptNotice } from './PackageCreationReceiptNotice'

export function PackageHistoryCreationReceipt({
  workspaceId,
  onOpenPackage,
}: {
  workspaceId: string
  onOpenPackage: (id: number) => void
}) {
  const receipt = usePackageCreationReceipt(workspaceId)
  return receipt ? (
    <PackageCreationReceiptNotice
      receipt={receipt}
      onOpenPackage={onOpenPackage}
    />
  ) : null
}
