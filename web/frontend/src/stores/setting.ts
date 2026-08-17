import { defineStore } from 'pinia'
import { ref } from 'vue'
import { settingsApi } from '@/api'
import type { Setting, SettingUpdate } from '@/types'

export const useSettingStore = defineStore('setting', () => {
  const settings = ref<Setting[]>([])
  const loading = ref(false)
  let latestFetch = 0

  async function fetchSettings(signal?: AbortSignal) {
    const request = ++latestFetch
    loading.value = true
    try {
      const { data } = await settingsApi.list(signal)
      if (request === latestFetch && !signal?.aborted) settings.value = data.settings
    } finally {
      if (request === latestFetch) loading.value = false
    }
  }

  async function updateSetting(key: string, value: string, signal?: AbortSignal) {
    const { data } = await settingsApi.update(key, { value }, signal)
    if (signal?.aborted) return data
    const idx = settings.value.findIndex((s) => s.key === key)
    if (idx !== -1) settings.value[idx] = data
    return data
  }

  async function testApiKey(signal?: AbortSignal) {
    const { data } = await settingsApi.testApiKey(signal)
    return data
  }

  async function testProvider(provider: string, signal?: AbortSignal) {
    const { data } = await settingsApi.testProvider(provider, signal)
    return data
  }

  function getValue(key: string): string {
    const s = settings.value.find((s) => s.key === key)
    return s?.value ?? ''
  }

  return { settings, loading, fetchSettings, updateSetting, testApiKey, testProvider, getValue }
})
