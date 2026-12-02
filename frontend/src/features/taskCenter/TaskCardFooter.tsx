import styles from './TaskCenterPage.module.css'
import { TaskExpansionActions } from './TaskExpansionActions'
import type { TaskCardModel } from './taskCardModel'
import { archiveLine, footerLine } from './taskCardFooterText'

export type TaskCardActions = {
  onPause?: (id: string) => void
  onResume?: (id: string) => void
  onConfirm?: (id: string) => void
  confirmPending?: boolean
  onCancel?: (id: string) => void
  onArchive?: (id: string) => void
  onViewJobs?: (id: string) => void
  /** job-batch-op 的逐 job 结果查看（/results keyset 分页）。 */
  onViewResults?: (id: string) => void
}

/**
 * 卡片底行（从 TaskCard 拆出守体积预算）：左侧耗时/归档口径，右侧状态相关
 * 操作按钮。暂停/继续/取消只出现在 controllable 卡片；controlsAllowed
 * 同时约束这些按钮与终态归档，查看任务、逐条结果和下载保持只读可用。
 */
export function TaskCardFooter({
  card,
  nowMs,
  readonly,
  controlsAllowed = true,
  actions,
}: {
  card: TaskCardModel
  nowMs: number
  readonly: boolean
  controlsAllowed?: boolean
  actions: TaskCardActions
}) {
  const terminal = card.status === 'done' || card.status === 'partial'
  return (
    <div className={styles.tcFoot}>
      <span className={styles.elapsed}>
        {readonly ? archiveLine(card) : footerLine(card, nowMs)}
      </span>
      {!readonly && card.downloadUrl && terminal && (
        <a
          className={styles.tbtn}
          href={card.downloadUrl}
          target="_blank"
          rel="noreferrer"
        >
          下载打包
        </a>
      )}
      <TaskExpansionActions
        card={card}
        readonly={readonly}
        controlsAllowed={controlsAllowed}
        actions={actions}
      />
      {!readonly &&
        controlsAllowed &&
        card.controllable &&
        card.status === 'running' && (
          <>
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
        )}
      {!readonly &&
        controlsAllowed &&
        card.controllable &&
        card.status === 'paused' && (
          <>
            <button
              className={styles.tbtn}
              onClick={() => actions.onResume?.(card.id)}
            >
              继续
            </button>
            <button
              className={`${styles.tbtn} ${styles.danger}`}
              onClick={() => actions.onCancel?.(card.id)}
            >
              取消
            </button>
          </>
        )}
      {!readonly &&
        controlsAllowed &&
        card.controllable &&
        card.status === 'queued' && (
          <button
            className={`${styles.tbtn} ${styles.danger}`}
            onClick={() => actions.onCancel?.(card.id)}
          >
            取消
          </button>
        )}
      {!readonly && terminal && (
        <>
          {card.kind === 'job-batch-op' && actions.onViewResults && (
            <button
              className={styles.tbtn}
              onClick={() => actions.onViewResults?.(card.id)}
            >
              逐条结果
            </button>
          )}
          {actions.onViewJobs && (
            <button
              className={styles.tbtn}
              onClick={() => actions.onViewJobs?.(card.id)}
            >
              查看任务
            </button>
          )}
          {controlsAllowed && actions.onArchive && (
            <button
              className={styles.tbtn}
              onClick={() => actions.onArchive?.(card.id)}
            >
              归档
            </button>
          )}
        </>
      )}
      {!readonly &&
        (card.status === 'failed' || card.status === 'cancelled') && (
          <>
            {card.kind === 'job-batch-op' && actions.onViewResults && (
              <button
                className={styles.tbtn}
                onClick={() => actions.onViewResults?.(card.id)}
              >
                逐条结果
              </button>
            )}
            {card.okCount > 0 && actions.onViewJobs && (
              <button
                className={styles.tbtn}
                onClick={() => actions.onViewJobs?.(card.id)}
              >
                查看任务
              </button>
            )}
            {controlsAllowed && actions.onArchive && (
              <button
                className={styles.tbtn}
                onClick={() => actions.onArchive?.(card.id)}
              >
                归档
              </button>
            )}
          </>
        )}
    </div>
  )
}
