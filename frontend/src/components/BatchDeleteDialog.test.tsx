import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { BatchDeleteDialog } from './BatchDeleteDialog'

describe('BatchDeleteDialog', () => {
  it('shows the selected count', () => {
    render(
      <BatchDeleteDialog
        open
        count={3}
        onClose={vi.fn()}
        onConfirm={vi.fn().mockResolvedValue(undefined)}
      />
    )
    expect(screen.getByText(/3/)).toBeInTheDocument()
  })

  it('calls onConfirm when the delete button is clicked', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    const onClose = vi.fn()

    render(
      <BatchDeleteDialog
        open
        count={2}
        onClose={onClose}
        onConfirm={onConfirm}
      />
    )

    await act(async () => {
      fireEvent.click(screen.getByText('删除'))
    })

    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it('calls onClose when the cancel button is clicked', () => {
    const onClose = vi.fn()
    const onConfirm = vi.fn().mockResolvedValue(undefined)

    render(
      <BatchDeleteDialog
        open
        count={1}
        onClose={onClose}
        onConfirm={onConfirm}
      />
    )

    fireEvent.click(screen.getByText('取消'))

    expect(onClose).toHaveBeenCalledOnce()
  })

  it('renders nothing when not open', () => {
    const { container } = render(
      <BatchDeleteDialog
        open={false}
        count={0}
        onClose={vi.fn()}
        onConfirm={vi.fn().mockResolvedValue(undefined)}
      />
    )
    expect(container.firstChild).toBeNull()
  })

  it('shows an indeterminate total instead of a loaded lower bound', async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined)
    render(
      <BatchDeleteDialog
        open
        count={12}
        countKnown={false}
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />
    )

    const dialog = screen.getByRole('dialog', { name: '确认删除' })
    expect(dialog).toHaveTextContent('总数待确认')
    expect(dialog).not.toHaveTextContent('12 个 job')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '删除' }))
    })
    expect(onConfirm).toHaveBeenCalledOnce()
  })

  it('blocks an unknown-zero filter deletion at the confirmation button', () => {
    const onConfirm = vi.fn()
    render(
      <BatchDeleteDialog
        open
        count={0}
        countKnown={false}
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('总数待确认')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('0 个 job')
    expect(screen.getByRole('button', { name: '删除' })).toBeDisabled()
    expect(onConfirm).not.toHaveBeenCalled()
  })
})
