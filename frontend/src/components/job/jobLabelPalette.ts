import type { JobLabelColor, JobLabelDetail } from '../../api/jobLabels'
import type { JobSummary } from '../../types/jobTypes'

export interface JobLabelPaletteEntry {
  key: JobLabelColor
  name: string
  color: string
  background: string
  text: string
  border: string
}

export const JOB_LABEL_PALETTE: readonly JobLabelPaletteEntry[] = [
  {
    key: 'blue',
    name: '蓝色',
    color: '#1976d2',
    background: '#e8f1fb',
    text: '#0d47a1',
    border: '#90caf9',
  },
  {
    key: 'orange',
    name: '橙色',
    color: '#a15c00',
    background: '#fff4e0',
    text: '#654a00',
    border: '#ffcc80',
  },
  {
    key: 'green',
    name: '绿色',
    color: '#2e7d32',
    background: '#e8f5e9',
    text: '#1b5e20',
    border: '#a5d6a7',
  },
  {
    key: 'purple',
    name: '紫色',
    color: '#7b1fa2',
    background: '#f3e5f5',
    text: '#6a1b9a',
    border: '#ce93d8',
  },
  {
    key: 'red',
    name: '红色',
    color: '#ba1a1a',
    background: '#ffebee',
    text: '#9b1414',
    border: '#ef9a9a',
  },
  {
    key: 'teal',
    name: '青色',
    color: '#00796b',
    background: '#e0f2f1',
    text: '#00695c',
    border: '#80cbc4',
  },
  {
    key: 'pink',
    name: '粉色',
    color: '#ad1457',
    background: '#fce4ec',
    text: '#880e4f',
    border: '#f48fb1',
  },
  {
    key: 'brown',
    name: '棕色',
    color: '#6d4c41',
    background: '#efebe9',
    text: '#5d4037',
    border: '#bcaaa4',
  },
] as const

export const JOB_LABEL_TOUCH_TARGET_SX = {
  content: '""',
  position: 'absolute',
  width: 44,
  height: 44,
  left: '50%',
  top: '50%',
  transform: 'translate(-50%, -50%)',
} as const

export const JOB_LABEL_PERMISSION_MESSAGE =
  '当前为只读权限或编辑权限已被撤销，无法修改标签。'

export function jobLabelPaletteEntry(color: string): JobLabelPaletteEntry {
  return (
    JOB_LABEL_PALETTE.find((entry) => entry.key === color) ??
    JOB_LABEL_PALETTE[0]
  )
}

export function defaultJobLabelColor(labelCount: number): JobLabelColor {
  return JOB_LABEL_PALETTE[(labelCount * 3) % JOB_LABEL_PALETTE.length].key
}

export function jobLabelLength(name: string): number {
  return Array.from(name.trim()).length
}

export function isDuplicateJobLabelName(
  labels: readonly { id: string; name: string }[],
  name: string,
  excludeId?: string
): boolean {
  const canonical = name.trim()
  return Boolean(
    canonical &&
    labels.some((label) => label.id !== excludeId && label.name === canonical)
  )
}

export function getJobLabelDetails(job: JobSummary): JobLabelDetail[] {
  if (job.label_details) return job.label_details
  return (job.labels ?? []).map((name) => ({ id: '', name, color: 'blue' }))
}

export function jobHasLabel(
  job: JobSummary,
  labelId: string,
  name: string
): boolean {
  return getJobLabelDetails(job).some((label) =>
    labelId ? label.id === labelId : label.id === '' && label.name === name
  )
}
