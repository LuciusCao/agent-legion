import type { TaskCardActions } from './TaskCardFooter'
import type { TaskCardModel } from './taskCardModel'
import styles from './TaskCenterPage.module.css'

export function TaskExpansionActions({
  card,
  readonly,
  controlsAllowed,
  actions,
}: {
  card: TaskCardModel
  readonly: boolean
  controlsAllowed: boolean
  actions: TaskCardActions
}) {
  if (readonly || !controlsAllowed || !card.controllable) return null
  if (card.status !== 'planning' && card.status !== 'awaiting') return null
  return (
    <>
      {card.status === 'awaiting' && (
        <button
          className={styles.tbtn}
          disabled={actions.confirmPending}
          onClick={() => actions.onConfirm?.(card.id)}
        >
          {actions.confirmPending ? '确认中…' : '确认并创建'}
        </button>
      )}
      <button
        className={styles.tbtn}
        onClick={() => actions.onPause?.(card.id)}
      >
        暂停
      </button>
      <button
        className={`${styles.tbtn} ${styles.danger}`}
        onClick={() => actions.onCancel?.(card.id)}
      >
        取消
      </button>
    </>
  )
}
