import type { FailureCategoryState } from './useFailureCategories'

export function jobRerunSelectionReset(
  failure: FailureCategoryState,
  setFailedMode: (value: boolean) => void,
  setSelectedNodeKey: (key: string) => void,
  setForceRecompute: (value: boolean) => void
) {
  const changeFailedMode = (value: boolean) => {
    setForceRecompute(false)
    setFailedMode(value)
  }
  const changeSelectedNode = (key: string) => {
    setForceRecompute(false)
    setFailedMode(false)
    setSelectedNodeKey(key)
  }
  const failureWithReset = {
    ...failure,
    setSelection: (value: Parameters<typeof failure.setSelection>[0]) => {
      setForceRecompute(false)
      failure.setSelection(value)
    },
    setFromNodeKey: (value: string | null) => {
      setForceRecompute(false)
      failure.setFromNodeKey(value)
    },
  }
  return { changeFailedMode, changeSelectedNode, failureWithReset }
}
