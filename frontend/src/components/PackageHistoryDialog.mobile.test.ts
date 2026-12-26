import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(
  resolve(__dirname, 'packages/ReleasePackages.module.css'),
  'utf-8'
)
const component = readFileSync(
  resolve(__dirname, 'PackageHistoryDialog.tsx'),
  'utf-8'
)
const lifecycleCss = readFileSync(
  resolve(__dirname, 'packages/ReleasePackageLifecycle.module.css'),
  'utf-8'
)
const revokeCss = readFileSync(
  resolve(__dirname, 'packages/PackageShareTargets.module.css'),
  'utf-8'
)
const revokeComponent = readFileSync(
  resolve(__dirname, 'packages/RevokePackageShareDialog.tsx'),
  'utf-8'
)

describe('PackageHistoryDialog mobile layout', () => {
  it('uses a full-screen dialog and stacked detail actions', () => {
    expect(component).toContain("useMediaQuery('(max-width:600px)')")
    expect(component).toContain('fullScreen={compact}')
    const mobile = css.split('@media (max-width: 700px)')[1]
    expect(mobile).toContain('flex-direction: column')
    expect(mobile).toContain('min-height: 44px')
    expect(mobile).toContain('flex: 1 0 100%')
    expect(mobile).toContain('white-space: normal')
  })

  it('stacks list actions below the package with 44px touch targets', () => {
    const mobile = lifecycleCss.split('@media (max-width: 700px)')[1]
    expect(mobile).toContain('flex-direction: column')
    expect(mobile).toContain('justify-content: flex-end')
    expect(mobile).toContain('min-width: 44px')
    expect(mobile).toContain('min-height: 44px')
    expect(lifecycleCss).toContain('min-width: 0')
  })

  it('keeps revoke confirmation wide on desktop and full-screen single-column on mobile', () => {
    expect(revokeComponent).toContain('maxWidth="sm"')
    expect(revokeComponent).toContain('fullScreen={compact}')
    expect(revokeCss).toContain(
      'grid-template-columns: minmax(0, 1.15fr) minmax(220px, 0.85fr)'
    )
    const mobile = revokeCss.split('@media (max-width: 600px)')[1]
    expect(mobile).toContain('grid-template-columns: 1fr')
    expect(mobile).toContain('min-height: 44px')
  })

  it('keeps the revoke entry action at least 44px tall', () => {
    expect(revokeCss).toContain('.revokeButton')
    expect(revokeCss).toContain('min-height: 44px')
  })

  it('turns wide job and artifact tables into labelled narrow cards', () => {
    const mobile = css.split('@media (max-width: 700px)')[1]
    expect(mobile).toContain('content: attr(data-label)')
    expect(mobile).toContain(
      'grid-template-columns: minmax(96px, 34%) minmax(0, 1fr)'
    )
    expect(css).toContain('overflow-wrap: anywhere')
  })
})
