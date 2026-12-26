import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import type { JobActionBarProps } from '../job/JobActionBar'
import { CreateReleasePackageDialog } from './CreateReleasePackageDialog'

function renderDialog(onPackage: JobActionBarProps['onPackage']) {
  const onOpenHistory = vi.fn()
  render(
    <CreateReleasePackageDialog
      open
      count={3}
      onPackage={onPackage}
      onClose={vi.fn()}
      onOpenHistory={onOpenHistory}
    />
  )
  return onOpenHistory
}

describe('CreateReleasePackageDialog', () => {
  it('keeps the blank creation argument and shows a synchronous package id', async () => {
    const onPackage = vi.fn().mockResolvedValue({
      package_id: 17,
      package_status: 'ready',
      succeeded_count: 3,
      failed_count: 0,
      results: [],
    })
    const onOpenHistory = renderDialog(onPackage)

    fireEvent.click(screen.getByRole('button', { name: '创建发布包' }))

    expect(await screen.findByText('发布包 #17')).toBeInTheDocument()
    expect(onPackage).toHaveBeenCalledWith('')
    expect(screen.getByText('名称由服务端默认规则生成。')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '复制发布包编号 #17' })
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '下载' })
    ).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '查看包历史' }))
    expect(onOpenHistory).toHaveBeenCalledOnce()
  })

  it('shows the accepted package id without confusing it with retry lineage', async () => {
    const onPackage = vi.fn().mockResolvedValue({
      operation: {
        id: 'operation-202',
        kind: 'package',
        package_id: 23,
        retry_of_package_id: 99,
      },
    })
    renderDialog(onPackage)
    fireEvent.change(screen.getByLabelText('批次名（可选）'), {
      target: { value: '  春季 \u{1F600}  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: '创建发布包' }))

    expect(await screen.findByText('发布包 #23')).toBeInTheDocument()
    expect(screen.queryByText('发布包 #99')).not.toBeInTheDocument()
    expect(screen.getByText(/操作编号：operation-202/)).toBeInTheDocument()
    expect(onPackage).toHaveBeenCalledWith('  春季 \u{1F600}  ')
  })

  it('locks duplicate submissions while the first request is unresolved', async () => {
    let resolve: ((value: { package_id: number }) => void) | undefined
    const onPackage = vi.fn().mockReturnValue(
      new Promise((resolvePromise) => {
        resolve = resolvePromise
      })
    )
    renderDialog(onPackage)
    const submit = screen.getByRole('button', { name: '创建发布包' })
    fireEvent.click(submit)
    fireEvent.click(submit)
    expect(onPackage).toHaveBeenCalledOnce()
    expect(screen.getByRole('status')).toHaveTextContent('请勿重复提交')
    resolve?.({ package_id: 29 })
    expect(await screen.findByText('发布包 #29')).toBeInTheDocument()
  })
})
