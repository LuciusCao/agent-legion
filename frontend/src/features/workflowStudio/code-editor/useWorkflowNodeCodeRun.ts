import { useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import type { components } from '../../../generated/api'
import { useUiStore } from '../../../stores/uiStore'
import { isConflictError, nodeCodeErrorMessage } from './nodeCodeErrors'

type NodeCodeResponse = components['schemas']['WorkflowNodeCodeResponse']
type NodeCodeVersionResponse =
  components['schemas']['WorkflowNodeCodeVersionResponse']

export function useWorkflowNodeCodeRun({
  setData,
  reload,
  setError,
  onSuccess,
}: {
  setData: Dispatch<SetStateAction<NodeCodeResponse | null>>
  reload: () => void
  setError: (error: string) => void
  onSuccess: () => void
}) {
  const [busy, setBusy] = useState(false)
  const run = async (
    action: () => Promise<unknown>,
    success: string,
    errorForFn: (err: unknown) => string = nodeCodeErrorMessage,
    reloadOnConflict = false
  ) => {
    setBusy(true)
    setError('')
    try {
      await action()
      useUiStore.getState().showToast(success, 'success')
      onSuccess()
      reload()
    } catch (err) {
      setError(errorForFn(err))
      if (reloadOnConflict && isConflictError(err)) reload()
    } finally {
      setBusy(false)
    }
  }

  // #749：PUT 响应的 hash 同步回填，保存后立即发布不会使用旧 CAS 令牌。
  const runSavingDraft = (
    action: () => Promise<NodeCodeVersionResponse>,
    success: string
  ) =>
    run(async () => {
      const saved = await action()
      setData((prev) =>
        prev
          ? {
              ...prev,
              has_draft: true,
              draft_code: saved.code,
              draft_version: saved.version,
              draft_code_hash: saved.code_hash,
            }
          : prev
      )
    }, success)

  return { busy, run, runSavingDraft }
}
