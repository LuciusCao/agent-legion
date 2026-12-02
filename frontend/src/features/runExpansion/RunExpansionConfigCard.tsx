import { useEffect } from 'react'
import { Button } from '@mui/material'
import { useWorkspaceSettingsQuery } from '../../hooks/useWorkspaceSettingsQuery'
import { toErrorMessage } from '../../lib/queryError'
import {
  RunExpansionConfigForm,
  type ConfigFormProps,
} from './RunExpansionConfigForm'
import styles from './RunExpansionDialog.module.css'

export type { RunConfigState } from './RunExpansionConfigForm'

export function RunExpansionConfigCard(
  props: Omit<ConfigFormProps, 'initialValues'>
) {
  const settingsQuery = useWorkspaceSettingsQuery(props.workspaceId)
  const hasSettings = settingsQuery.data !== undefined
  const onStateChange = props.onStateChange
  useEffect(() => {
    if (!hasSettings)
      onStateChange({ dirty: false, saving: false, ready: false })
  }, [hasSettings, onStateChange])
  if (!hasSettings && settingsQuery.isLoading) {
    return (
      <section className={styles.section} aria-labelledby="run-config-title">
        <h3 className={styles.sectionTitle} id="run-config-title">
          运行配置 · {props.label}
        </h3>
        <p className={styles.status}>正在读取运行配置…</p>
      </section>
    )
  }
  if (!hasSettings && settingsQuery.error) {
    return (
      <section className={styles.section} aria-labelledby="run-config-title">
        <h3 className={styles.sectionTitle} id="run-config-title">
          运行配置 · {props.label}
        </h3>
        <p className={styles.error} role="alert">
          运行配置读取失败：{toErrorMessage(settingsQuery.error)}
        </p>
        <Button variant="outlined" onClick={() => void settingsQuery.refetch()}>
          重试
        </Button>
      </section>
    )
  }
  return (
    <RunExpansionConfigForm
      {...props}
      key={`${props.workspaceId}:${props.nodeKey}`}
      schema={props.schema}
      initialValues={
        settingsQuery.data?.settings.nodeConfig?.[props.nodeKey] ?? {}
      }
    />
  )
}
