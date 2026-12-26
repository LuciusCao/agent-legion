import type { ReleasePackage } from '../../api/releasePackages'
import { PackageIdCopyButton } from './PackageIdCopyButton'
import styles from './PackageIdentity.module.css'

export function PackageHistoryTitle({
  selected,
}: {
  selected: ReleasePackage | null | undefined
}) {
  return (
    <span className={styles.title}>
      <span id="package-history-title-text" className={styles.titleText}>
        {selected ? `发布包 #${selected.id}` : '包历史'}
      </span>
      {selected && <PackageIdCopyButton packageId={selected.id} />}
    </span>
  )
}
