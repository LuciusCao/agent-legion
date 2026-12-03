import styles from './ReleasePackages.module.css'

type State = 'unprocessed' | 'pending' | 'succeeded' | 'ready' | 'failed'

const LABELS: Record<State, string> = {
  unprocessed: '随包终止',
  pending: '创建中',
  succeeded: '成功',
  ready: '已冻结',
  failed: '失败',
}

export function ReleasePackageRowStatus({
  state,
  reasonCode,
  message,
}: {
  state: State
  reasonCode?: string | null
  message?: string | null
}) {
  if (state === 'unprocessed') {
    return (
      <>
        <strong>{LABELS.unprocessed}</strong>
        <span className={styles.muted}>未执行；该行没有独立失败原因。</span>
      </>
    )
  }
  return (
    <>
      <strong>{LABELS[state]}</strong>
      {(reasonCode || message) && (
        <span
          className={state === 'pending' ? styles.muted : styles.failureText}
        >
          {[reasonCode, message].filter(Boolean).join(' · ')}
        </span>
      )}
    </>
  )
}
