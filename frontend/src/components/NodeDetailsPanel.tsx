import type { components } from '../generated/api'
import { formatDuration, STATUS_ICON, STATUS_LABEL } from './dagNodeStatus'
import { MaterialIcon } from './MaterialIcon'
import { nodeExecutionTypeLabel, type DagNodeData } from './dag/dagNodeTypes'
import { NodeRunCard } from './NodeRunCard'
import { JobProgressPanelMemoReuse } from './job/JobProgressPanelMemo'
import styles from './NodeDetailsPanel.module.css'

type LatestRun = Pick<
  components['schemas']['NodeRunResponse'],
  | 'id'
  | 'status'
  | 'started_at'
  | 'exit_code'
  | 'error_message'
  | 'runner'
  | 'skill_version'
  | 'memo_reuse'
>
interface NodeDetailsPanelProps {
  nodeKey: string
  data: DagNodeData
  latestRun: LatestRun | null
  onViewLogs: (nodeKey: string) => void
}

export function NodeDetailsPanel({
  nodeKey,
  data,
  latestRun,
  onViewLogs,
}: NodeDetailsPanelProps) {
  const durationText = formatDuration(data.status, data.duration) || '—'
  const executionType = nodeExecutionTypeLabel(data)

  return (
    <div className={styles.panel}>
      <h3 className={styles.title}>{data.label}</h3>

      <div className={styles.section}>
        <div className={styles.sectionTitle}>状态</div>
        <div className={styles.statusRow}>
          <MaterialIcon
            name={STATUS_ICON[data.status]}
            className={styles.icon}
            data-testid={`node-icon-${data.status}`}
          />
          <span>{STATUS_LABEL[data.status]}</span>
          <span className={styles.muted}>{durationText}</span>
        </div>
      </div>

      {executionType && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>执行类型</div>
          <span className={styles.tag}>{executionType}</span>
        </div>
      )}

      <div className={styles.section}>
        <div className={styles.sectionTitle}>
          输入产物（{data.inputs.length}）
        </div>
        {data.inputs.length === 0 ? (
          <span className={styles.muted}>—</span>
        ) : (
          <ul className={styles.list}>
            {data.inputs.map((input) => (
              <li key={input}>{input}</li>
            ))}
          </ul>
        )}
      </div>

      <div className={styles.section}>
        <div className={styles.sectionTitle}>
          输出产物（{data.outputs.length}）
        </div>
        {data.outputs.length === 0 ? (
          <span className={styles.muted}>—</span>
        ) : (
          <ul className={styles.list}>
            {data.outputs.map((output) => (
              <li key={output}>{output}</li>
            ))}
          </ul>
        )}
      </div>

      {latestRun && (
        <div className={styles.section}>
          <div className={styles.sectionTitle}>最近运行</div>
          <NodeRunCard run={latestRun} />
          <JobProgressPanelMemoReuse run={latestRun} />
        </div>
      )}

      <button
        type="button"
        className={styles.logButton}
        onClick={() => onViewLogs(nodeKey)}
      >
        查看日志
      </button>
    </div>
  )
}
