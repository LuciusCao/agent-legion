import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { EntityDraftPublishButton } from './EntityDraftPublishButton'
import { RuntimeConfigApplyControl } from './RuntimeConfigApplyControl'
import { WorkflowDraftSaveButton } from './WorkflowDraftSaveButton'
import { useRuntimeCardSettlementStore } from './runtimeCardSettlement'
import type { StudioState } from '../shared/studioStateContext'
import { RuntimeConfigSaveButton } from '../inspector/RuntimeConfigSaveButton'
import { TestQueryProvider } from '../../../testing/testQueryClient'

const api = vi.hoisted(() => ({ publish: vi.fn(), versions: vi.fn() }))
const confirmations = new Map<string, () => void | Promise<void>>()
const closes = new Map<string, () => void>()

vi.mock('../../../components/ConfirmDialog', () => ({
  ConfirmDialog: (props: {
    open: boolean
    title: string
    onConfirm: () => void | Promise<void>
    onClose: () => void
  }) => {
    if (props.open) {
      confirmations.set(props.title, props.onConfirm)
      closes.set(props.title, props.onClose)
    }
    return null
  },
}))

vi.mock('../../../api', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  fetchWorkflowRuntimeVersions: api.versions,
}))

vi.mock('./EntityDraftPublishButtonActions', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  publishEntityDraft: api.publish,
}))

async function invoke(title: string) {
  const callback = confirmations.get(title)
  if (!callback) throw new Error(`missing confirmation: ${title}`)
  await act(async () => callback())
}

async function close(title: string) {
  const callback = closes.get(title)
  if (!callback) throw new Error(`missing close: ${title}`)
  await act(async () => callback())
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}

describe('message action cards reject stale confirmations', () => {
  beforeEach(() => {
    confirmations.clear()
    closes.clear()
    api.publish.mockReset().mockResolvedValue({})
    api.versions.mockReset()
    useRuntimeCardSettlementStore.setState({ settled: {} })
  })

  it('Workflow save does not switch from reviewed suggestion A to B', async () => {
    const applyA = vi.fn()
    const applyB = vi.fn()
    const view = render(
      <WorkflowDraftSaveButton
        onApply={applyA}
        identity="session-a:workflow-a"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
    view.rerender(
      <WorkflowDraftSaveButton
        onApply={applyB}
        identity="session-a:workflow-b"
      />
    )

    await invoke('保存 Workflow 草稿')

    expect(applyA).not.toHaveBeenCalled()
    expect(applyB).not.toHaveBeenCalled()
  })

  it('runtime apply does not switch from reviewed suggestion A to B', async () => {
    const saveRuntimeConfig = vi.fn(() => Promise.resolve(false))
    const studio = {
      runtimeSaving: false,
      saveRuntimeConfig,
    } as unknown as StudioState
    const view = render(
      <RuntimeConfigApplyControl
        studio={studio}
        draftYaml="session-a-suggestion"
        workspaceId="ws1"
        cardKey="session-a-card"
        savedKeys={['nodes.review.model']}
        identity="session-a:runtime-a"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '应用并生效' }))
    view.rerender(
      <RuntimeConfigApplyControl
        studio={studio}
        draftYaml="session-b-suggestion"
        workspaceId="ws1"
        cardKey="session-b-card"
        savedKeys={['nodes.review.model']}
        identity="session-b:runtime-b"
      />
    )

    await invoke('保存运行配置')

    expect(saveRuntimeConfig).not.toHaveBeenCalled()
  })

  it('inspector runtime save does not switch from reviewed content A to B', async () => {
    const saveA = vi.fn(() => Promise.resolve(true))
    const saveB = vi.fn(() => Promise.resolve(true))
    const view = render(
      <RuntimeConfigSaveButton
        disabled={false}
        saving={false}
        onSave={saveA}
        identity="workspace-a:node-a:content-a"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '保存运行配置' }))
    view.rerender(
      <RuntimeConfigSaveButton
        disabled={false}
        saving={false}
        onSave={saveB}
        identity="workspace-a:node-a:content-b"
      />
    )

    await invoke('保存运行配置')

    expect(saveA).not.toHaveBeenCalled()
    expect(saveB).not.toHaveBeenCalled()
  })

  it('invalidates the same content when the session changes', async () => {
    const apply = vi.fn()
    const view = render(
      <WorkflowDraftSaveButton onApply={apply} identity="session-a:shared" />
    )
    fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
    view.rerender(
      <WorkflowDraftSaveButton onApply={apply} identity="session-b:shared" />
    )

    await invoke('保存 Workflow 草稿')

    expect(apply).not.toHaveBeenCalled()
  })

  it('rejects a direct confirmation callback after cancellation', async () => {
    const apply = vi.fn()
    render(
      <WorkflowDraftSaveButton onApply={apply} identity="session-a:workflow" />
    )
    fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
    await close('保存 Workflow 草稿')

    await invoke('保存 Workflow 草稿')

    expect(apply).not.toHaveBeenCalled()
  })

  it('rejects a direct confirmation callback after the card unmounts', async () => {
    const apply = vi.fn()
    const view = render(
      <WorkflowDraftSaveButton onApply={apply} identity="session-a:workflow" />
    )
    fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
    view.unmount()

    await invoke('保存 Workflow 草稿')

    expect(apply).not.toHaveBeenCalled()
  })

  it('blocks a captured callback when the action becomes busy', async () => {
    const saveRuntimeConfig = vi.fn(() => Promise.resolve(true))
    const studio = {
      runtimeSaving: false,
      saveRuntimeConfig,
    } as unknown as StudioState
    const view = render(
      <RuntimeConfigApplyControl
        studio={studio}
        draftYaml="session-a"
        workspaceId="ws1"
        cardKey="card-a"
        savedKeys={[]}
        identity="session-a:runtime"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '应用并生效' }))
    view.rerender(
      <RuntimeConfigApplyControl
        studio={{ ...studio, runtimeSaving: true } as StudioState}
        draftYaml="session-a"
        workspaceId="ws1"
        cardKey="card-a"
        savedKeys={[]}
        identity="session-a:runtime"
      />
    )

    await invoke('保存运行配置')

    expect(saveRuntimeConfig).not.toHaveBeenCalled()
  })

  it('does not settle an in-flight result onto a replacement suggestion', async () => {
    const pending = deferred<boolean>()
    const saveRuntimeConfig = vi.fn(() => pending.promise)
    const studio = {
      runtimeSaving: false,
      saveRuntimeConfig,
    } as unknown as StudioState
    const view = render(
      <RuntimeConfigApplyControl
        studio={studio}
        draftYaml="session-a"
        workspaceId="ws1"
        cardKey="card-a"
        savedKeys={['nodes.review.model']}
        identity="session-a:runtime"
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '应用并生效' }))
    const callback = confirmations.get('保存运行配置')!
    const running = Promise.resolve(callback())
    await waitFor(() =>
      expect(saveRuntimeConfig).toHaveBeenCalledWith('session-a')
    )
    view.rerender(
      <RuntimeConfigApplyControl
        studio={studio}
        draftYaml="session-b"
        workspaceId="ws1"
        cardKey="card-b"
        savedKeys={['nodes.review.model']}
        identity="session-b:runtime"
      />
    )
    pending.resolve(true)
    await act(async () => {
      await running
    })

    expect(api.versions).not.toHaveBeenCalled()
    expect(
      useRuntimeCardSettlementStore.getState().settled['card-a']
    ).toBeUndefined()
    expect(
      useRuntimeCardSettlementStore.getState().settled['card-b']
    ).toBeUndefined()
  })

  it('code publish keeps the reviewed hash when suggestion A changes to B', async () => {
    const view = render(
      <TestQueryProvider>
        <EntityDraftPublishButton
          entityId="review"
          draftHash="session-a-hash"
          workspaceId="ws1"
        />
      </TestQueryProvider>
    )
    fireEvent.click(screen.getByRole('button', { name: '发布节点代码' }))
    view.rerender(
      <TestQueryProvider>
        <EntityDraftPublishButton
          entityId="review"
          draftHash="session-b-hash"
          workspaceId="ws1"
        />
      </TestQueryProvider>
    )

    await invoke('发布节点代码')

    expect(api.publish).toHaveBeenCalledWith({
      entityId: 'review',
      draftHash: 'session-a-hash',
      workspaceId: 'ws1',
    })
  })
})
