import { useCallback, useState } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RuntimeConfigApplyControl } from './RuntimeConfigApplyControl'
import { RuntimeConfigSaveButton } from '../inspector/RuntimeConfigSaveButton'
import { useRuntimeCardSettlementStore } from './runtimeCardSettlement'
import type { StudioState } from '../shared/studioStateContext'

const api = vi.hoisted(() => ({ versions: vi.fn() }))
vi.mock('../../../api', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchWorkflowRuntimeVersions: api.versions,
}))

function deferred() {
  let resolve!: () => void
  const promise = new Promise<void>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

describe('runtime confirmation with live busy state', () => {
  beforeEach(() => {
    api.versions.mockReset().mockResolvedValue({ versions: [] })
    useRuntimeCardSettlementStore.setState({ settled: {} })
  })

  it('settles and closes after the real saving true → false transition', async () => {
    const pending = deferred()
    const save = vi.fn()

    function Harness() {
      const [saving, setSaving] = useState(false)
      const saveRuntimeConfig = useCallback(async (_yaml: string) => {
        save(_yaml)
        setSaving(true)
        await pending.promise
        setSaving(false)
        return true
      }, [])
      const studio = {
        runtimeSaving: saving,
        saveRuntimeConfig,
      } as unknown as StudioState
      return (
        <RuntimeConfigApplyControl
          studio={studio}
          draftYaml="reviewed-yaml"
          workspaceId="ws1"
          cardKey="card-a"
          savedKeys={['nodes.review.model']}
          identity="session-a:runtime-a"
        />
      )
    }

    render(<Harness />)
    fireEvent.click(screen.getByRole('button', { name: '应用并生效' }))
    fireEvent.click(screen.getByRole('button', { name: '保存并生效' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('reviewed-yaml'))
    expect(screen.getByRole('button', { name: '保存中…' })).toBeDisabled()

    await act(async () => pending.resolve())

    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: '保存运行配置' })).toBeNull()
    )
    expect(api.versions).toHaveBeenCalledWith('ws1')
    expect(
      useRuntimeCardSettlementStore.getState().settled['card-a']
    ).toMatchObject({
      version: null,
      savedKeys: ['nodes.review.model'],
    })
  })

  it('closes the inspector confirmation after saving resolves', async () => {
    const pending = deferred()
    const save = vi.fn()

    function Harness() {
      const [saving, setSaving] = useState(false)
      const onSave = useCallback(async () => {
        save()
        setSaving(true)
        await pending.promise
        setSaving(false)
        return true
      }, [])
      return (
        <RuntimeConfigSaveButton
          disabled={saving}
          saving={saving}
          onSave={onSave}
          identity="workspace-a:node-a:reviewed-yaml"
        />
      )
    }

    render(<Harness />)
    fireEvent.click(screen.getByRole('button', { name: '保存运行配置' }))
    fireEvent.click(screen.getByRole('button', { name: '保存并生效' }))
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1))

    await act(async () => pending.resolve())

    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: '保存运行配置' })).toBeNull()
    )
    expect(screen.getByRole('button', { name: '保存运行配置' })).toBeEnabled()
  })
})
