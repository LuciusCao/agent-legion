import { useEffect, useRef, useState } from 'react'
import {
  Alert,
  Box,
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
  Typography,
  useMediaQuery,
} from '@mui/material'
import { Add, Check } from '@mui/icons-material'
import {
  jobLabelErrorMessage,
  type BatchAddJobLabelRequest,
  type BatchAddJobLabelResponse,
  type JobLabelColor,
} from '../../api/jobLabels'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import { useJobLabels } from '../../hooks/useJobLabels'
import { toErrorMessage } from '../../lib/queryError'
import { useJobStore } from '../../stores/jobStore'
import type { JobSummary } from '../../types/jobTypes'
import batchStyles from './JobActionBarBatch.module.css'
import {
  defaultJobLabelColor,
  isDuplicateJobLabelName,
  JOB_LABEL_PALETTE,
  jobHasLabel,
  jobLabelLength,
  JOB_LABEL_PERMISSION_MESSAGE,
  jobLabelPaletteEntry,
} from './jobLabelPalette'

export function JobLabelColorDot({
  color,
  className,
}: {
  color: string
  className?: string
}) {
  return (
    <Box
      component="span"
      aria-hidden
      className={['job-label-color-dot', className].filter(Boolean).join(' ')}
      sx={{
        display: 'inline-block',
        width: 10,
        height: 10,
        borderRadius: '50%',
        backgroundColor: jobLabelPaletteEntry(color).color,
        flexShrink: 0,
      }}
    />
  )
}

export function JobLabelPalettePicker({
  value,
  disabled,
  onChange,
}: {
  value: JobLabelColor
  disabled?: boolean
  onChange: (color: JobLabelColor) => void
}) {
  return (
    <FormControl
      component="fieldset"
      disabled={disabled}
      fullWidth
      sx={{ mt: 2 }}
    >
      <FormLabel component="legend">标签颜色</FormLabel>
      <RadioGroup
        row
        value={value}
        onChange={(event) => onChange(event.target.value as JobLabelColor)}
        sx={{
          display: 'grid',
          gridTemplateColumns: {
            xs: 'repeat(2, minmax(0, 1fr))',
            sm: 'repeat(4, minmax(0, 1fr))',
          },
          gap: 1,
          mt: 1,
        }}
      >
        {JOB_LABEL_PALETTE.map((palette) => (
          <FormControlLabel
            key={palette.key}
            value={palette.key}
            control={<Radio sx={{ position: 'absolute', opacity: 0 }} />}
            label={
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                <JobLabelColorDot color={palette.key} />
                <span>{palette.name}</span>
                {value === palette.key && (
                  <Check fontSize="small" aria-label="已选" />
                )}
              </Box>
            }
            sx={{
              m: 0,
              px: 1,
              minHeight: 44,
              border: '1px solid',
              borderColor: value === palette.key ? palette.color : 'divider',
              borderRadius: 1,
              backgroundColor:
                value === palette.key ? palette.background : 'transparent',
              '& .MuiFormControlLabel-label': { flex: 1 },
            }}
          />
        ))}
      </RadioGroup>
    </FormControl>
  )
}

export interface JobLabelDialogProps {
  open: boolean
  workspaceId: string
  jobs: JobSummary[]
  visibleCount: number
  canEdit: boolean
  onClose: () => void
  onSuccess?: () => void | Promise<void>
}

export function JobLabelDialog(props: JobLabelDialogProps) {
  if (!props.open) return null
  return <JobLabelDialogContent {...props} />
}

function JobLabelDialogContent({
  workspaceId,
  jobs,
  visibleCount,
  canEdit,
  onClose,
  onSuccess,
}: JobLabelDialogProps) {
  const fullScreen = useMediaQuery('(max-width:760px)')
  const { data, addToJobs } = useJobLabels(workspaceId)
  const labels = data?.labels ?? []
  const [name, setName] = useState('')
  const [manualColor, setManualColor] = useState<JobLabelColor | null>(null)
  const color = manualColor ?? defaultJobLabelColor(labels.length)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [result, setResult] = useState<BatchAddJobLabelResponse | null>(null)
  const busyRef = useRef(false)
  const successRef = useRef<HTMLDivElement>(null)
  const length = jobLabelLength(name)
  const duplicate = isDuplicateJobLabelName(labels, name)
  const invalid = length === 0 || length > 80 || duplicate

  useEffect(() => {
    if (result) successRef.current?.focus()
  }, [result])
  const handleClose = () => {
    if (!busyRef.current) onClose()
  }
  const submit = async (request: Omit<BatchAddJobLabelRequest, 'job_ids'>) => {
    if (busyRef.current || !canEdit || result || jobs.length === 0) return
    busyRef.current = true
    setBusy(true)
    setError('')
    setRefreshError('')
    try {
      const response = await addToJobs({
        ...request,
        job_ids: jobs.map((job) => job.id),
      })
      setName('')
      setResult(response)
      try {
        await onSuccess?.()
      } catch (refreshFailure) {
        setRefreshError(
          `标签已保存，但列表刷新失败：${toErrorMessage(refreshFailure)}`
        )
      }
    } catch (submitFailure) {
      setError(jobLabelErrorMessage(submitFailure))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  return (
    <Dialog
      open
      onClose={handleClose}
      fullWidth
      fullScreen={fullScreen}
      maxWidth="sm"
      aria-labelledby="job-label-dialog-title"
      PaperProps={{ sx: { width: fullScreen ? '100%' : 560 } }}
    >
      <DialogTitle id="job-label-dialog-title">添加标签</DialogTitle>
      <DialogContent aria-busy={busy} sx={{ overflowWrap: 'anywhere' }}>
        <Typography color="text.secondary">
          {jobs.length === 1
            ? `${jobs[0].title || jobs[0].source_id} · 仅修改当前任务的标签关联`
            : `本次仅处理明确勾选的 ${jobs.length} 项；当前列表已加载 ${visibleCount} 项，不包含筛选全选或其他未加载任务。`}
        </Typography>
        {!canEdit && !result && (
          <Alert severity="info" sx={{ mt: 2 }}>
            {JOB_LABEL_PERMISSION_MESSAGE}
          </Alert>
        )}
        {error && (canEdit || error !== JOB_LABEL_PERMISSION_MESSAGE) && (
          <Alert severity="error" sx={{ mt: 2 }}>
            {error}
          </Alert>
        )}
        {result && (
          <Alert
            severity="success"
            ref={successRef}
            tabIndex={-1}
            sx={{ mt: 2 }}
          >
            标签“{result.label}”：新增 {result.added_count} 项 · 已有{' '}
            {result.existing_count} 项（共 {result.selected_count} 项）。
          </Alert>
        )}
        {refreshError && (
          <Alert severity="warning" sx={{ mt: 2 }}>
            {refreshError}
          </Alert>
        )}

        <Typography component="h3" variant="subtitle1" sx={{ mt: 2 }}>
          Workspace 已有标签
        </Typography>
        <Box sx={{ maxHeight: 280, overflow: 'auto', mt: 1 }}>
          {labels.length === 0 && (
            <Typography color="text.secondary">
              还没有标签，请在下方新建。
            </Typography>
          )}
          {labels.map((label) => {
            const allAssociated = jobs.every((job) =>
              jobHasLabel(job, label.id, label.name)
            )
            const palette = jobLabelPaletteEntry(label.color)
            return (
              <Box
                key={label.id}
                sx={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 1,
                  py: 1,
                  borderBottom: '1px solid',
                  borderColor: 'divider',
                }}
              >
                <Box sx={{ minWidth: 0, flex: 1 }}>
                  <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                    <JobLabelColorDot color={label.color} />
                    <Typography sx={{ overflowWrap: 'anywhere' }}>
                      {label.name}
                    </Typography>
                  </Box>
                  <Typography variant="caption" color="text.secondary">
                    {palette.name} · {label.job_count} 个关联任务
                  </Typography>
                </Box>
                <Button
                  size="small"
                  variant="outlined"
                  aria-label={`向所选任务添加标签 ${label.name}`}
                  sx={{ minHeight: 44 }}
                  disabled={
                    busy || !canEdit || allAssociated || Boolean(result)
                  }
                  onClick={() => void submit({ label_id: label.id })}
                >
                  {allAssociated ? '已添加' : '添加'}
                </Button>
              </Box>
            )
          })}
        </Box>

        <Box
          component="form"
          onSubmit={(event) => {
            event.preventDefault()
            if (!invalid) void submit({ label: name.trim(), color })
          }}
        >
          <Typography component="h3" variant="subtitle1" sx={{ mt: 3 }}>
            新建标签并添加
          </Typography>
          <TextField
            autoFocus
            fullWidth
            required
            label="标签名称"
            value={name}
            disabled={busy || !canEdit || Boolean(result)}
            onChange={(event) => setName(event.target.value)}
            error={length > 80 || duplicate}
            helperText={
              duplicate
                ? 'Workspace 中已存在精确同名标签，请改用唯一名称。'
                : `${length}/80 个字符；保存时去除首尾空白，大小写与 Unicode 形式保持原样。`
            }
            sx={{ mt: 2 }}
          />
          <JobLabelPalettePicker
            value={color}
            disabled={busy || !canEdit || Boolean(result)}
            onChange={setManualColor}
          />
          <DialogActions
            sx={{
              px: 0,
              flexDirection: { xs: 'column-reverse', sm: 'row' },
              gap: 1,
            }}
          >
            {result ? (
              <Button variant="contained" onClick={handleClose} disabled={busy}>
                完成
              </Button>
            ) : (
              <>
                <Button onClick={handleClose} disabled={busy}>
                  取消
                </Button>
                <Button
                  type="submit"
                  variant="contained"
                  disabled={busy || !canEdit || invalid || jobs.length === 0}
                >
                  {busy ? '添加中…' : '创建并添加'}
                </Button>
              </>
            )}
          </DialogActions>
        </Box>
      </DialogContent>
    </Dialog>
  )
}

export function JobLabelAction({
  jobs,
  workspaceId,
  loading,
  allMatching,
}: {
  jobs: JobSummary[]
  workspaceId?: string
  loading: boolean
  allMatching: boolean
}) {
  const access = useWorkspaceAccess(workspaceId)
  const visibleIds = useJobStore((state) => state.filteredJobIds)
  const selectedIds = useJobStore((state) => state.selectedIds)
  const [open, setOpen] = useState(false)
  const [targetJobs, setTargetJobs] = useState<JobSummary[]>([])
  const [targetVisibleCount, setTargetVisibleCount] = useState(0)
  if (!access.canEdit && !open) return null

  const visible = new Set(visibleIds)
  const eligibleJobs = jobs.filter(
    (job) => visible.has(job.id) && selectedIds.has(job.id)
  )
  const disabledReason = !access.canEdit
    ? '当前为只读权限或编辑权限已被撤销。'
    : allMatching
      ? '筛选全选不能用于添加标签，请改为逐项勾选当前列表中的任务。'
      : loading
        ? '批量操作进行中，请等待完成后再试。'
        : eligibleJobs.length === 0
          ? '请在当前列表中明确勾选任务。'
          : eligibleJobs.length > 500
            ? '一次最多为 500 个任务添加标签，请分批操作。'
            : !workspaceId
              ? 'Workspace 尚未就绪。'
              : ''

  return (
    <>
      <Button
        variant="outlined"
        className={batchStyles.mainAction}
        startIcon={<Add />}
        disabled={Boolean(disabledReason)}
        title={disabledReason || '为当前列表中明确勾选的任务添加标签'}
        onClick={() => {
          setTargetJobs(eligibleJobs)
          setTargetVisibleCount(visibleIds.length)
          setOpen(true)
        }}
      >
        添加标签
      </Button>
      {workspaceId && (
        <JobLabelDialog
          open={open}
          workspaceId={workspaceId}
          jobs={targetJobs}
          visibleCount={targetVisibleCount}
          canEdit={access.canEdit}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  )
}
