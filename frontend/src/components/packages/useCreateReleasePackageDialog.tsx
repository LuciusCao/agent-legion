import { useState } from 'react'
import { useUiStore } from '../../stores/uiStore'
import type { JobActionBarProps } from '../job/JobActionBar'
import { CreateReleasePackageDialog } from './CreateReleasePackageDialog'

export function useCreateReleasePackageDialog({
  count,
  onPackage,
}: {
  count: number
  onPackage: JobActionBarProps['onPackage']
}) {
  const [open, setOpen] = useState(false)
  const setPackageDialogOpen = useUiStore(
    (state) => state.setWorkspacePackageDialogOpen
  )
  return {
    open: () => setOpen(true),
    element: open ? (
      <CreateReleasePackageDialog
        open
        count={count}
        onPackage={async (name) => {
          const result = await onPackage(name)
          if (result) setOpen(false)
          return result
        }}
        onClose={() => setOpen(false)}
        onOpenHistory={() => {
          setOpen(false)
          setPackageDialogOpen(true)
        }}
      />
    ) : null,
  }
}
