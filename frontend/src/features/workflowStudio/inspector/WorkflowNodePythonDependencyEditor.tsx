import styles from './WorkflowNodeSharedResourceSection.module.css'

export function WorkflowNodePythonDependencyEditor(props: {
  resourceId: string
  dependency: { root?: string; imports?: string[] } | undefined
  readOnly?: boolean
  onChange: (
    resourceId: string,
    dependency: { root: string; imports: string[] } | null
  ) => void
}) {
  const { dependency, resourceId } = props
  return (
    <div className={styles.dependency}>
      <label className={styles.choice}>
        <input
          type="checkbox"
          checked={dependency !== undefined}
          disabled={props.readOnly}
          onChange={(event) =>
            props.onChange(
              resourceId,
              event.target.checked ? { root: '.', imports: [] } : null
            )
          }
        />
        <span>作为纯 Python 依赖导入</span>
      </label>
      {dependency && (
        <div className={styles.dependencyFields}>
          <label>
            依赖根目录
            <input
              value={dependency.root ?? ''}
              disabled={props.readOnly}
              onChange={(event) =>
                props.onChange(resourceId, {
                  root: event.target.value,
                  imports: dependency.imports ?? [],
                })
              }
            />
          </label>
          <label>
            允许的顶层 import（逗号分隔，含传递依赖）
            <input
              value={(dependency.imports ?? []).join(', ')}
              disabled={props.readOnly}
              placeholder="tiny_lib, tiny_dep"
              onChange={(event) =>
                props.onChange(resourceId, {
                  root: dependency.root ?? '',
                  imports: event.target.value.split(/[\s,]+/).filter(Boolean),
                })
              }
            />
          </label>
        </div>
      )}
    </div>
  )
}
