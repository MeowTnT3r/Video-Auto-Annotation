import axe, { type RunOptions } from 'axe-core'

const happyDomOptions: RunOptions = {
  rules: { 'color-contrast': { enabled: false } },
}

export async function accessibilityViolationIds(root: Element, checkColorContrast = false) {
  const report = checkColorContrast
    ? await axe.run(root)
    : await axe.run(root, happyDomOptions)
  return report.violations.map((violation) => violation.id)
}
