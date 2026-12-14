import { useState } from 'react'
import { Button } from '@mui/material'
import { DestructiveActionConfirmation } from '../../../components/DestructiveActionConfirmation'

type Props = {
  idle: boolean
  /** 轮 4 P2-E：「设为草稿」会用历史版本覆盖当前草稿——草稿有未发布
   * 变更时必须确认（调用方按 dirty/compare 计数判定）。 */
  confirmAdoptDraft?: boolean
  backToDraft: () => void
  useViewedRevisionAsDraft: () => void
}

/** 只读态（查看历史 revision）动作组（从 WorkflowStudioCommandBarActions
 * 拆出保体积预算）：「返回」用 text 变体——窄屏动作组的 outlined 隐藏
 * 规则误伤不到这个非破坏出口（轮 4 P2-E）；「设为草稿」保持 contained
 * 主按钮，草稿有变更时在共享 Dialog 内确认覆盖。 */
export function WorkflowStudioReadOnlyActions(props: Props) {
  const [confirmOpen, setConfirmOpen] = useState(false)
  const textBtn = (
    label: string,
    variant: 'text' | 'contained',
    onClick: () => void
  ) => (
    <Button
      size="small"
      variant={variant}
      disabled={!props.idle}
      onClick={onClick}
    >
      {label}
    </Button>
  )
  return (
    <>
      {textBtn('返回', 'text', props.backToDraft)}
      {textBtn('设为草稿', 'contained', () => {
        if (props.confirmAdoptDraft) setConfirmOpen(true)
        else props.useViewedRevisionAsDraft()
      })}
      <DestructiveActionConfirmation
        open={confirmOpen}
        title="用历史版本覆盖当前草稿"
        description="设为草稿会用当前查看的历史版本覆盖未发布修改；既有历史版本会保留。"
        acknowledgement="我确认用这份历史内容覆盖当前未发布修改。"
        confirmLabel="设为草稿"
        busy={!props.idle}
        onClose={() => setConfirmOpen(false)}
        onConfirm={() => {
          props.useViewedRevisionAsDraft()
          setConfirmOpen(false)
        }}
      />
    </>
  )
}
