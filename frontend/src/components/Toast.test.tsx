import { render, screen, act } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { Z_LAYERS } from '../lib/zLayers'
import { useUiStore } from '../stores/uiStore'
import { theme } from '../theme'
import Toast from './Toast'

describe('Toast', () => {
  it('renders nothing when toast is null', () => {
    useUiStore.setState({ toast: null })
    const { container } = render(<Toast />)
    expect(container.firstChild).toBeNull()
  })

  it('renders success toast message', () => {
    useUiStore.setState({ toast: { message: '操作成功', type: 'success' } })
    render(<Toast />)
    expect(screen.getByText('操作成功')).toBeInTheDocument()
  })

  it('renders error toast message', () => {
    useUiStore.setState({ toast: { message: '操作失败', type: 'error' } })
    render(<Toast />)
    expect(screen.getByText('操作失败')).toBeInTheDocument()
  })

  it('长通知使用保留完整文本的 MUI filled Alert', () => {
    const message =
      '已从当前任务移除“发布前复核\u{1F680}-国际化-é-\u{1F469}\u200D\u{1F4BB}-ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789”，但列表刷新失败，请重试刷新。'
    useUiStore.setState({ toast: { message, type: 'error' } })
    render(<Toast />)
    const toast = screen.getByRole('status')
    expect(toast).toHaveClass('MuiAlert-root', 'MuiAlert-filledError')
    expect(toast.querySelector('.MuiAlert-message')).toHaveTextContent(message)
  })

  it('层级取全局刻度：压过 Studio 抽屉栈、低于 MUI Modal（#818）', () => {
    useUiStore.setState({ toast: { message: '保存成功', type: 'success' } })
    render(<Toast />)
    const zIndex = Number(screen.getByRole('status').style.zIndex)
    expect(zIndex).toBe(Z_LAYERS.toast)
    expect(zIndex).toBeGreaterThan(Z_LAYERS.studioDrawerMax)
    expect(zIndex).toBeLessThan(theme.zIndex.modal)
  })

  it('auto-dismisses after 3 seconds', () => {
    vi.useFakeTimers()
    useUiStore.setState({ toast: { message: '稍等', type: 'success' } })
    render(<Toast />)
    expect(screen.getByText('稍等')).toBeInTheDocument()

    act(() => {
      vi.advanceTimersByTime(3000)
    })

    expect(screen.queryByText('稍等')).not.toBeInTheDocument()
    vi.useRealTimers()
  })
})
