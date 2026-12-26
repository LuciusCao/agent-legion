import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { PackageIdCopyButton } from './PackageIdCopyButton'

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('PackageIdCopyButton', () => {
  it('resets only its own feedback timer across consecutive copies', async () => {
    vi.useFakeTimers()
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    render(
      <>
        <PackageIdCopyButton packageId={7} />
        <PackageIdCopyButton packageId={8} />
      </>
    )
    const button = screen.getByRole('button', { name: '复制发布包编号 #7' })
    fireEvent.click(button)
    await act(async () => await Promise.resolve())
    fireEvent.click(screen.getByRole('button', { name: '复制发布包编号 #7' }))
    await act(async () => await Promise.resolve())
    expect(screen.getByText('已复制 #7')).toBeInTheDocument()
    expect(screen.queryByText('已复制 #8')).not.toBeInTheDocument()

    act(() => vi.advanceTimersByTime(1500))
    fireEvent.click(screen.getByRole('button', { name: '复制发布包编号 #7' }))
    await act(async () => await Promise.resolve())
    act(() => vi.advanceTimersByTime(1500))
    expect(screen.getByText('已复制 #7')).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(700))
    expect(screen.queryByText('已复制 #7')).not.toBeInTheDocument()
    expect(writeText).toHaveBeenCalledTimes(3)
  })

  it('offers a selectable value when clipboard access fails', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
    })
    document.execCommand = vi.fn(() => false)
    render(<PackageIdCopyButton packageId={9} />)

    fireEvent.click(screen.getByRole('button', { name: '复制发布包编号 #9' }))

    const input = await screen.findByRole('textbox', {
      name: '手动复制发布包编号 #9',
    })
    expect(input).toHaveValue('#9')
    expect(screen.getByText('复制失败，请手动选择 #9')).toBeInTheDocument()
  })
})
