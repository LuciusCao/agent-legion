import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import type { StudioChatSessionRecord } from './studioChatApi'
import { StudioChatCancelButton } from './StudioChatCancelButton'
import { StudioChatSendButton } from './StudioChatSendButton'
import { StudioChatComposerConfig } from './StudioChatComposerConfig'
import { StudioChatContextRing } from './StudioChatContextRing'
import { restoreDraftText } from './restoreDraftText'
import { STUDIO_COMPOSE_EVENT } from './studioComposeEvents'
import styles from './StudioChatComposer.module.css'

type Props = {
  busy: boolean
  disabled: boolean
  disabledReason: string | null
  /** #1121：返回是否已被保留（直发以服务端接纳为准，入队即 true）——
   * 失败时 composer 恢复草稿，不再无条件清空输入框。 */
  onSend: (text: string) => Promise<boolean>
  /** 仅 Studio / 定制预览 Dock 传：权限模式/模型/思考档位的紧凑芯片（数据层
   * 复用 useStudioChatAgentConfig）；diagnosis 不传，工具行只有发送按钮，
   * 不造空槽位。 */
  config?: {
    workspaceId: string | undefined
    session: StudioChatSessionRecord | null
    /** #796 R3 chips 常驻：session 为回落的历史会话时只读（无激活会话，
     * 切换动作无锚点）。 */
    readOnly?: boolean
  }
  /** 会话状态行（运行/排队摘要/恢复入口，AgentChatStatusStrip），渲染为工具行
   * 最左 flex 子项——与取消/发送按钮同一行、垂直居中对齐（#787 对齐修复）；
   * 为 null（无状态可显示）时不占位。 */
  statusSlot?: ReactNode
  /** 上下文用量：工具行右侧的圆环占比，hover 显示精确值；无数据不渲染。 */
  usage?: { used: number | null; size: number | null } | null
  /** 压缩窗口内圆环脉冲提示（发送禁用仍由 disabled/disabledReason 承担）。 */
  compacting?: boolean
  /** #787：取消当前运行。传入即在工具行发送/排队按钮左侧渲染次级描边的
   * 取消按钮；不运行时传 undefined，完全不占位。 */
  onCancel?: () => void
}

/** 三处 agent 对话共用的 composer（#695 R4）：圆角卡片一体化——上半 textarea，
 * 卡内底部工具行（左：会话状态文本 + 权限模式芯片；右：上下文圆环 +
 * 模型/思考档位芯片 + 取消（仅运行中）+ 发送按钮；状态行经 statusSlot 收进
 * 卡内工具行最左，与按钮同一行垂直居中——#787 起只保留状态文本，取消按钮
 * 在发送/排队按钮旁）。
 * 配置控件与状态都是输入框容器内的行内元素，不再独立占行；快捷键提示并入
 * placeholder。compacting 禁用、disabledReason、IME 组合守卫、Enter /
 * Shift+Enter 语义与原 StudioChatInput 一致。 */
export function StudioChatComposer(props: Props) {
  const [text, setText] = useState('')
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    function fill(event: Event) {
      if (props.disabled) return
      const value = (event as CustomEvent<unknown>).detail
      if (typeof value !== 'string') return
      setText(value)
      textareaRef.current?.focus()
    }
    window.addEventListener(STUDIO_COMPOSE_EVENT, fill)
    return () => window.removeEventListener(STUDIO_COMPOSE_EVENT, fill)
  }, [props.disabled])

  function submit() {
    const value = text.trim()
    if (!value || props.disabled) return
    setText('')
    void props.onSend(value).then((ok) => restoreDraftText(setText, value, ok))
  }

  // 圆环位于右组最左（模型芯片左边）：有配置芯片时经 contextRing 注入右组，
  // 无配置面时直接落在 spacer 与发送按钮之间。
  const contextRing = (
    <StudioChatContextRing
      used={props.usage?.used ?? null}
      size={props.usage?.size ?? null}
      compacting={props.compacting ?? false}
    />
  )

  return (
    <div className={styles.composerArea}>
      <div className={styles.composer}>
        <textarea
          ref={textareaRef}
          aria-label="消息输入"
          placeholder={
            props.disabledReason ??
            '描述你想调整的 workflow / agent / 节点…（Enter 发送 · Shift+Enter 换行 · 运行中发送将进入队列）'
          }
          value={text}
          disabled={props.disabled}
          rows={3}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            // 中文输入法组合中的回车是确认候选，不能当成发送。
            if (
              event.key === 'Enter' &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault()
              submit()
            }
          }}
        />
        <div className={styles.toolbar}>
          {props.statusSlot}
          {props.config ? (
            <StudioChatComposerConfig
              workspaceId={props.config.workspaceId}
              session={props.config.session}
              readOnly={props.config.readOnly ?? false}
              contextRing={contextRing}
            />
          ) : (
            <>
              <span className={styles.toolbarSpacer} />
              {contextRing}
            </>
          )}
          {props.onCancel && (
            <StudioChatCancelButton onCancel={props.onCancel} />
          )}
          <StudioChatSendButton
            busy={props.busy}
            disabled={props.disabled || !text.trim()}
            onSend={submit}
          />
        </div>
      </div>
    </div>
  )
}
