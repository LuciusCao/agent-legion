import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(
  resolve(__dirname, 'ReleaseManifestSection.module.css'),
  'utf-8'
)

describe('ReleaseManifestSection mobile layout', () => {
  it('stacks toolbar and footer actions on narrow screens', () => {
    expect(css).toContain('@media (max-width: 600px)')
    const mobile = css.split('@media (max-width: 600px)')[1]
    expect(mobile).toContain('flex-direction: column')
    expect(mobile).toContain('align-items: stretch')
    expect(mobile).toContain('width: 100%')
    expect(mobile).toContain('flex: 1 1 auto')
  })

  it('keeps long artifact names and action icons usable without overflow', () => {
    expect(css).toMatch(/\.artifactRow\s*\{[^}]*minmax\(0, 1fr\)/s)
    expect(css).toMatch(/\.artifactName\s*\{[^}]*min-width: 0/s)
    expect(css).toMatch(/\.artifactName code\s*\{[^}]*overflow-wrap: anywhere/s)
    expect(css).toMatch(/\.summary,\s*\n\.actions\s*\{[^}]*flex-wrap: wrap/s)
  })
})
