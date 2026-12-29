import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(
  resolve(__dirname, 'JobDetailPage.module.css'),
  'utf-8'
)
const desktop = css.split('@media (max-width: 900px)')[0]
const mobile = css.split('@media (max-width: 900px)')[1]

describe('JobDetailPage responsive columns', () => {
  it('keeps the 70/30 columns above the narrow-screen breakpoint', () => {
    expect(desktop).toMatch(/\.left\s*\{[^}]*flex: 0 0 70%/s)
    expect(desktop).toMatch(/\.right\s*\{[^}]*flex: 0 0 30%/s)
  })

  it('uses one scrolling column through 900px', () => {
    expect(mobile).toMatch(
      /\.columns\s*\{[^}]*flex-direction: column[^}]*overflow-y: auto/s
    )
    expect(mobile).toMatch(
      /\.left,\s*\.right\s*\{[^}]*flex: 0 0 auto[^}]*overflow-y: visible/s
    )
  })
})
