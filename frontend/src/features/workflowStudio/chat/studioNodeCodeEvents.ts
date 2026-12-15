export const STUDIO_NODE_CODE_DRAFT_SAVED_EVENT = 'studio-node-code-draft-saved'

export type StudioNodeCodeDraftSavedDetail = {
  workspaceId: string
  nodeKey: string
}

export function notifyStudioNodeCodeDraftSaved(
  workspaceId: string,
  nodeKey: string
) {
  if (typeof window === 'undefined') return
  const detail: StudioNodeCodeDraftSavedDetail = { workspaceId, nodeKey }
  window.dispatchEvent(
    new CustomEvent<StudioNodeCodeDraftSavedDetail>(
      STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
      { detail }
    )
  )
}
