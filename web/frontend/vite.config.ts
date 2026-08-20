import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'
import type { Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

function trimCssTemplateLineEndings(): Plugin {
  return {
    name: 'trim-css-template-line-endings',
    enforce: 'post',
    renderChunk(code) {
      return {
        code: code.replace(/([;:])[ \t]+(?=\r?\n)/g, '$1'),
        map: null,
      }
    },
  }
}

export default defineConfig({
  plugins: [vue(), trimCssTemplateLineEndings()],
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
