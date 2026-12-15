import { useEffect, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import {
  STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
  type StudioNodeCodeDraftSavedDetail,
} from '../chat/studioNodeCodeEvents'

export function useWorkflowNodeCodeAuthoringRefresh({
  workspaceId,
  nodeKey,
  editing,
  setEditing,
  setError,
  reload,
}: {
  workspaceId?: string | null
  nodeKey: string
  editing: boolean
  setEditing: Dispatch<SetStateAction<boolean>>
  setError: (error: string) => void
  reload: () => void
}) {
  const [refreshRequired, setRefreshRequired] = useState(false)
  useEffect(() => {
    const onDraftSaved = (event: Event) => {
      const detail = (event as CustomEvent<StudioNodeCodeDraftSavedDetail>)
        .detail
      if (detail?.workspaceId !== workspaceId || detail?.nodeKey !== nodeKey)
        return
      if (editing) {
        setRefreshRequired(true)
        setError(
          '此代码草稿已由 Agent 建议更新。当前输入尚未保存，不能直接覆盖；请保留需要的内容，取消编辑后基于最新草稿重试。'
        )
      }
      reload()
    }
    window.addEventListener(STUDIO_NODE_CODE_DRAFT_SAVED_EVENT, onDraftSaved)
    return () =>
      window.removeEventListener(
        STUDIO_NODE_CODE_DRAFT_SAVED_EVENT,
        onDraftSaved
      )
  }, [editing, nodeKey, reload, setError, workspaceId])

  return {
    refreshRequired,
    cancelEditing: () => {
      setEditing(false)
      setRefreshRequired(false)
      setError('')
    },
    saveIfCurrent: <T>(action: () => Promise<T>): Promise<T | undefined> =>
      refreshRequired ? Promise.resolve(undefined) : action(),
  }
}
