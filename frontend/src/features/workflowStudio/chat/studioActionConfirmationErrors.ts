import { toErrorMessage } from '../../../lib/queryError'
import { ConfirmationIdentityUnavailableError } from './studioAgentConfirmationIdentity'

export function failureMessage(error: unknown): string {
  if (error instanceof ConfirmationIdentityUnavailableError) {
    return '当前浏览器无法安全准备此操作；未执行任何内容。请换用支持的浏览器后重试。'
  }
  const status = (error as { status?: unknown })?.status
  if (status === 403)
    return '当前账号没有执行此操作所需的编辑权限；没有执行任何内容。'
  if (status === 404)
    return '目标 Workspace 已无法访问或不存在；没有执行任何内容。'
  if (status === 409)
    return '内容或操作状态刚有更新；请重新读取最新内容，再核对新的建议或操作状态。'
  return toErrorMessage(error)
}
