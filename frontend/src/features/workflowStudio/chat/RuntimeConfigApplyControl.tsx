import { fetchWorkflowRuntimeVersions } from '../../../api'
import { useFrozenActionConfirmation } from '../shared/useFrozenActionConfirmation'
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
  identity,
}: {
  studio: StudioState
  draftYaml: string
  workspaceId: string
  cardKey: string
  savedKeys: string[]
  identity: string
}) {
  const confirmation = useFrozenActionConfirmation<{
    studio: StudioState
    draftYaml: string
    workspaceId: string
    cardKey: string
    savedKeys: string[]
  }>(identity, studio.runtimeSaving)

  return (
    <>
      <button
        type="button"
        className={`${styles.draftButton} ${styles.draftPrimary}`}
        disabled={studio.runtimeSaving}
        onClick={() =>
          confirmation.openConfirmation({
            studio,
            draftYaml,
            workspaceId,
            cardKey,
            savedKeys,
          })
        }
      >
        应用并生效
      </button>
      <RuntimeConfigConfirmation
        open={confirmation.open}
        busy={studio.runtimeSaving}
        stale={confirmation.stale}
        onClose={confirmation.closeConfirmation}
        onConfirm={async () => {
          await confirmation.confirm(
            (frozen) => frozen.studio.saveRuntimeConfig(frozen.draftYaml),
            async (ok, frozen) => {
              if (ok)
                await recordSettlement(
                  frozen.workspaceId,
                  frozen.cardKey,
                  frozen.savedKeys
                )
            }
          )
        }}
      />
    </>
  )
}
