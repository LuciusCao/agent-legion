import { toErrorMessage } from '../../lib/queryError'

export function shareErrorMessage(error: unknown) {
  const status = (error as { status?: unknown } | null)?.status
  if (status === 403) {
    return '目标 Workspace 需要编辑权限；来源 Workspace 只读成员仍可分享。'
  }
  if (status === 404) {
    return '来源发布包不可读，或目标 Workspace 不存在、已删除或不可见。请刷新后重试。'
  }
  if (status === 409) {
    return `分享状态发生冲突：${toErrorMessage(error)}`
  }
  if (status === 422) {
    return `目标输入复制或校验失败：${toErrorMessage(error)}`
  }
  if (status === 503) {
    return '材料存储暂时不可用，请稍后使用同一分享请求重试。'
  }
  return toErrorMessage(error)
}
