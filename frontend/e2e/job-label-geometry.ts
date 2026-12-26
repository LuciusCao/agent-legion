import { expect, type Locator, type Page } from '@playwright/test'

export async function expectSelectTextNoOverlap(page: Page, text: string) {
  const labelBox = await page.locator('#job-label-filter-label').boundingBox()
  const textBox = await page
    .locator('.MuiSelect-select[aria-labelledby="job-label-filter-label"]')
    .evaluate((root, expected) => {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
      let node = walker.nextNode()
      while (node) {
        if (node.textContent?.includes(expected)) {
          const range = document.createRange()
          range.selectNode(node)
          const rect = range.getBoundingClientRect()
          return {
            x: rect.x,
            y: rect.y,
            width: rect.width,
            height: rect.height,
          }
        }
        node = walker.nextNode()
      }
      return null
    }, text)
  expect(labelBox).not.toBeNull()
  expect(textBox).not.toBeNull()
  const overlaps =
    labelBox!.x < textBox!.x + textBox!.width &&
    labelBox!.x + labelBox!.width > textBox!.x &&
    labelBox!.y < textBox!.y + textBox!.height &&
    labelBox!.y + labelBox!.height > textBox!.y
  expect.soft(overlaps, JSON.stringify({ labelBox, textBox })).toBe(false)
}

export function chipLabelMetrics(locator: Locator) {
  return locator.evaluate((element) => {
    const chip = element.closest<HTMLElement>('.MuiChip-root')
    const container = chip?.parentElement
    const main = chip?.closest<HTMLElement>('[class*="main"]')
    const row = chip?.closest<HTMLElement>('[data-job]')
    const status = row?.querySelector<HTMLElement>('[class*="statusEnd"]')
    return {
      clientWidth: element.clientWidth,
      scrollWidth: element.scrollWidth,
      right: element.getBoundingClientRect().right,
      chipWidth: chip?.getBoundingClientRect().width,
      chipMaxWidth: chip ? getComputedStyle(chip).maxWidth : null,
      containerWidth: container?.getBoundingClientRect().width,
      mainWidth: main?.getBoundingClientRect().width,
      rowWidth: row?.getBoundingClientRect().width,
      statusWidth: status?.getBoundingClientRect().width,
    }
  })
}

export async function effectiveHitRect(locator: Locator) {
  await expect(locator.page().locator('.MuiBackdrop-root')).toHaveCount(0)
  const box = await locator.boundingBox()
  if (!box) throw new Error('Hit target has no layout box')
  return locator.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    const centerX = rect.left + rect.width / 2
    const centerY = rect.top + rect.height / 2
    const ownsPoint = (x: number, y: number) =>
      document.elementFromPoint(x, y)?.closest('button') === element
    if (!ownsPoint(centerX, centerY)) {
      const actual = document.elementFromPoint(centerX, centerY)
      throw new Error(
        `Hit target center ${centerX},${centerY} belongs to ${actual?.outerHTML.slice(0, 300) ?? 'no element'}`
      )
    }
    let left = centerX
    let right = centerX
    let top = centerY
    let bottom = centerY
    while (left > 0 && ownsPoint(left - 1, centerY)) left -= 1
    while (right < window.innerWidth - 1 && ownsPoint(right + 1, centerY))
      right += 1
    while (top > 0 && ownsPoint(centerX, top - 1)) top -= 1
    while (bottom < window.innerHeight - 1 && ownsPoint(centerX, bottom + 1))
      bottom += 1
    return {
      left,
      right: right + 1,
      top,
      bottom: bottom + 1,
      width: right - left + 1,
      height: bottom - top + 1,
    }
  })
}

export async function expectChipDotGeometry(locator: Locator) {
  const metrics = await locator.evaluate((chip) => {
    const dot =
      chip.querySelector<HTMLElement>('.MuiChip-icon') ??
      (chip.firstElementChild as HTMLElement | null)
    const label = chip.querySelector<HTMLElement>('.MuiChip-label')
    if (!dot || !label) throw new Error('Chip icon/label structure is missing')
    const range = document.createRange()
    range.selectNodeContents(label)
    const chipRect = chip.getBoundingClientRect()
    const dotRect = dot.getBoundingClientRect()
    const textRect = range.getBoundingClientRect()
    const style = getComputedStyle(chip)
    const borderLeft = Number.parseFloat(style.borderLeftWidth) || 0
    const borderRight = Number.parseFloat(style.borderRightWidth) || 0
    const borderTop = Number.parseFloat(style.borderTopWidth) || 0
    const borderBottom = Number.parseFloat(style.borderBottomWidth) || 0
    const dotStyle = getComputedStyle(dot)
    const labelStyle = getComputedStyle(label)
    return {
      hasMuiIconClass: dot.classList.contains('MuiChip-icon'),
      borderToDot: dotRect.left - chipRect.left - borderLeft,
      dotToText: textRect.left - dotRect.right,
      dotWidth: dotRect.width,
      dotFlexShrink: dotStyle.flexShrink,
      iconMarginRight: Number.parseFloat(dotStyle.marginRight) || 0,
      labelPaddingLeft: Number.parseFloat(labelStyle.paddingLeft) || 0,
      dotRightInset: chipRect.right - borderRight - dotRect.right,
      dotTopInset: dotRect.top - chipRect.top - borderTop,
      dotBottomInset: chipRect.bottom - borderBottom - dotRect.bottom,
    }
  })
  const detail = JSON.stringify(metrics)
  expect.soft(metrics.hasMuiIconClass, detail).toBe(true)
  expect.soft(metrics.borderToDot, detail).toBeGreaterThanOrEqual(4)
  expect.soft(metrics.dotToText, detail).toBeGreaterThanOrEqual(4)
  expect.soft(metrics.dotWidth, detail).toBeGreaterThanOrEqual(10)
  expect.soft(metrics.dotFlexShrink, detail).toBe('0')
  expect.soft(metrics.iconMarginRight, detail).toBeGreaterThanOrEqual(0)
  expect.soft(metrics.labelPaddingLeft, detail).toBeGreaterThanOrEqual(4)
  expect.soft(metrics.dotRightInset, detail).toBeGreaterThanOrEqual(0)
  expect.soft(metrics.dotTopInset, detail).toBeGreaterThanOrEqual(0)
  expect.soft(metrics.dotBottomInset, detail).toBeGreaterThanOrEqual(0)
}

export async function expectInlineDotSpacing(locator: Locator) {
  await expect
    .poll(async () => {
      const dot = locator.locator('.job-label-color-dot').first()
      return (await dot.boundingBox())?.width ?? 0
    })
    .toBeGreaterThanOrEqual(10)
  const metrics = await locator.evaluate((root) => {
    const dot = root.querySelector<HTMLElement>('.job-label-color-dot')
    const content = dot?.nextElementSibling
    if (!dot || !content)
      throw new Error('Label dot/content structure is missing')
    const dotRect = dot.getBoundingClientRect()
    const contentRect = content.getBoundingClientRect()
    return {
      dotToText: contentRect.left - dotRect.right,
      dotWidth: dotRect.width,
    }
  })
  const detail = JSON.stringify(metrics)
  expect.soft(metrics.dotToText, detail).toBeGreaterThanOrEqual(4)
  expect.soft(metrics.dotWidth, detail).toBeGreaterThanOrEqual(10)
}
