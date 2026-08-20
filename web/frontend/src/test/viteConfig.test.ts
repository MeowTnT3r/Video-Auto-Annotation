import { describe, expect, it } from 'vitest'

import { normalizeNaiveUiCssSource } from '../../vite.config'

describe('Naive UI CSS source normalization', () => {
  it('normalizes CSSR modules without changing ordinary application strings', () => {
    const cssSource = 'const css = `\n transition: \n color: red; \n`\n'
    const ordinarySource = 'const message = `status: \nnext; \n`\n'

    expect(
      normalizeNaiveUiCssSource(
        cssSource,
        'D:/app/node_modules/naive-ui/es/tag/src/styles/index.cssr.mjs',
      ),
    ).toBe('const css = `\n transition:\n color: red;\n`\n')
    expect(normalizeNaiveUiCssSource(ordinarySource, 'D:/app/src/messages.ts')).toBeNull()
  })
})
