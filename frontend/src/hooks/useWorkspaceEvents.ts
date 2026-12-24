import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useJobStore } from '../stores/jobStore'
import { useWorkspaceStreamStore } from '../stores/workspaceStreamStore'
import { createRealtimeChannel } from '../lib/realtime'
import { invalidateAgentWorkers } from '../lib/agentWorkersInvalidation'
import { handleWorkspaceEvent } from './workspaceEventHandlers'
import {
  invalidateNodeRuns,
  refreshJobLabelCatalog,
  refreshWorkspaceEvents,
} from './workspaceEventRefresh'
import { refreshJobFacets } from './workspaceFacetsRefresh'
import {
  createLoadSnapshot,
  enqueuePendingEvent,
} from './workspaceSnapshotLoader'

export function useWorkspaceEvents(
  workspaceId: string | undefined,
  enabled = true,
  statsOnly = false
) {
  const queryClient = useQueryClient()
  const refreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const catalogRefreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
    null
  )
  const snapshotLoadingRef = useRef(!statsOnly)
  const pendingEventsRef = useRef<MessageEvent[]>([])
  useEffect(() => {
    if (workspaceId) useJobStore.getState().resetForWorkspace(workspaceId)
  }, [workspaceId])
  useEffect(() => {
    if (!enabled || !workspaceId || typeof EventSource === 'undefined') return

    const jobUpdateRefreshDelay = 750
    const maxPendingEvents = 1000
    let closed = false
    let stale = false
    const refresh = () =>
      refreshWorkspaceEvents(queryClient, workspaceId, () => stale || closed)

    const scheduleJobRefresh = () => {
      if (refreshTimerRef.current) clearTimeout(refreshTimerRef.current)
      refreshTimerRef.current = setTimeout(() => {
        refreshTimerRef.current = null
        // Job list changes arrive as job_patch_batch; refresh stats + facets.
        void refresh()
        void refreshJobFacets(workspaceId, statsOnly, () => stale || closed)
        // Worker assignment may change with job updates (same debounce tier).
        invalidateAgentWorkers(queryClient)
        // Node runs (inspector latest-version echo) change with job updates
        // too (codex four-pass P2 on #427); same debounce tier.
        invalidateNodeRuns(queryClient)
      }, jobUpdateRefreshDelay)
    }

    const scheduleCatalogRefresh = () => {
      if (catalogRefreshTimerRef.current)
        clearTimeout(catalogRefreshTimerRef.current)
      catalogRefreshTimerRef.current = setTimeout(() => {
        void refreshJobLabelCatalog(queryClient, workspaceId)
        scheduleJobRefresh()
      }, jobUpdateRefreshDelay)
    }

    const processEvent = (event: MessageEvent) => {
      handleWorkspaceEvent(
        queryClient,
        event,
        workspaceId,
        statsOnly,
        scheduleJobRefresh,
        loadSnapshot,
        () => void refresh(),
        () => void refreshJobLabelCatalog(queryClient, workspaceId),
        scheduleCatalogRefresh
      )
    }

    const loadSnapshot = createLoadSnapshot(
      queryClient,
      workspaceId,
      snapshotLoadingRef,
      pendingEventsRef,
      processEvent,
      () => stale || closed
    )

    const channel = createRealtimeChannel({
      url: `/api/workspaces/${encodeURIComponent(workspaceId)}/events`,
      protocol: 'sse',
      onEvent: (_type, data) => {
        const event = new MessageEvent('message', { data })
        if (snapshotLoadingRef.current) {
          // 与 store 级 patch 缓冲（jobStore.snapshotInFlight）互斥：快照
          // 在途期间事件只进本队列、不进缓冲，重放时 patch revision 恒大于
          // 快照采样 revision（服务端先采样、后提交产生 patch 的写）——
          // 因此「缓冲被丢弃后陈旧快照落地丢 patch」（#1189 codex P1-d）
          // 在 SSE 路径不可达：缓冲丢弃只发生在无快照在途时，之后的任何
          // 快照采样都晚于被丢 patch。
          if (!enqueuePendingEvent(pendingEventsRef, event, maxPendingEvents)) {
            // Queue overflowed: resync from a fresh snapshot instead of losing patch revisions.
            pendingEventsRef.current = []
            void refreshJobLabelCatalog(queryClient, workspaceId)
            void loadSnapshot()
          }
        } else {
          processEvent(event)
        }
      },
      onStatus: (status) => {
        // #720：连接态接 UI（断线/重连提示）；open 时下方重新拉快照即
        // 自动恢复，无需手动刷新。
        useWorkspaceStreamStore.getState().setStatus(workspaceId, status)
        if (status !== 'open') return
        void refreshJobLabelCatalog(queryClient, workspaceId)
        if (statsOnly) {
          snapshotLoadingRef.current = false
          void refresh()
        } else {
          void loadSnapshot()
        }
      },
    })

    return () => {
      stale = true
      closed = true
      if (refreshTimerRef.current) clearTimeout(refreshTimerRef.current)
      if (catalogRefreshTimerRef.current)
        clearTimeout(catalogRefreshTimerRef.current)
      channel.close()
    }
  }, [enabled, workspaceId, statsOnly, queryClient])
}
