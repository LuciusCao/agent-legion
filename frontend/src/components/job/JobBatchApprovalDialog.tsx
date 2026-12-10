import { useState } from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  FormLabel,
  Radio,
  RadioGroup,
  TextField,
} from '@mui/material'
import type { ApprovalBatchKind } from '../../api/jobApprovalApi'
import styles from './JobBatchApprovalDialog.module.css'

export const BATCH_APPROVAL_NOTE_MAX_LENGTH = 20000

type JobBatchApprovalDialogProps = {
  open: boolean
  selectedCount: number
  approvalEligible: number
  allMatching: boolean
  selectionEligibilityKnown: boolean
  allMatchingCountKnown: boolean
  excludedCount: number
  onClose: () => void
  onConfirm: (kind: ApprovalBatchKind, note: string) => void | Promise<unknown>
}

export function JobBatchApprovalDialog(props: JobBatchApprovalDialogProps) {
  if (!props.open) return null
  return <JobBatchApprovalDialogContent {...props} />
}

function JobBatchApprovalDialogContent({
  selectedCount,
  approvalEligible,
  allMatching,
  selectionEligibilityKnown,
  allMatchingCountKnown,
  excludedCount,
  onClose,
  onConfirm,
}: JobBatchApprovalDialogProps) {
  const [decision, setDecision] = useState<ApprovalBatchKind>('approve')
  const [note, setNote] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const rejecting = decision === 'reject'
  const eligibilityKnown = selectionEligibilityKnown
  const exclusion = excludedCount > 0 ? `，已排除 ${excludedCount} 项` : ''

  let summaryTitle: string
  let summaryDetail: string
  if (eligibilityKnown) {
    summaryTitle = `已选择 ${selectedCount} 项，预计执行 ${approvalEligible} 项、跳过 ${Math.max(0, selectedCount - approvalEligible)} 项。`
    summaryDetail = `${allMatching ? '筛选全选 · 命中任务已全部加载' : '逐项选择 · 所选任务均已加载'}。预计值只反映当前已加载的待审批状态，服务端提交时仍会逐项复核。`
  } else if (!allMatching) {
    summaryTitle = `已选择 ${selectedCount} 项，部分任务尚未加载，审批资格待确认。`
    summaryDetail =
      '不根据已加载子集伪造预计执行 / 跳过数；实际执行和跳过数以提交结果或任务中心为准。'
  } else if (!allMatchingCountKnown) {
    summaryTitle = '将对当前筛选命中的任务执行批量审批，总数待确认。'
    summaryDetail = `冻结当前筛选条件${excludedCount > 0 ? `并排除 ${excludedCount} 项` : ''}；最终数量以服务端结果为准。`
  } else {
    summaryTitle = `将对筛选命中的 ${selectedCount} 个任务执行批量审批。`
    summaryDetail = `包含未加载任务${exclusion}；实际执行 / 跳过数以服务端结果为准。`
  }

  const handleClose = () => {
    if (!submitting) onClose()
  }
  const handleConfirm = async () => {
    if (submitting) return
    setSubmitting(true)
    try {
      await onConfirm(decision, note.trim())
      onClose()
    } catch (error) {
      console.error('Batch approval submission failed:', error)
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Dialog
      open
      onClose={handleClose}
      fullWidth
      maxWidth="sm"
      PaperProps={{ className: styles.dialogPaper }}
    >
      <DialogTitle>批量审批</DialogTitle>
      <DialogContent className={styles.content}>
        <section className={styles.selectionSummary} aria-label="审批选择摘要">
          <p className={styles.summaryTitle}>{summaryTitle}</p>
          <p className={styles.summaryDetail}>{summaryDetail}</p>
        </section>
        <Alert severity={rejecting ? 'warning' : 'info'}>
          {rejecting
            ? '需要人工输入的任务也可终止；非待审批、多个待审批门或状态已变化的任务会逐项跳过。实际执行 / 跳过数以提交结果或任务中心为准。'
            : '需要人工输入、多个待审批门或状态已变化的任务会逐项跳过；实际执行 / 跳过数以提交结果或任务中心为准。'}
        </Alert>
        <FormControl component="fieldset">
          <FormLabel id="batch-approval-decision-label">审批决定</FormLabel>
          <RadioGroup
            aria-labelledby="batch-approval-decision-label"
            className={styles.decisionOptions}
            value={decision}
            onChange={(event) =>
              setDecision(event.target.value as ApprovalBatchKind)
            }
          >
            <FormControlLabel
              className={styles.decisionOption}
              value="approve"
              control={<Radio />}
              label={
                <span className={styles.decisionLabel}>
                  通过
                  <small>通过当前待审批门，任务继续执行</small>
                </span>
              }
            />
            <FormControlLabel
              className={`${styles.decisionOption} ${styles.rejectOption}`}
              value="reject"
              control={<Radio color="error" />}
              label={
                <span className={styles.decisionLabel}>
                  终止
                  <small>显式选择的破坏性操作</small>
                </span>
              }
            />
          </RadioGroup>
        </FormControl>
        {rejecting && (
          <Alert severity="error">
            终止后该任务标记失败，批次中其他任务不受影响。请确认只终止当前待审批门，不删除任务或产物。
          </Alert>
        )}
        <TextField
          label="备注（可选）"
          placeholder="记录本次批量审批说明"
          value={note}
          onChange={(event) => setNote(event.target.value)}
          inputProps={{ maxLength: BATCH_APPROVAL_NOTE_MAX_LENGTH }}
          multiline
          minRows={3}
          fullWidth
          helperText={
            rejecting
              ? '备注随终止决定记录；被跳过的任务不会写入决定。'
              : '备注随每个实际执行的审批决定记录；被跳过的任务不会写入决定。'
          }
        />
      </DialogContent>
      <DialogActions>
        <Button variant="text" onClick={handleClose} disabled={submitting}>
          取消
        </Button>
        <Button
          variant="contained"
          color={rejecting ? 'error' : 'primary'}
          disabled={submitting}
          onClick={() => void handleConfirm()}
        >
          {submitting ? '提交中...' : rejecting ? '确认终止' : '确认通过'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
