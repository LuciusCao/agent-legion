import type { JobSummary } from '../../types'
import { canPauseJob, canResumeJob } from '../jobActionEligibility'

export type BatchExecutionModel = {
  eligibilityKnown: boolean
  empty: boolean
  pauseCount: number
  resumeCount: number
  otherCount: number
  split: boolean
  mainKind: 'pause' | 'resume'
  disabled: boolean
  label: string
  hint: string
}

type BatchExecutionModelInput = {
  jobs: JobSummary[]
  selectedCount: number
  allMatching: boolean
  allMatchingJobsLoaded: boolean | null | undefined
  allMatchingCountKnown: boolean | null | undefined
  loading: boolean
}

export function buildBatchExecutionModel({
  jobs,
  selectedCount,
  allMatching,
  allMatchingJobsLoaded,
  allMatchingCountKnown,
  loading,
}: BatchExecutionModelInput): BatchExecutionModel {
  const eligibilityKnown = allMatching
    ? allMatchingJobsLoaded === true
    : jobs.length === selectedCount
  const pauseCount = jobs.filter(canPauseJob).length
  const resumeCount = jobs.filter(canResumeJob).length
  const otherCount = Math.max(0, jobs.length - pauseCount - resumeCount)
  const empty = eligibilityKnown && selectedCount === 0
  const noExecution = eligibilityKnown && pauseCount + resumeCount === 0
  const split = !eligibilityKnown || (pauseCount > 0 && resumeCount > 0)
  const mainKind =
    eligibilityKnown && pauseCount === 0 && resumeCount > 0 ? 'resume' : 'pause'
  const unknownTotal = allMatching && allMatchingCountKnown === false
  let hint: string
  if (loading) hint = '批量操作进行中，请等待完成后再试。'
  else if (empty) hint = '请先选择至少一个任务。'
  else if (noExecution)
    hint =
      '暂停 / 恢复不可用：所选任务均为终态或需走其他流程，没有可暂停或可恢复项。'
  else if (!eligibilityKnown)
    hint = `选择包含未加载任务，暂停 / 恢复资格由服务端逐项判定${unknownTotal ? '，筛选总数待确认' : ''}；不符合条件的任务会跳过并记录原因。`
  else if (split)
    hint = `可暂停 ${pauseCount} 项 · 可恢复 ${resumeCount} 项 · 其他 ${otherCount} 项；每次只提交一个方向，服务端仍会逐项复核。`
  else if (mainKind === 'resume')
    hint = `可恢复 ${resumeCount} 项${otherCount > 0 ? ` · 其他 ${otherCount} 项将跳过` : ''}。`
  else
    hint = `可暂停 ${pauseCount} 项${otherCount > 0 ? ` · 其他 ${otherCount} 项将跳过` : ''}。`

  return {
    eligibilityKnown,
    empty,
    pauseCount,
    resumeCount,
    otherCount,
    split,
    mainKind,
    disabled: loading || empty || noExecution,
    label: noExecution
      ? '暂停 / 恢复'
      : mainKind === 'resume'
        ? '恢复'
        : '暂停',
    hint,
  }
}
