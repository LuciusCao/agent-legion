import { useRef, useState, type MouseEvent } from 'react'
import {
  Box,
  Button,
  Chip,
  FormControl,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  useMediaQuery,
} from '@mui/material'
import { Add, Cancel, Check } from '@mui/icons-material'
import type { JobLabelDetail } from '../../api/jobLabels'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import { useJobLabels } from '../../hooks/useJobLabels'
import { jobLabelErrorMessage } from '../../api/jobLabels'
import { useJobStore } from '../../stores/jobStore'
import { useUiStore } from '../../stores/uiStore'
import type { JobSummary } from '../../types/jobTypes'
import filterStyles from '../FilterControls.module.css'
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
        maxWidth: fullName ? '100%' : compact ? 120 : 220,
        minWidth: fullName || !compact ? 0 : 64,
        flexShrink: fullName ? 0 : 1,
        color: palette.text,
        backgroundColor: palette.background,
        borderColor: palette.border,
        '& .MuiChip-label': {
          display: 'block',
          overflow: fullName ? 'visible' : 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: fullName ? 'normal' : 'nowrap',
          overflowWrap: 'anywhere',
          px: compact ? 0 : undefined,
          py: fullName ? 0.5 : 0,
        },
        '& .MuiChip-deleteIcon': {
          color: palette.text,
          width: compact ? 14 : 24,
          height: compact ? 24 : 32,
          padding: 0,
          marginRight: compact ? 0 : undefined,
          position: 'relative',
          '& .MuiSvgIcon-root': { fontSize: compact ? 16 : 20 },
          '&::before': JOB_LABEL_TOUCH_TARGET_SX,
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
      const response = await removeAssociation(job.id, label)
      showToast(
        `已从当前任务移除“${label.name}”；标签目录和其他 ${response.label.job_count} 个关联均保留。`,
        'success'
      )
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
        gap: 0.5,
        alignItems: 'center',
        minWidth: 0,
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
            minHeight: 24,
            minWidth: compact ? 28 : 64,
            width: compact ? 28 : 'auto',
            py: 0,
            px: compact ? 0 : 1,
            textTransform: 'none',
            flexShrink: 0,
            position: 'relative',
            '& .MuiButton-startIcon': { mr: compact ? 0 : 1 },
            '&::before': JOB_LABEL_TOUCH_TARGET_SX,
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

type LabelFilterOption = {
  id: string
  name: string
  color: string
  count: number
}

function optionKey(id: string, name: string): string {
  return id ? `id:${id}` : `name:${name}`
}

export interface JobLabelFilterProps {
  workspaceId?: string
  valueId?: string | null
  value?: string | null
  className?: string
  onChange: (labelId: string | null, label: string | null) => void
}

export function JobLabelFilter({
  workspaceId,
  valueId,
  value,
  className,
  onChange,
}: JobLabelFilterProps) {
  const { data } = useJobLabels(workspaceId)
  const facets = useJobStore((state) => state.facets)
  const catalogLabels = data?.labels ?? []
  const catalogNames = new Set(catalogLabels.map((label) => label.name))
  const managed: LabelFilterOption[] = catalogLabels.map((label) => ({
    id: label.id,
    name: label.name,
    color: label.color,
    count: facets?.label_counts?.[label.name] ?? label.job_count,
  }))
  const legacy = Object.entries(facets?.label_colors ?? {})
    .filter(([name]) => !catalogNames.has(name))
    .map(([name, color]) => ({
      id: '',
      name,
      color,
      count: facets?.label_counts?.[name] ?? 0,
    }))
  const options = [...managed, ...legacy]
  const selectedKey = value ? optionKey(valueId ?? '', value) : ''
  if (
    value &&
    !options.some((option) => optionKey(option.id, option.name) === selectedKey)
  ) {
    options.push({ id: valueId ?? '', name: value, color: 'blue', count: 0 })
  }
  const renderContent = (option: LabelFilterOption, selected = false) => (
    <Box
      sx={{
        display: 'flex',
        alignItems: 'center',
        gap: 1,
        minWidth: 0,
        width: '100%',
      }}
    >
      <JobLabelColorDot color={option.color} />
      <Box
        component="span"
        sx={{
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
          flex: 1,
        }}
        title={option.name}
      >
        {option.name} ({option.count})
      </Box>
      {selected && <Check fontSize="small" aria-label="已选" />}
    </Box>
  )

  return (
    <FormControl
      size="small"
      className={`${filterStyles.filterControl} ${className ?? ''}`}
    >
      <InputLabel
        id="job-label-filter-label"
        shrink
        sx={{
          '&.MuiInputLabel-shrink': {
            transform: 'translate(12px, -9px) scale(1)',
          },
        }}
      >
        标签
      </InputLabel>
      <Select
        labelId="job-label-filter-label"
        value={selectedKey}
        label="标签"
        displayEmpty
        onChange={(event) => {
          const selected = options.find(
            (option) => optionKey(option.id, option.name) === event.target.value
          )
          onChange(selected?.id ?? null, selected?.name ?? null)
        }}
        MenuProps={{ PaperProps: { className: filterStyles.filterMenu } }}
        renderValue={(selected) => {
          const option = options.find(
            (candidate) => optionKey(candidate.id, candidate.name) === selected
          )
          return option ? (
            renderContent(option)
          ) : (
            <span className={filterStyles.filterPlaceholder}>全部标签</span>
          )
        }}
      >
        <MenuItem value="">全部标签</MenuItem>
        {options.map((option) => (
          <MenuItem
            key={optionKey(option.id, option.name)}
            value={optionKey(option.id, option.name)}
            title={`${option.name}，${jobLabelPaletteEntry(option.color).name}`}
            sx={{ maxWidth: 360 }}
          >
            {renderContent(
              option,
              optionKey(option.id, option.name) === selectedKey
            )}
          </MenuItem>
        ))}
      </Select>
    </FormControl>
  )
}
