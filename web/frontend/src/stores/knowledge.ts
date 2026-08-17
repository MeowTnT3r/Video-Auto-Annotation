import { defineStore } from 'pinia'
import { ref } from 'vue'

import { knowledgeApi } from '@/api'
import type {
  GroupedKnowledgeSearchResult,
  KnowledgeSearchCriteria,
  KnowledgeSearchResponse,
  SearchSource,
} from '@/types'
import { apiErrorDetail, apiErrorStatus } from '@/utils/apiErrors'

export type KnowledgeSearchErrorKind = 'validation' | 'unavailable' | 'request'

function groupResults(response: KnowledgeSearchResponse): GroupedKnowledgeSearchResult[] {
  const groups = new Map<number, GroupedKnowledgeSearchResult>()

  for (const hit of response.results) {
    const existing = groups.get(hit.annotation_id)
    if (!existing) {
      groups.set(hit.annotation_id, {
        annotationId: hit.annotation_id,
        fileName: hit.file_name,
        relevance: hit.relevance,
        sources: [...hit.sources],
        hits: [hit],
      })
      continue
    }

    existing.hits.push(hit)
    existing.relevance = Math.max(existing.relevance, hit.relevance)
    existing.sources = Array.from(new Set<SearchSource>([...existing.sources, ...hit.sources]))
  }

  return Array.from(groups.values()).sort((left, right) => right.relevance - left.relevance)
}

export const useKnowledgeStore = defineStore('knowledge', () => {
  const response = ref<KnowledgeSearchResponse | null>(null)
  const results = ref<GroupedKnowledgeSearchResult[]>([])
  const loading = ref(false)
  const errorKind = ref<KnowledgeSearchErrorKind | null>(null)
  const errorDetail = ref<string | null>(null)
  let requestSequence = 0
  let controller: AbortController | null = null

  function cancel() {
    controller?.abort()
    controller = null
  }

  function reset() {
    requestSequence += 1
    cancel()
    response.value = null
    results.value = []
    loading.value = false
    errorKind.value = null
    errorDetail.value = null
  }

  async function search(criteria: KnowledgeSearchCriteria) {
    const sequence = ++requestSequence
    cancel()
    const requestController = new AbortController()
    controller = requestController
    loading.value = true
    errorKind.value = null
    errorDetail.value = null

    try {
      const { data } = await knowledgeApi.search(criteria, requestController.signal)
      if (sequence !== requestSequence) return
      response.value = data
      results.value = groupResults(data)
    } catch (error) {
      if (sequence !== requestSequence || requestController.signal.aborted) return
      response.value = null
      results.value = []
      errorDetail.value = apiErrorDetail(error)
      const status = apiErrorStatus(error)
      if (status === 422) {
        errorKind.value = 'validation'
      } else if (status === 503) {
        errorKind.value = 'unavailable'
      } else {
        errorKind.value = 'request'
      }
    } finally {
      if (sequence === requestSequence) {
        loading.value = false
        if (controller === requestController) controller = null
      }
    }
  }

  return { response, results, loading, errorKind, errorDetail, search, cancel, reset }
})
