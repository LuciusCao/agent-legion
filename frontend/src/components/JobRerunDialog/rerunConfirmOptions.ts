import type { FailureCategory } from '../../types/failureTypes'
import type { FailureCategorySelection } from './failureCategoryCounts'

export type JobRerunRequestOptions = {
  forceRecompute?: boolean
}

export type JobRerunConfirmArgs = [
  nodeKey: string | null,
  fromFailedNode: boolean,
  jobIds?: string[],
  failureCategory?: FailureCategory,
  fromNodeKey?: string,
  options?: JobRerunRequestOptions,
]

export function withRerunOptions(
  args: JobRerunConfirmArgs,
  options: JobRerunRequestOptions | undefined
): JobRerunConfirmArgs {
  if (!options) return args
  const padded = args.slice(0, 5) as JobRerunConfirmArgs
  while (padded.length < 5) padded.push(undefined)
  padded.push(options)
  return padded
}

export function failureCategoryConfirmArgs(
  selection: FailureCategorySelection,
  failedJobIds: string[],
  fromNodeKey: string | null,
  options: JobRerunRequestOptions | undefined
): JobRerunConfirmArgs {
  if (selection === 'all') return withRerunOptions([null, true], options)
  const args: JobRerunConfirmArgs = [null, true, failedJobIds, selection]
  if (fromNodeKey) args.push(fromNodeKey)
  return withRerunOptions(args, options)
}
