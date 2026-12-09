import type { WorkflowYamlSharedResource } from '../shared/workflowStudioYamlDraft.parse'
import { WorkflowNodePythonDependencyEditor } from './WorkflowNodePythonDependencyEditor'
import styles from './WorkflowNodeSharedResourceSection.module.css'

export function WorkflowNodeSharedResourceOption(props: {
  resource: { id: string; name: string; access_status: string }
  declaration: WorkflowYamlSharedResource | undefined
  readOnly?: boolean
  onToggle: (resourceId: string, checked: boolean) => void
  onDependencyChange: (
    resourceId: string,
    dependency: { root: string; imports: string[] } | null
  ) => void
}) {
  const { declaration, resource } = props
  const checked = declaration !== undefined
  const dependency =
    typeof declaration === 'object' ? declaration.python_dependency : undefined
  const stopped = resource.access_status === 'revoked'
  return (
    <div className={styles.option}>
      <label className={styles.choice}>
        <input
          type="checkbox"
          checked={checked}
          disabled={props.readOnly || (stopped && !checked)}
          onChange={(event) =>
            props.onToggle(resource.id, event.target.checked)
          }
        />
        <span>
          {resource.name}
          {stopped ? '（已停止新任务使用，可从节点移除）' : ''}
        </span>
      </label>
      {checked && (
        <WorkflowNodePythonDependencyEditor
          key={resource.id}
          resourceId={resource.id}
          dependency={dependency}
          readOnly={props.readOnly}
          onChange={props.onDependencyChange}
        />
      )}
    </div>
  )
}
