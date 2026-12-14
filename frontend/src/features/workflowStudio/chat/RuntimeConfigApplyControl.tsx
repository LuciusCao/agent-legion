import { useState } from 'react'
import { fetchWorkflowRuntimeVersions } from '../../../api'
import type { StudioState } from '../shared/studioStateContext'
import { RuntimeConfigConfirmation } from '../shared/RuntimeConfigConfirmation'
import { useRuntimeCardSettlementStore } from './runtimeCardSettlement'
import styles from './StudioChatPanel.module.css'

async function recordSettlement(
  workspaceId: string,
  cardKey: string,
  savedKeys: string[]
) {
  let version: number | null
  try {
    const result = await fetchWorkflowRuntimeVersions(workspaceId)
    version =
      Math.max(0, ...(result.versions ?? []).map((item) => item.version)) ||
      null
  } catch {
    version = null
  }
  useRuntimeCardSettlementStore.getState().settleRuntimeCard(cardKey, {
    version,
    savedKeys,
    savedAt: Date.now(),
  })
}

export function RuntimeConfigApplyControl({
  studio,
  draftYaml,
  workspaceId,
  cardKey,
  savedKeys,
}: {
  studio: StudioState
  draftYaml: string
  workspaceId: string
  cardKey: string
  savedKeys: string[]
}) {
  const [confirmOpen, setConfirmOpen] = useState(false)

  async function apply() {
    const ok = await studio.saveRuntimeConfig(draftYaml)
    setConfirmOpen(false)
    if (ok) await recordSettlement(workspaceId, cardKey, savedKeys)
  }

  return (
    <>
      <button
        type="button"
        className={`${styles.draftButton} ${styles.draftPrimary}`}
        disabled={studio.runtimeSaving}
        onClick={() => setConfirmOpen(true)}
      >
        应用并生效
      </button>
      <RuntimeConfigConfirmation
        open={confirmOpen}
        busy={studio.runtimeSaving}
        onClose={() => setConfirmOpen(false)}
        onConfirm={apply}
      />
    </>
  )
}
