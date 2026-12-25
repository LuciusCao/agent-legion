import { useRef, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  TextField,
  Typography,
  useMediaQuery,
} from '@mui/material'
import { Add, ArrowBack, Delete, Edit, Settings } from '@mui/icons-material'
import {
  jobLabelErrorMessage,
  type JobLabelColor,
  type JobLabelRecord,
} from '../../api/jobLabels'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import { useJobLabels } from '../../hooks/useJobLabels'
import { JobLabelRefreshAlert } from '../../hooks/jobLabelMutationRefresh'
import { JobLabelChip } from './JobLabelChip'
import { JobLabelPalettePicker } from './JobLabelDialog'
import {
  defaultJobLabelColor,
  isDuplicateJobLabelName,
  jobLabelLength,
  JOB_LABEL_PERMISSION_MESSAGE,
  jobLabelPaletteEntry,
} from './jobLabelPalette'

type View = 'list' | 'create' | 'edit' | 'delete'

export interface JobLabelManagementDialogProps {
  open: boolean
  workspaceId: string
  canEdit: boolean
  onClose: () => void
}

export function JobLabelManagementDialog(props: JobLabelManagementDialogProps) {
  if (!props.open) return null
  return <JobLabelManagementContent {...props} />
}

function JobLabelManagementContent({
  workspaceId,
  canEdit,
  onClose,
}: JobLabelManagementDialogProps) {
  const fullScreen = useMediaQuery('(max-width:760px)')
  const {
    data,
    createLabel,
    updateLabel,
    deleteLabel,
    retryRefresh,
    refreshError,
    onRefreshError,
  } = useJobLabels(workspaceId)
  const labels = data?.labels ?? []
  const [view, setView] = useState<View>('list')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [manualColor, setManualColor] = useState<JobLabelColor | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [focusId, setFocusId] = useState<string | null>(null)
  const busyRef = useRef(false)
  const selected = labels.find((label) => label.id === selectedId) ?? null
  const color =
    manualColor ?? selected?.color ?? defaultJobLabelColor(labels.length)
  const length = jobLabelLength(name)
  const duplicate = isDuplicateJobLabelName(
    labels,
    name,
    view === 'edit' ? (selectedId ?? undefined) : undefined
  )
  const invalid = length === 0 || length > 80 || duplicate

  const missingSelected = Boolean(
    data && selectedId && (view === 'edit' || view === 'delete') && !selected
  )
  const displayedView: View = missingSelected ? 'list' : view
  const displayedError = missingSelected
    ? '该标签已被其他用户删除，目录已刷新。'
    : error

  const openForm = (nextView: 'create' | 'edit', label?: JobLabelRecord) => {
    setSelectedId(label?.id ?? null)
    setName(label?.name ?? '')
    setManualColor(label?.color ?? null)
    setError('')
    setNotice('')
    setView(nextView)
  }
  const showList = (message = '', id: string | null = null) => {
    setView('list')
    setNotice(message)
    setError('')
    setFocusId(id)
  }
  const handleClose = () => {
    if (!busyRef.current) onClose()
  }
  const save = async () => {
    if (busyRef.current || !canEdit || invalid) return
    busyRef.current = true
    setBusy(true)
    setError('')
    onRefreshError(null)
    try {
      if (view === 'edit' && selected) {
        const response = await updateLabel(
          selected.id,
          {
            name: name.trim(),
            color,
          },
          onRefreshError
        )
        showList(
          `已更新“${response.name}”，${response.job_count} 个关联任务已同步。`,
          response.id
        )
      } else if (view === 'create') {
        const response = await createLabel(
          { name: name.trim(), color },
          onRefreshError
        )
        showList(`已创建“${response.name}”，当前关联 0 个任务。`, response.id)
      }
    } catch (saveFailure) {
      setError(jobLabelErrorMessage(saveFailure))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }
  const confirmDelete = async () => {
    if (busyRef.current || !canEdit || !selected) return
    busyRef.current = true
    setBusy(true)
    setError('')
    onRefreshError(null)
    try {
      const response = await deleteLabel(selected, onRefreshError)
      showList(
        `已删除“${selected.name}”并移除 ${response.removed_job_count} 个关联；全部任务均保留。`
      )
    } catch (deleteFailure) {
      setError(jobLabelErrorMessage(deleteFailure))
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const title =
    displayedView === 'list'
      ? '管理标签'
      : displayedView === 'delete'
        ? '删除标签并移除全部关联？'
        : displayedView === 'edit'
          ? '编辑标签'
          : '新建标签'
  return (
    <Dialog
      open
      onClose={handleClose}
      fullWidth
      fullScreen={fullScreen}
      maxWidth="sm"
      aria-labelledby="job-label-management-title"
      PaperProps={{
        sx: {
          width: fullScreen ? '100%' : 600,
          maxWidth: fullScreen ? '100%' : 600,
        },
      }}
    >
      <DialogTitle id="job-label-management-title">{title}</DialogTitle>
      <DialogContent aria-busy={busy} sx={{ overflowWrap: 'anywhere' }}>
        {!canEdit && (
          <Alert severity="info" sx={{ mb: 2 }}>
            {JOB_LABEL_PERMISSION_MESSAGE}
          </Alert>
        )}
        {displayedError &&
          (canEdit || displayedError !== JOB_LABEL_PERMISSION_MESSAGE) && (
            <Alert severity="error" sx={{ mb: 2 }}>
              {displayedError}
            </Alert>
          )}
        <JobLabelRefreshAlert
          error={refreshError}
          onRetry={retryRefresh}
          sx={{ mb: 2 }}
        />
        {notice && displayedView === 'list' && (
          <Alert severity="success" sx={{ mb: 2 }}>
            {notice}
          </Alert>
        )}

        {displayedView === 'list' && (
          <>
            <Alert severity="info" sx={{ mb: 2 }}>
              编辑名称或颜色会同步全部关联任务。删除标签会移除整个 Workspace
              的关联，但不会删除任何任务。
            </Alert>
            <Box
              sx={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: 1,
                mb: 1,
              }}
            >
              <Typography component="h3" variant="subtitle1">
                全部标签（{labels.length}）
              </Typography>
              <Button
                startIcon={<Add />}
                variant="outlined"
                disabled={!canEdit || busy}
                onClick={() => openForm('create')}
              >
                新建标签
              </Button>
            </Box>
            {labels.length === 0 && (
              <Typography color="text.secondary">
                此 Workspace 还没有标签。
              </Typography>
            )}
            <Box sx={{ maxHeight: 520, overflow: 'auto' }}>
              {labels.map((label) => (
                <Box
                  key={label.id}
                  sx={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 1,
                    py: 1.25,
                    borderBottom: '1px solid',
                    borderColor: 'divider',
                  }}
                >
                  <Box sx={{ minWidth: 0, flex: 1 }}>
                    <JobLabelChip label={label} fullName />
                    <Typography
                      variant="caption"
                      color="text.secondary"
                      sx={{ display: 'block', mt: 0.5 }}
                    >
                      {jobLabelPaletteEntry(label.color).name} ·{' '}
                      {label.job_count} 个关联任务
                    </Typography>
                  </Box>
                  <IconButton
                    aria-label={`编辑标签 ${label.name}，${label.job_count} 个关联任务`}
                    title="编辑名称和颜色"
                    sx={{ width: 44, height: 44 }}
                    disabled={!canEdit || busy}
                    autoFocus={focusId === label.id}
                    onClick={() => openForm('edit', label)}
                  >
                    <Edit />
                  </IconButton>
                  <IconButton
                    aria-label={`删除标签 ${label.name} 并移除全部 ${label.job_count} 个关联`}
                    title="Workspace 级删除"
                    sx={{ width: 44, height: 44 }}
                    color="error"
                    disabled={!canEdit || busy}
                    onClick={() => {
                      setSelectedId(label.id)
                      setError('')
                      setNotice('')
                      setView('delete')
                    }}
                  >
                    <Delete />
                  </IconButton>
                </Box>
              ))}
            </Box>
            <DialogActions sx={{ px: 0, pt: 2 }}>
              <Button variant="contained" onClick={handleClose} disabled={busy}>
                完成
              </Button>
            </DialogActions>
          </>
        )}

        {(displayedView === 'create' || displayedView === 'edit') && (
          <Box
            component="form"
            onSubmit={(event) => {
              event.preventDefault()
              void save()
            }}
          >
            <Button
              startIcon={<ArrowBack />}
              disabled={busy}
              onClick={() => showList('', selectedId)}
            >
              返回标签列表
            </Button>
            <Box sx={{ my: 2 }}>
              <JobLabelChip
                label={{
                  id: selectedId ?? 'preview',
                  name: name || '标签预览',
                  color,
                }}
                fullName
              />
            </Box>
            {view === 'edit' && selected && (
              <Alert severity="info" sx={{ mb: 2 }}>
                保存后，当前标签的 {selected.job_count}{' '}
                个关联任务会同步显示新名称和颜色，其他标签不受影响。
              </Alert>
            )}
            <TextField
              autoFocus
              fullWidth
              required
              label="标签名称"
              value={name}
              disabled={!canEdit || busy}
              onChange={(event) => setName(event.target.value)}
              error={length > 80 || duplicate}
              helperText={
                duplicate
                  ? 'Workspace 中已存在精确同名标签；当前标签及其关联尚未修改。'
                  : `${length}/80 个字符；保存时去除首尾空白，精确同名不能保存。`
              }
            />
            <JobLabelPalettePicker
              value={color}
              disabled={!canEdit || busy}
              onChange={setManualColor}
            />
            <DialogActions
              sx={{
                px: 0,
                pt: 3,
                flexDirection: { xs: 'column-reverse', sm: 'row' },
                gap: 1,
              }}
            >
              <Button disabled={busy} onClick={() => showList('', selectedId)}>
                取消
              </Button>
              <Button
                type="submit"
                variant="contained"
                disabled={!canEdit || busy || invalid}
              >
                {busy ? '保存中…' : view === 'edit' ? '保存修改' : '创建标签'}
              </Button>
            </DialogActions>
          </Box>
        )}

        {displayedView === 'delete' && selected && (
          <>
            <Typography color="error" sx={{ mb: 2 }}>
              这是 Workspace 级删除：将删除“{selected.name}”，并移除全部{' '}
              {selected.job_count} 个任务关联。
            </Typography>
            <JobLabelChip label={selected} fullName />
            <Box
              sx={{
                display: 'grid',
                gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' },
                gap: 2,
                mt: 2,
              }}
            >
              <Box
                sx={{
                  p: 2,
                  border: '1px solid',
                  borderColor: 'error.light',
                  borderRadius: 1,
                }}
              >
                <Typography variant="subtitle2">删除后会发生什么</Typography>
                <ul>
                  <li>删除这个标签定义</li>
                  <li>移除 {selected.job_count} 个任务上的此标签关联</li>
                  <li>清除对应的当前标签筛选</li>
                </ul>
              </Box>
              <Box
                sx={{
                  p: 2,
                  border: '1px solid',
                  borderColor: 'divider',
                  borderRadius: 1,
                }}
              >
                <Typography variant="subtitle2">哪些内容会保留</Typography>
                <ul>
                  <li>全部任务及执行结果</li>
                  <li>其他标签及其名称、颜色和关联</li>
                  <li>标签目录中未删除的定义</li>
                </ul>
              </Box>
            </Box>
            <Alert severity="warning" sx={{ mt: 2 }}>
              删除标签不会删除任务。若只想整理一个任务，请使用该任务标签 chip
              上的 ×。
            </Alert>
            <DialogActions
              sx={{
                px: 0,
                pt: 2,
                flexDirection: { xs: 'column-reverse', sm: 'row' },
                gap: 1,
              }}
            >
              <Button
                autoFocus
                variant="outlined"
                disabled={busy}
                onClick={() => showList('', selected.id)}
              >
                取消
              </Button>
              <Button
                variant="contained"
                color="error"
                disabled={!canEdit || busy}
                onClick={() => void confirmDelete()}
              >
                {busy
                  ? '删除中…'
                  : selected.job_count
                    ? `删除标签并移除 ${selected.job_count} 个关联`
                    : '删除标签（0 个关联）'}
              </Button>
            </DialogActions>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

export function JobLabelManagementAction({
  workspaceId,
}: {
  workspaceId?: string
}) {
  const access = useWorkspaceAccess(workspaceId, Boolean(workspaceId))
  const [open, setOpen] = useState(false)
  if (!access.canEdit && !open) return null
  return (
    <>
      <Button
        size="small"
        variant="outlined"
        startIcon={<Settings />}
        disabled={!workspaceId}
        onClick={() => setOpen(true)}
      >
        管理标签
      </Button>
      {workspaceId && (
        <JobLabelManagementDialog
          open={open}
          workspaceId={workspaceId}
          canEdit={access.canEdit}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  )
}
