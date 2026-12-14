import { useState } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ConfirmDialog } from './ConfirmDialog'

function DeferredConfirmation({
  onConfirm,
}: {
  onConfirm: () => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        打开操作
      </button>
      <ConfirmDialog
        open={open}
        title="保存代码草稿"
        confirmLabel="保存草稿"
        confirmColor="primary"
        onClose={() => setOpen(false)}
        onConfirm={onConfirm}
      >
        只保存未发布草稿，不改变已发布代码。
      </ConfirmDialog>
    </>
  )
}

describe('ConfirmDialog', () => {
  it('cancels without effects and restores focus after Escape', async () => {
    const user = userEvent.setup()
    const onConfirm = vi.fn(() => Promise.resolve())
    render(<DeferredConfirmation onConfirm={onConfirm} />)
    const trigger = screen.getByRole('button', { name: '打开操作' })
    await user.click(trigger)
    expect(screen.getByRole('dialog', { name: '保存代码草稿' })).toBeVisible()

    await user.keyboard('{Escape}')

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(trigger).toHaveFocus()
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('synchronizes double-click and in-flight close guards', async () => {
    let finish: (() => void) | undefined
    const onConfirm = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve
        })
    )
    render(<DeferredConfirmation onConfirm={onConfirm} />)
    fireEvent.click(screen.getByRole('button', { name: '打开操作' }))
    const confirm = screen.getByRole('button', { name: '保存草稿' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    expect(onConfirm).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '取消' })).toBeDisabled()

    await userEvent.keyboard('{Escape}')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    await act(async () => finish?.())
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '保存草稿' })).toBeEnabled()
    )
  })

  it('wraps long natural-language content without exposing protocol metadata', () => {
    render(<DeferredConfirmation onConfirm={() => Promise.resolve()} />)
    fireEvent.click(screen.getByRole('button', { name: '打开操作' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog.querySelector('.MuiDialogTitle-root')).toHaveStyle({
      overflowWrap: 'anywhere',
    })
    expect(dialog.querySelector('.MuiDialogContent-root')).toHaveStyle({
      overflowWrap: 'anywhere',
    })
    expect(dialog).not.toHaveTextContent(/payload|confirmation key|hash/i)
  })
})
