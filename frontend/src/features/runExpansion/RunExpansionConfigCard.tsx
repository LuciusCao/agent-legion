import { useEffect, useState } from 'react'
import { Button } from '@mui/material'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '../../api'
import { useWorkspaceSettingsQuery } from '../../hooks/useWorkspaceSettingsQuery'
import { extraQueryKeys } from '../../lib/queryKeysExtra'
import { applySavedSettings } from '../../components/settings/NodeConfigCard'
import { SchemaConfigForm } from '../../components/settings/SchemaConfigForm'
import type { ConfigSchema, WorkspaceSettings } from '../../types'
import styles from './RunExpansionDialog.module.css'

type SettingsResponse = { settings?: Partial<WorkspaceSettings> }
export type RunConfigState = { dirty: boolean; saving: boolean }

type ConfigFormProps = {
  workspaceId: string
  nodeKey: string
  label: string
  schema: ConfigSchema
  initialValues: Record<string, unknown>
  onStateChange: (state: RunConfigState) => void
}

function ConfigForm({
  workspaceId,
  nodeKey,
  label,
  schema,
  initialValues,
  onStateChange,
}: ConfigFormProps) {
  const queryClient = useQueryClient()
  const [values, setValues] = useState(initialValues)
  const [baseline, setBaseline] = useState(initialValues)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = JSON.stringify(values) !== JSON.stringify(baseline)

  useEffect(() => {
    onStateChange({ dirty, saving })
  }, [dirty, onStateChange, saving])

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const result = await api<SettingsResponse>(
        `/api/workspaces/${encodeURIComponent(workspaceId)}/settings/nodes`,
        {
          method: 'PATCH',
          body: JSON.stringify({ nodeConfig: { [nodeKey]: values } }),
        }
      )
      if (result.settings) applySavedSettings(result.settings)
      const saved = result.settings?.nodeConfig?.[nodeKey] ?? values
      setValues({ ...saved })
      setBaseline({ ...saved })
      await queryClient.invalidateQueries({
        queryKey: extraQueryKeys.workspaceSettings(workspaceId),
      })
    } catch (saveError) {
      setError(saveError instanceof Error ? saveError.message : '保存配置失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className={styles.section} aria-labelledby="run-config-title">
      <h3 className={styles.sectionTitle} id="run-config-title">
        运行配置 · {label}
      </h3>
      <p className={styles.sectionHint}>
        字段由当前 workflow 的 config_schema
        生成。修改后先保存，冻结配置才会用于新运行。
      </p>
      <div className={styles.configCard}>
        <SchemaConfigForm
          schema={schema}
          values={values}
          onChange={setValues}
          disabled={saving}
        />
        <div className={styles.configActions}>
          <Button
            variant="outlined"
            onClick={() => void save()}
            disabled={!dirty || saving}
          >
            {saving ? '保存中…' : '保存配置'}
          </Button>
          {dirty && (
            <span className={styles.dirtyHint}>创建运行前请先保存</span>
          )}
        </div>
        {error && (
          <p className={styles.error} role="alert">
            {error}
          </p>
        )}
      </div>
    </section>
  )
}

export function RunExpansionConfigCard(
  props: Omit<ConfigFormProps, 'schema' | 'initialValues'>
) {
  const settingsQuery = useWorkspaceSettingsQuery(props.workspaceId)
  const schema = settingsQuery.data?.settings.nodeConfigSchemas?.[props.nodeKey]
  if (!schema) return null
  return (
    <ConfigForm
      {...props}
      key={`${props.workspaceId}:${props.nodeKey}`}
      schema={schema}
      initialValues={
        settingsQuery.data?.settings.nodeConfig?.[props.nodeKey] ?? {}
      }
    />
  )
}
