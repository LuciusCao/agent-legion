import { StrictMode } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { WorkflowDraftSaveButton } from './WorkflowDraftSaveButton'

function openWorkflowConfirmation() {
  fireEvent.click(screen.getByRole('button', { name: '保存 Workflow 草稿' }))
  return screen.getByRole('dialog', { name: '保存 Workflow 草稿' })
}

describe('frozen confirmation application lifecycle', () => {
  it('opens normally without StrictMode', () => {
    render(
      <WorkflowDraftSaveButton
        onApply={vi.fn()}
        identity="session-a:workflow-a"
      />
    )

    expect(openWorkflowConfirmation()).toBeVisible()
  })

  it('opens, confirms, and closes under the application StrictMode', async () => {
    const apply = vi.fn()
    render(
      <StrictMode>
        <WorkflowDraftSaveButton
          onApply={apply}
          identity="session-a:workflow-a"
        />
      </StrictMode>
    )

    expect(openWorkflowConfirmation()).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))

    await waitFor(() => expect(apply).toHaveBeenCalledTimes(1))
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: '保存 Workflow 草稿' })
      ).toBeNull()
    )
  })
})
