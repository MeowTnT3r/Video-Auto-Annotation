import { defineStore } from 'pinia'
import { ref } from 'vue'

import { annotationsApi, knowledgeApi } from '@/api'
import type {
  GroupedKnowledgeSearchResult,
  KnowledgeSearchCriteria,
  KnowledgeSearchResponse,
  SearchSource,
  VideoAnnotation,
} from '@/types'
import { apiErrorDetail, apiErrorStatus } from '@/utils/apiErrors'

export type KnowledgeSearchErrorKind = 'validation' | 'unavailable' | 'request'

const DETAIL_REQUEST_LIMIT = 4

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
  const annotationDetails = ref<Record<number, VideoAnnotation>>({})
  const detailLoading = ref<Record<number, boolean>>({})
  const detailErrors = ref<Record<number, string>>({})
  const detailRequests = new Map<number, Promise<void>>()
  const detailQueue: Array<{ annotationId: number; resolve: () => void }> = []
  const scrollPositions = new Map<string, number>()
  let activeDetailRequests = 0
  let responseCriteriaKey: string | null = null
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
    responseCriteriaKey = null
  }

  function rememberScrollPosition(path: string, position: number) {
    if (Number.isFinite(position) && position >= 0) scrollPositions.set(path, position)
  }

  function consumeScrollPosition(path: string) {
    const position = scrollPositions.get(path)
    scrollPositions.delete(path)
    return position
  }

  function drainDetailQueue() {
    while (activeDetailRequests < DETAIL_REQUEST_LIMIT && detailQueue.length) {
      const entry = detailQueue.shift()
      if (!entry) return
      activeDetailRequests += 1
      void annotationsApi.get(entry.annotationId)
        .then(({ data }) => {
          annotationDetails.value = { ...annotationDetails.value, [entry.annotationId]: data }
          const nextErrors = { ...detailErrors.value }
          delete nextErrors[entry.annotationId]
          detailErrors.value = nextErrors
        })
        .catch(() => {
          detailErrors.value = {
            ...detailErrors.value,
            [entry.annotationId]: '标注记录详情补充失败，基础检索信息仍可使用。',
          }
        })
        .finally(() => {
          activeDetailRequests -= 1
          detailRequests.delete(entry.annotationId)
          const nextLoading = { ...detailLoading.value }
          delete nextLoading[entry.annotationId]
          detailLoading.value = nextLoading
          entry.resolve()
          drainDetailQueue()
        })
    }
  }

  function loadAnnotationDetail(annotationId: number) {
    if (annotationDetails.value[annotationId]) return Promise.resolve()
    if (detailErrors.value[annotationId]) return Promise.resolve()
    const existing = detailRequests.get(annotationId)
    if (existing) return existing

    detailLoading.value = { ...detailLoading.value, [annotationId]: true }
    const request = new Promise<void>((resolve) => {
      detailQueue.push({ annotationId, resolve })
    })
    detailRequests.set(annotationId, request)
    drainDetailQueue()
    return request
  }

  function retryAnnotationDetail(annotationId: number) {
    const nextErrors = { ...detailErrors.value }
    delete nextErrors[annotationId]
    detailErrors.value = nextErrors
    return loadAnnotationDetail(annotationId)
  }

  async function search(criteria: KnowledgeSearchCriteria, force = false) {
    const criteriaKey = JSON.stringify(criteria)
    if (!force && response.value && responseCriteriaKey === criteriaKey) return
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
      responseCriteriaKey = criteriaKey
      results.value = groupResults(data)
      void Promise.all(results.value.map((result) => loadAnnotationDetail(result.annotationId)))
    } catch (error) {
      if (sequence !== requestSequence || requestController.signal.aborted) return
      response.value = null
      responseCriteriaKey = null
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

  return {
    response,
    results,
    loading,
    errorKind,
    errorDetail,
    annotationDetails,
    detailLoading,
    detailErrors,
    search,
    loadAnnotationRecordDetail: loadAnnotationDetail,
    cancel,
    reset,
    retryAnnotationDetail,
    rememberScrollPosition,
    consumeScrollPosition,
  }
})
