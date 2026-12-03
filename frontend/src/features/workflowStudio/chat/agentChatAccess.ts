import type { StudioChat } from './useStudioChat'

export type StudioChatAccessMode = 'admin' | 'editor' | 'viewer'

type AccessProps = {
  chatMode?: StudioChatAccessMode
  inputLocked?: boolean
  inputLockReason?: string
  configReadOnly?: boolean
  noSessionReason: string
  closedReason: string
}

export function agentChatAccessState(
  props: AccessProps,
  chat: StudioChat,
  compacting: boolean,
  hasFallbackSession: boolean
) {
  const mode = props.chatMode ?? 'admin'
  const locked = props.inputLocked === true
  return {
    mode,
    inputDisabled:
      !chat.session || chat.closed || compacting || locked || mode === 'viewer',
    disabledReason: locked
      ? (props.inputLockReason ?? '当前操作完成后即可发送')
      : mode === 'viewer'
        ? '当前 effective_role=viewer，仅可读取会话'
        : !chat.session
          ? props.noSessionReason
          : chat.closed
            ? props.closedReason
            : compacting
              ? '正在压缩上下文，完成后即可发送'
              : null,
    configReadOnly: Boolean(
      props.configReadOnly || locked || mode !== 'admin' || hasFallbackSession
    ),
  }
}
