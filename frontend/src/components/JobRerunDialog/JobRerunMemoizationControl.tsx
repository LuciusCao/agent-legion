import { Alert, Checkbox, FormControlLabel } from '@mui/material'
import styles from './JobRerunMemoizationControl.module.css'

export function JobRerunMemoizationControl({
  available,
  checked,
  disabled,
  onChange,
}: {
  available: boolean
  checked: boolean
  disabled: boolean
  onChange: (checked: boolean) => void
}) {
  if (!available) return null
  return (
    <section className={styles.memoizationBox} aria-label="节点结果复用">
      <div className={styles.memoizationTitle}>节点结果复用</div>
      <p className={styles.memoizationDescription}>
        本次服务端实际重置闭包内，已显式开启复用的非分片 code
        节点仅在输入内容、code_hash 与有效配置完全一致且执行资格审查通过时复用。
        未开启节点不查询缓存，闭包外节点保留现有结果。
      </p>
      <FormControlLabel
        className={styles.memoizationControl}
        control={
          <Checkbox
            checked={checked}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
            inputProps={{ 'aria-label': '强制重算（忽略并刷新缓存）' }}
          />
        }
        label="强制重算（忽略并刷新缓存）"
      />
      {checked && (
        <Alert severity="warning" variant="outlined">
          只有实际重置闭包内已开启复用的节点会忽略并刷新缓存；未开启节点仍按现有流程真实执行，闭包外节点不受影响。
        </Alert>
      )}
    </section>
  )
}
