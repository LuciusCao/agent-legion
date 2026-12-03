import type { PermissionView } from './studioChatMessages'
import { permissionActions } from './studioChatPermissionPresentation'
import styles from './StudioChatPermission.module.css'

export function StudioChatPermissionActions({
  actions,
  requestId,
  allowAll,
  disabled,
  approvalsDisabled,
  onAnswer,
  onToggleAllowAll,
}: {
  actions: ReturnType<typeof permissionActions>
  requestId: PermissionView['requestId']
  allowAll: boolean
  disabled: boolean
  approvalsDisabled: boolean
  onAnswer: (
    requestId: string,
    answer: { option_id?: string; deny?: boolean }
  ) => void
  onToggleAllowAll: (enabled: boolean) => void
}) {
  return (
    <>
      <div className={styles.permissionActions}>
        {actions.map((action) => (
          <button
            key={action.optionId || action.kind}
            type="button"
            className={
              action.deny ? styles.permissionDeny : styles.permissionAllow
            }
            disabled={disabled || (!action.deny && approvalsDisabled)}
            onClick={() =>
              onAnswer(
                requestId,
                action.deny ? { deny: true } : { option_id: action.optionId }
              )
            }
          >
            {action.name}
          </button>
        ))}
      </div>
      {!approvalsDisabled && (
        <label className={styles.allowAll}>
          <input
            type="checkbox"
            checked={allowAll}
            disabled={disabled}
            onChange={(event) => onToggleAllowAll(event.target.checked)}
          />
          本次对话全部允许（仍仅限草稿类操作）
        </label>
      )}
    </>
  )
}
