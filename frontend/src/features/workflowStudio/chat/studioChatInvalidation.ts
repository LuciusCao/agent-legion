import type { QueryClient } from '@tanstack/react-query'
import { extraQueryKeys } from '../../../lib/queryKeysExtra'

/** 失效指定 Workspace 的画布基线与服务端草稿；turn_end 与确认后的作者动作共用。 */
export function invalidateStudioWorkflowQueries(
  queryClient: QueryClient,
  workspaceId: string
) {
  void queryClient.invalidateQueries({
    queryKey: extraQueryKeys.workflowStudioData(workspaceId),
  })
  void queryClient.invalidateQueries({
    queryKey: extraQueryKeys.workflowStudioDraft(workspaceId),
  })
}

/** agent 一轮（turn_end）结束后，除 Workflow 外还失效 Agent 目录与全部 Skill
 * 预览（按前缀覆盖所有 skill/ref）。#1079（#440 P3b）：Agent 定义写工具自
 * P3 起不写库，turn 结束不再失效 Agent 定义列表。 */
export function invalidateStudioTurnEndQueries(
  queryClient: QueryClient,
  workspaceId: string
) {
  invalidateStudioWorkflowQueries(queryClient, workspaceId)
  void queryClient.invalidateQueries({
    queryKey: extraQueryKeys.studioAgentCatalog(workspaceId),
  })
  void queryClient.invalidateQueries({ queryKey: ['studioSkillDetail'] })
}
