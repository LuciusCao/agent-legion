import { useEffect, useRef, useState } from 'react'
import styles from './WorkflowNodeSharedResourceSection.module.css'

function parseImports(value: string): string[] {
  return value.split(/[\s,]+/).filter(Boolean)
}

function importSetKey(value: string): string {
  return parseImports(value).sort().join(',')
}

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
  const serializedImports = (dependency?.imports ?? []).join(', ')
  const [importsText, setImportsText] = useState(serializedImports)
  const submittedTextRef = useRef<string | null>(null)
  useEffect(() => {
    if (
      submittedTextRef.current !== null &&
      importSetKey(submittedTextRef.current) === importSetKey(serializedImports)
    ) {
      return
    }
    submittedTextRef.current = null
    setImportsText(serializedImports)
  }, [resourceId, serializedImports])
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
              value={importsText}
              disabled={props.readOnly}
              placeholder="tiny_lib, tiny_dep"
              onChange={(event) => {
                submittedTextRef.current = null
                setImportsText(event.target.value)
              }}
              onBlur={() => {
                submittedTextRef.current = importsText
                props.onChange(resourceId, {
                  root: dependency.root ?? '',
                  imports: parseImports(importsText),
                })
              }}
            />
          </label>
        </div>
      )}
    </div>
  )
}
