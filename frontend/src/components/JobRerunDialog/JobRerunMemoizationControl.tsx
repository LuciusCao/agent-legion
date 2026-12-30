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
        本次重跑范围内，已启用复用且输入、代码与配置一致、
        通过校验的节点可复用缓存结果；其他节点按原流程执行，
        范围外节点保留现有结果。
      </p>
      <FormControlLabel
        className={styles.memoizationControl}
        control={
          <Checkbox
            checked={checked}
            disabled={disabled}
            onChange={(event) => onChange(event.target.checked)}
            inputProps={{ 'aria-label': '重新计算可复用的节点' }}
          />
        }
        label="重新计算可复用的节点"
      />
      {checked && (
        <Alert severity="warning" variant="outlined">
          本次重跑范围内，可复用的节点将重新执行并更新缓存；其他节点不受影响。
        </Alert>
      )}
    </section>
  )
}
