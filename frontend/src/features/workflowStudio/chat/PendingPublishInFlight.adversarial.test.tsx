import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { WorkflowDraftPublishButton } from './WorkflowDraftPublishButton'
import { useAgentPublishNoticeStore } from '../shared/agentPublishNoticeStore'
import {
  makeStudioView,
  withStudioProviders,
} from '../shared/testStudioProviders'

beforeEach(() => {
  useAgentPublishNoticeStore.setState({
    pendingRequestId: 'req-1',
    reviewRequestId: null,
  })
})

it('does not open Agent review while a manual publish is in flight', () => {
  const requestPublish = vi.fn()
  const studio = {
    canPublish: false,
    createsRevision: false,
    publishing: true,
    validating: false,
    requestPublish,
  }
  render(
    withStudioProviders(
      studio,
      makeStudioView(),
      <WorkflowDraftPublishButton />
    )
  )
  const entry = screen.getByRole('button', { name: '保存 Agent 运行配置' })

  expect(entry).toBeDisabled()
  fireEvent.click(entry)

  expect(useAgentPublishNoticeStore.getState().reviewRequestId).toBeNull()
  expect(requestPublish).not.toHaveBeenCalled()
})
