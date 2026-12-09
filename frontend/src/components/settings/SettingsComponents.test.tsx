import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { BasicInfoSection } from './BasicInfoSection'

describe('BasicInfoSection', () => {
  const mockNameChange = vi.fn()
  const mockDescriptionChange = vi.fn()

  beforeEach(() => {
    mockNameChange.mockReset()
    mockDescriptionChange.mockReset()
  })

  function renderSection(saveError: string | null = null) {
    return render(
      <BasicInfoSection
        workspaceName="Test Workspace"
        workspaceDescription="描述"
        saveError={saveError}
        onNameChange={mockNameChange}
        onDescriptionChange={mockDescriptionChange}
      />
    )
  }

  it('edits the workspace name', () => {
    renderSection()

    fireEvent.change(screen.getByLabelText('Workspace 名称'), {
      target: { value: 'New Name' },
    })

    expect(mockNameChange).toHaveBeenCalledWith('New Name')
  })

  it('edits the workspace description', () => {
    renderSection()

    fireEvent.change(screen.getByLabelText('描述'), {
      target: { value: '新描述' },
    })

    expect(mockDescriptionChange).toHaveBeenCalledWith('新描述')
  })

  it('shows save error when provided', () => {
    renderSection('保存失败')

    expect(screen.getByText('保存失败')).toBeInTheDocument()
  })
})
