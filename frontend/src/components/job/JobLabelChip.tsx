import { useRef, useState, type MouseEvent } from 'react'
import { Box, Button, Chip, IconButton, useMediaQuery } from '@mui/material'
import { Add, Cancel } from '@mui/icons-material'
import type { JobLabelDetail } from '../../api/jobLabels'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import { useJobLabels } from '../../hooks/useJobLabels'
import { jobLabelErrorMessage } from '../../api/jobLabels'
import { useUiStore } from '../../stores/uiStore'
import type { JobSummary } from '../../types/jobTypes'
import { JobLabelColorDot, JobLabelDialog } from './JobLabelDialog'
import {
  getJobLabelDetails,
  JOB_LABEL_TOUCH_TARGET_SX,
  jobLabelPaletteEntry,
} from './jobLabelPalette'

export interface JobLabelChipProps {
  label: JobLabelDetail
  fullName?: boolean
  compact?: boolean
  disabled?: boolean
  onRemove?: (event: MouseEvent<HTMLElement>) => void
  removeLabel?: string
}

export function JobLabelChip({
  label,
  fullName = false,
  compact = false,
  disabled = false,
  onRemove,
  removeLabel,
}: JobLabelChipProps) {
  const palette = jobLabelPaletteEntry(label.color)
  const accessibleName = `${label.name}，${palette.name}`
  return (
    <Chip
      size="small"
      variant="outlined"
      icon={<JobLabelColorDot color={label.color} />}
      title={accessibleName}
      aria-label={accessibleName}
      disabled={disabled}
      onDelete={onRemove}
      deleteIcon={
        onRemove ? (
          <IconButton aria-label={removeLabel ?? '移除标签'}>
            <Cancel />
          </IconButton>
        ) : undefined
      }
      label={label.name}
      sx={{
        height: fullName ? 'auto' : 24,
        minHeight: 24,
        maxWidth: fullName ? '100%' : compact ? 160 : 220,
        minWidth: fullName || !compact ? 0 : 64,
        flexShrink: fullName ? 0 : 1,
        color: palette.text,
        backgroundColor: palette.background,
        borderColor: palette.border,
        '& .MuiChip-icon': {
          flexShrink: 0,
          marginLeft: 1,
          marginRight: 0,
        },
        '& .MuiChip-label': {
          display: 'block',
          minWidth: 0,
          overflow: fullName ? 'visible' : 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: fullName ? 'normal' : 'nowrap',
          overflowWrap: 'anywhere',
          px: 1,
          py: fullName ? 0.5 : 0,
        },
        '& .MuiChip-deleteIcon': {
          color: palette.text,
          width: compact ? 44 : 24,
          height: compact ? 44 : 32,
          padding: 0,
          marginLeft: 0,
          marginRight: 0.5,
          position: 'relative',
          '& .MuiSvgIcon-root': { fontSize: compact ? 16 : 20 },
          '&::before': compact
            ? { content: 'none' }
            : JOB_LABEL_TOUCH_TARGET_SX,
        },
      }}
    />
  )
}

type JobLabelChipsProps = { job: JobSummary; workspaceId?: string }

export function JobLabelChips({ job, workspaceId }: JobLabelChipsProps) {
  const compact = useMediaQuery('(max-width:760px)')
  const access = useWorkspaceAccess(workspaceId, Boolean(workspaceId))
  const { removeAssociation } = useJobLabels(workspaceId)
  const showToast = useUiStore((state) => state.showToast)
  const [addOpen, setAddOpen] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const busyRef = useRef(false)
  const labels = getJobLabelDetails(job)
  const visible = labels.slice(0, compact ? 1 : 2)
  const overflow = labels.length - visible.length
  const canEdit = Boolean(workspaceId && access.canEdit)

  const handleRemove = async (label: JobLabelDetail) => {
    if (!workspaceId || !label.id || busyRef.current || !access.canEdit) return
    busyRef.current = true
    setBusyId(label.id)
    try {
      let refreshFailed = false
      const response = await removeAssociation(job.id, label, () => {
        refreshFailed = true
      })
      if (refreshFailed) {
        showToast(
          `已从当前任务移除“${label.name}”，但列表刷新失败，请重试刷新。`,
          'error'
        )
      } else {
        showToast(
          `已从当前任务移除“${label.name}”；标签目录和其他 ${response.label.job_count} 个关联均保留。`,
          'success'
        )
      }
    } catch (error) {
      showToast(jobLabelErrorMessage(error), 'error')
    } finally {
      busyRef.current = false
      setBusyId(null)
    }
  }

  return (
    <Box
      sx={{
        display: 'flex',
        flexWrap: 'nowrap',
        gap: compact ? 0.25 : 0.5,
        alignItems: 'center',
        minWidth: 0,
        minHeight: compact ? 44 : undefined,
        overflow: compact ? 'visible' : 'hidden',
        flex: compact ? 1 : '0 1 auto',
        position: 'relative',
        zIndex: 1,
      }}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      {visible.map((label) => (
        <JobLabelChip
          key={label.id || `legacy-${label.name}`}
          label={label}
          compact={compact}
          disabled={busyId === label.id}
          onRemove={
            canEdit && label.id
              ? (event) => {
                  event.stopPropagation()
                  void handleRemove(label)
                }
              : undefined
          }
          removeLabel={`从任务 ${job.title || job.source_id} 移除标签 ${label.name}；保留标签目录`}
        />
      ))}
      {overflow > 0 && (
        <Chip
          size="small"
          variant="outlined"
          title={labels.map((label) => label.name).join('、')}
          label={
            <span title={labels.map((label) => label.name).join('、')}>
              +{overflow}
            </span>
          }
        />
      )}
      {canEdit && (
        <Button
          size="small"
          startIcon={<Add />}
          sx={{
            minHeight: compact ? 44 : 24,
            height: compact ? 44 : undefined,
            minWidth: compact ? 44 : 64,
            width: compact ? 44 : 'auto',
            py: 0,
            px: compact ? 0 : 1,
            textTransform: 'none',
            flexShrink: 0,
            position: 'relative',
            '& .MuiButton-startIcon': { mr: compact ? 0 : 1 },
            '&::before': compact
              ? { content: 'none' }
              : JOB_LABEL_TOUCH_TARGET_SX,
          }}
          aria-label={`为任务 ${job.title || job.source_id} 添加标签`}
          onClick={(event) => {
            event.stopPropagation()
            setAddOpen(true)
          }}
        >
          {compact ? null : '添加标签'}
        </Button>
      )}
      {workspaceId && (
        <JobLabelDialog
          open={addOpen}
          workspaceId={workspaceId}
          jobs={[job]}
          visibleCount={1}
          canEdit={access.canEdit}
          onClose={() => setAddOpen(false)}
        />
      )}
    </Box>
  )
}
