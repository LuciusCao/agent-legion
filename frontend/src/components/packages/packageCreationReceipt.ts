import { useSyncExternalStore } from 'react'
import { isJobBatchAccepted } from '../../api/jobBatchOperationsApi'
import type { PackageCreationResult } from '../../hooks/packageCreation'
import { packageNameForCreation } from './packageName'

type Receipt = {
  workspaceId: string
  packageId: number | null
  operationId: string | null
  accepted: boolean
  name: string | undefined
}

let current: Receipt | null = null
const listeners = new Set<() => void>()

export function recordPackageCreation(
  workspaceId: string,
  result: PackageCreationResult,
  name?: string
) {
  const accepted = isJobBatchAccepted(result)
  current = {
    workspaceId,
    packageId: accepted
      ? (result.operation.package_id ?? null)
      : (result.package_id ?? null),
    operationId: accepted ? result.operation.id : null,
    accepted,
    name: packageNameForCreation(name),
  }
  listeners.forEach((listener) => listener())
}

export function clearPackageCreationReceipt() {
  current = null
  listeners.forEach((listener) => listener())
}

export function usePackageCreationReceipt(workspaceId: string) {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => (current?.workspaceId === workspaceId ? current : null),
    () => null
  )
}
