import { Box, FormControl, InputLabel, MenuItem, Select } from '@mui/material'
import { Check } from '@mui/icons-material'
import { useJobLabels } from '../../hooks/useJobLabels'
import { useJobStore } from '../../stores/jobStore'
import filterStyles from '../FilterControls.module.css'
import { JobLabelColorDot } from './JobLabelDialog'
import { jobLabelPaletteEntry } from './jobLabelPalette'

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
    count: facets ? (facets.label_counts?.[label.name] ?? 0) : label.job_count,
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
