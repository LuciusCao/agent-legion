import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { listSharedResources } from '../../../api/sharedResources'
import { sharedResourceKeys } from '../../sharedResources/sharedResourceQueryKeys'
import type { WorkflowNodeRecord } from '../../../types'
import {
  parseWorkflowNode,
  patchWorkflowNodePythonDependency,
  patchWorkflowNodeSharedResources,
} from '../shared/workflowStudioYamlDraft'
import {
  normalizeSharedResourceList,
  sharedResourceId,
} from '../shared/workflowStudioYamlDraft.parse'
import inspectorStyles from './WorkflowNodeInspector.module.css'
import { WorkflowNodeSharedResourceOption } from './WorkflowNodeSharedResourceOption'
import styles from './WorkflowNodeSharedResourceSection.module.css'

export function WorkflowNodeSharedResourceSection(props: {
  node: WorkflowNodeRecord
  definitionYaml: string
  setDefinitionYaml: (value: string) => void
  readOnly?: boolean
}) {
  const { workspaceId = '' } = useParams<{ workspaceId: string }>()
  const [patchError, setPatchError] = useState('')
  const resourcesQuery = useQuery({
    queryKey: sharedResourceKeys.list(workspaceId ?? ''),
    queryFn: ({ signal }) => listSharedResources(workspaceId!, signal),
    enabled: Boolean(workspaceId),
  })
  const draft = parseWorkflowNode(props.definitionYaml, props.node.key)
  const selected = normalizeSharedResourceList(draft?.shared_resources)
  const resources = resourcesQuery.data?.resources ?? []

  const toggle = (resourceId: string, checked: boolean) => {
    setPatchError('')
    const next = checked
      ? [
          ...selected.filter((item) => sharedResourceId(item) !== resourceId),
          resourceId,
        ]
      : selected.filter((item) => sharedResourceId(item) !== resourceId)
    try {
      props.setDefinitionYaml(
        patchWorkflowNodeSharedResources(
          props.definitionYaml,
          props.node.key,
          next
        )
      )
    } catch (error) {
      setPatchError(error instanceof Error ? error.message : '无法更新资源选择')
    }
  }

  const updateDependency = (
    resourceId: string,
    dependency: { root: string; imports: string[] } | null
  ) => {
    setPatchError('')
    try {
      props.setDefinitionYaml(
        patchWorkflowNodePythonDependency(
          props.definitionYaml,
          props.node.key,
          resourceId,
          dependency
        )
      )
    } catch (error) {
      setPatchError(error instanceof Error ? error.message : '无法更新依赖配置')
    }
  }

  return (
    <section className={inspectorStyles.section} aria-label="共享资源">
      <div className={inspectorStyles.sectionTitle}>共享资源</div>
      <p className={styles.hint}>
        新任务使用资源库中的当前版本，已有任务不变。普通资源仅作数据读取；显式配置纯
        Python 依赖后才会加入代码节点的导入路径。
      </p>
      {resourcesQuery.isLoading && <p className={styles.hint}>正在加载资源…</p>}
      {resourcesQuery.isError && (
        <p className={styles.error} role="alert">
          资源列表加载失败，请稍后重试。
        </p>
      )}
      {!resourcesQuery.isLoading &&
        !resourcesQuery.isError &&
        resources.length === 0 && (
          <p className={styles.hint}>资源库暂无可用资源。</p>
        )}
      <div className={styles.list}>
        {resources.map((resource) => (
          <WorkflowNodeSharedResourceOption
            key={resource.id}
            resource={resource}
            declaration={selected.find(
              (item) => sharedResourceId(item) === resource.id
            )}
            readOnly={props.readOnly}
            onToggle={toggle}
            onDependencyChange={updateDependency}
          />
        ))}
      </div>
      {patchError && (
        <p className={styles.error} role="alert">
          {patchError}
        </p>
      )}
    </section>
  )
}
