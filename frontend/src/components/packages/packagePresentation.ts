import type { PackageShare } from '../../api/packageShares'

export function packageStatusLabel(status: string | null | undefined) {
  switch (status) {
    case 'ready':
      return '已完成'
    case 'ready_with_failures':
      return '部分完成'
    case 'building':
    case 'pending':
    case 'running':
      return '创建中'
    case 'failed':
      return '失败'
    case 'cancelled':
      return '已取消'
    case 'legacy':
      return 'Legacy'
    default:
      return status || '状态未知'
  }
}

export function shareStatusLabel(status: PackageShare['status']) {
  switch (status) {
    case 'ready':
      return '已分享'
    case 'copying':
    case 'pending':
      return '分享中'
    case 'failed':
      return '分享失败'
    default:
      return status
  }
}

export function shortHash(value: string | null | undefined) {
  if (!value) return '—'
  return value.length > 20 ? `${value.slice(0, 12)}…${value.slice(-8)}` : value
}
