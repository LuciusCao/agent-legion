import type { PackageShareLifecycleOperation } from '../../api/packageShares'
import { shortHash } from './packagePresentation'
import styles from './PackageShareTargets.module.css'

export function RevokePackageShareAudit({
  operation,
  intentGeneration,
  expired,
  remainingLabel,
}: {
  operation: PackageShareLifecycleOperation | null
  intentGeneration: number
  expired: boolean
  remainingLabel: string
}) {
  return (
    <aside className={styles.confirmProtection} aria-label="操作保护与审计">
      <div className={styles.protection}>
        <h5>操作保护与审计详情</h5>
        <dl>
          <dt>登录要求</dt>
          <dd>完整登录会话 + CSRF；Studio scoped token 不可提交</dd>
          <dt>Expected generation</dt>
          <dd>
            {operation?.expected_generation ?? intentGeneration}
            （服务端提交时重新校验）
          </dd>
          <dt>Payload hash</dt>
          <dd>
            <code>
              {operation ? shortHash(operation.payload_hash) : '正在读取…'}
            </code>
          </dd>
          <dt>确认有效期</dt>
          <dd>
            {operation
              ? expired
                ? '已过期'
                : `${remainingLabel}（5 分钟 TTL）`
              : '正在创建…'}
          </dd>
          <dt>幂等恢复</dt>
          <dd>同一请求键返回原回执；重复点击只提交一次</dd>
        </dl>
      </div>
    </aside>
  )
}
