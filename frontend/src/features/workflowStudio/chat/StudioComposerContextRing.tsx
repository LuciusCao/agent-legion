import { StudioChatContextRing } from './StudioChatContextRing'

export function StudioComposerContextRing({
  usage,
  compacting,
}: {
  usage?: { used: number | null; size: number | null } | null
  compacting?: boolean
}) {
  return (
    <StudioChatContextRing
      used={usage?.used ?? null}
      size={usage?.size ?? null}
      compacting={compacting ?? false}
    />
  )
}
