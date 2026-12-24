import { describe, expect, it } from 'vitest'
import { normalizePackageName, packageNameForCreation } from './packageName'

describe('package name normalization', () => {
  it('distinguishes omitted names from explicit blank names', () => {
    expect(packageNameForCreation(undefined)).toBeUndefined()
    expect(packageNameForCreation('')).toBeUndefined()
    expect(packageNameForCreation('  \u3000 ')).toBe('')
    expect(packageNameForCreation('  春季发布  ')).toBe('春季发布')
  })

  it('counts Unicode code points and rejects controls', () => {
    expect(normalizePackageName('\u{1F600}'.repeat(120))).toHaveLength(240)
    expect(() => normalizePackageName('\u{1F600}'.repeat(121))).toThrow('120')
    expect(() => normalizePackageName('bad\u0000name')).toThrow('控制字符')
    expect(() => normalizePackageName('bad\u007fname')).toThrow('控制字符')
  })
})
