import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'
import type { Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

export function normalizeNaiveUiCssSource(code: string, id: string): string | null {
  const normalizedId = id.replaceAll('\\', '/')
  if (!normalizedId.includes('/node_modules/naive-ui/') || !normalizedId.includes('.cssr.')) {
    return null
  }
  return code.replace(/([;:])[ \t]+(?=\r?\n)/g, '$1')
}

function normalizeNaiveUiCssTemplates(): Plugin {
  return {
    name: 'normalize-naive-ui-css-templates',
    enforce: 'post',
    transform(code, id) {
      const normalizedCode = normalizeNaiveUiCssSource(code, id)
      if (normalizedCode === null) return null
      return {
        code: normalizedCode,
        map: null,
      }
    },
  }
}

export default defineConfig({
  plugins: [vue(), normalizeNaiveUiCssTemplates()],
  resolve: {
    alias: {
      '@': resolve(import.meta.dirname, 'src'),
    },
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            {
              name: 'initial-vendor',
              test: /node_modules[\\/]/,
              tags: ['$initial'],
              priority: 20,
            },
            {
              name: 'markdown',
              test: /node_modules[\\/](?:markdown-it|linkify-it|mdurl|uc\.micro)[\\/]/,
              priority: 10,
            },
          ],
        },
      },
    },
  },
  test: {
    environment: 'happy-dom',
    setupFiles: ['./src/test/setup.ts'],
    clearMocks: true,
  },
})
