import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useUiStore } from '../../../stores/uiStore'
import { invalidateStudioTurnEndQueries } from './studioChatInvalidation'
import {
  entityDraftPublishErrorMessage,
  fetchEntityDraft,
  publishEntityDraft,
} from './EntityDraftPublishButtonActions'

async function readLatestDraft(workspaceId: string, entityId: string) {
  try {
    const latest = await fetchEntityDraft({ workspaceId, entityId })
    if (latest.has_draft && latest.draft_code_hash) return latest
  } catch {
    return null
  }
  return null
}

export function useEntityDraftPublish({
  entityId,
  draftHash,
  workspaceId,
}: {
  entityId: string
  draftHash: string
  workspaceId: string
}) {
  const showToast = useUiStore((state) => state.showToast)
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState(false)
  const [published, setPublished] = useState(false)
  const [error, setError] = useState('')
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [reviewedHash, setReviewedHash] = useState(draftHash)
  const [latestCode, setLatestCode] = useState<string | null>(null)

  async function publish() {
    if (busy || published) return
    setError('')
    setBusy(true)
    try {
      await publishEntityDraft({
        workspaceId,
        entityId,
        draftHash: reviewedHash,
      })
      showToast(`节点代码「${entityId}」已发布，新执行立即生效`, 'success')
      setPublished(true)
      setConfirmOpen(false)
      invalidateStudioTurnEndQueries(queryClient, workspaceId)
    } catch (err) {
      if ((err as { status?: number })?.status === 409) {
        const latest = await readLatestDraft(workspaceId, entityId)
        if (latest?.draft_code_hash) {
          setReviewedHash(latest.draft_code_hash)
          setLatestCode(latest.draft_code ?? '')
          return
        }
      }
      setError(entityDraftPublishErrorMessage(err))
      setConfirmOpen(false)
    } finally {
      setBusy(false)
    }
  }

  return {
    busy,
    published,
    error,
    confirmOpen,
    latestCode,
    publish,
    openConfirm: () => setConfirmOpen(true),
    closeConfirm: () => setConfirmOpen(false),
  }
}
