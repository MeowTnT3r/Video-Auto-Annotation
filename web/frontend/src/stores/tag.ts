import { defineStore } from 'pinia'
import { ref } from 'vue'
import { tagsApi } from '@/api'
import type { Tag, TagCreate, TagUpdate } from '@/types'

export const useTagStore = defineStore('tag', () => {
  const tags = ref<Tag[]>([])
  const loading = ref(false)
  let listRequestVersion = 0

  async function fetchTags(activeOnly = false) {
    const requestVersion = ++listRequestVersion
    loading.value = true
    try {
      const { data } = await tagsApi.list(activeOnly)
      if (requestVersion !== listRequestVersion) return false
      tags.value = data.tags
      return true
    } catch (error: unknown) {
      if (requestVersion !== listRequestVersion) return false
      throw error
    } finally {
      if (requestVersion === listRequestVersion) loading.value = false
    }
  }

  function cancelPendingFetch() {
    listRequestVersion += 1
    loading.value = false
  }

  async function createTag(tagData: TagCreate) {
    const { data } = await tagsApi.create(tagData)
    tags.value.push(data)
    return data
  }

  async function updateTag(id: number, tagData: TagUpdate) {
    const { data } = await tagsApi.update(id, tagData)
    const idx = tags.value.findIndex((t) => t.id === id)
    if (idx !== -1) tags.value[idx] = data
    return data
  }

  async function deleteTag(id: number) {
    await tagsApi.delete(id)
    tags.value = tags.value.filter((t) => t.id !== id)
  }

  return { tags, loading, fetchTags, cancelPendingFetch, createTag, updateTag, deleteTag }
})
