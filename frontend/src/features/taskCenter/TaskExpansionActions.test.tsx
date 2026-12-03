import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TaskExpansionActions } from './TaskExpansionActions'
import type { TaskCardModel } from './taskCardModel'

const card = {
  id: 'run-awaiting',
  kind: 'run-batch',
  status: 'awaiting',
  controllable: true,
} as TaskCardModel

const actions = {
  onConfirm: vi.fn(),
  onPause: vi.fn(),
  onCancel: vi.fn(),
}

describe('TaskExpansionActions controlsAllowed', () => {
  it('hides every write control for viewers while leaving archived readonly independent', () => {
    const { rerender } = render(
      <TaskExpansionActions
        card={card}
        readonly={false}
        controlsAllowed={false}
        actions={actions}
      />
    )
    expect(screen.queryByRole('button')).not.toBeInTheDocument()

    rerender(
      <TaskExpansionActions
        card={card}
        readonly={false}
        controlsAllowed
        actions={actions}
      />
    )
    expect(
      screen.getByRole('button', { name: '确认并创建' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '暂停' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消' })).toBeInTheDocument()

    rerender(
      <TaskExpansionActions
        card={card}
        readonly
        controlsAllowed
        actions={actions}
      />
    )
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})
