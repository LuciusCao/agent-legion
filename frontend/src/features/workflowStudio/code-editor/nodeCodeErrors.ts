export const NO_DRAFT_HASH_HINT =
  '草稿缺少可核对的版本标识（后端版本偏斜），请升级后端再发布'

const DRAFT_OVERRIDDEN_HINT =
  '草稿刚被其他会话或编辑器更新；已重新读取最新内容，请核对后再发布'

export function isConflictError(err: unknown): boolean {
  return (err as { status?: number } | null)?.status === 409
}

export function nodeCodeErrorMessage(err: unknown): string {
  if (isConflictError(err)) return DRAFT_OVERRIDDEN_HINT
  return err instanceof Error ? err.message : '操作失败'
}

export function nodeCodePublishErrorMessage(err: unknown): string {
  if ((err as { status?: number } | null)?.status === 404)
    return '没有待发布的草稿（可能刚已发布过）'
  return nodeCodeErrorMessage(err)
}
