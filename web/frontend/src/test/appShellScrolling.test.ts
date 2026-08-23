import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { describe, expect, it } from 'vitest'

function readStyleSheet(fileName: string) {
  return readFileSync(resolve(process.cwd(), 'src', 'styles', fileName), 'utf8')
}

describe('application shell scrolling contract', () => {
  it('constrains the shell to the viewport so the main content owns vertical scrolling', () => {
    const tokens = readStyleSheet('tokens.css')
    const appShell = readStyleSheet('app-shell.css')

    expect(tokens).toMatch(/body\s*{[^}]*overflow:\s*hidden;/s)
    expect(appShell).toMatch(/\.app-shell\s*{[^}]*\n\s*height:\s*100dvh;/s)
    expect(appShell).toMatch(/\.workspace-content\s*{[^}]*overflow:\s*auto;/s)
  })
})
