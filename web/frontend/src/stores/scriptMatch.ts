import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { chatApi } from '@/api'
import {
  ChatProtocolError,
  ChatRequestError,
  ChatStreamInterruptedError,
  streamChat,
} from '@/services/chatStream'
import type { ChatSseEvent, KnowledgeSearchResult, SearchGranularity, SearchSource } from '@/types'

export type ScriptMatchRunStatus =
  | 'idle'
  | 'running'
  | 'stopping'
  | 'completed'
  | 'cancelled'
  | 'failed'

export type StoryboardQueryStatus = 'searching' | 'completed' | 'failed'

export interface ScriptMatchCandidate extends KnowledgeSearchResult {
  recommendation_reason?: string
}

export interface StoryboardQueryGroup {
  query: string
  tags: string[]
  status: StoryboardQueryStatus
  results: ScriptMatchCandidate[]
  error?: string
}

const MATERIAL_MATCH_PROMPT = '请将以下脚本文案拆解为分镜检索意图，并为每个分镜匹配视频素材。只使用“分镜”指脚本拆解单元，“分段”仅指视频时间区间。\n\n'
const SEARCH_GRANULARITIES = new Set<SearchGranularity>(['video', 'segment'])
const SEARCH_SOURCES = new Set<SearchSource>(['vector', 'fts'])

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function stringArray(value: unknown) {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
}

function nullableNumber(value: unknown): number | null | undefined {
  if (value === null) return null
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}

function parseCandidate(value: unknown): ScriptMatchCandidate | null {
  if (!isRecord(value)
    || typeof value.annotation_id !== 'number'
    || !Number.isInteger(value.annotation_id)
    || typeof value.file_name !== 'string'
    || typeof value.granularity !== 'string'
    || !SEARCH_GRANULARITIES.has(value.granularity as SearchGranularity)
    || typeof value.relevance !== 'number'
    || !Number.isFinite(value.relevance)) return null

  const segmentIndex = nullableNumber(value.segment_index)
  const startSeconds = nullableNumber(value.start_seconds)
  const endSeconds = nullableNumber(value.end_seconds)
  if (segmentIndex === undefined || startSeconds === undefined || endSeconds === undefined) return null
  if (value.segment_description !== null && typeof value.segment_description !== 'string') return null

  const sources = stringArray(value.sources).filter((source): source is SearchSource =>
    SEARCH_SOURCES.has(source as SearchSource))
  return {
    annotation_id: value.annotation_id,
    file_name: value.file_name,
    granularity: value.granularity as SearchGranularity,
    relevance: value.relevance,
    segment_index: segmentIndex,
    start_seconds: startSeconds,
    end_seconds: endSeconds,
    segment_description: value.segment_description,
    sources,
    ...(typeof value.recommendation_reason === 'string'
      ? { recommendation_reason: value.recommendation_reason }
      : {}),
  }
}

function resultQuery(result: Record<string, unknown>) {
  const data = isRecord(result.data) ? result.data : undefined
  return typeof data?.query === 'string' && data.query.trim() ? data.query.trim() : undefined
}

function resultError(result: Record<string, unknown>) {
  return typeof result.error === 'string' && result.error.trim()
    ? result.error
    : '该分镜的素材检索失败。'
}

function caughtErrorMessage(error: unknown) {
  if (error instanceof ChatProtocolError
    || error instanceof ChatRequestError
    || error instanceof ChatStreamInterruptedError) return error.message
  if (error instanceof TypeError) return '素材匹配连接失败，已保留当前收到的内容。'
  return error instanceof Error ? error.message : '素材匹配运行发生未知错误。'
}

export const useScriptMatchStore = defineStore('scriptMatch', () => {
  const status = ref<ScriptMatchRunStatus>('idle')
  const script = ref('')
  const runId = ref<string>()
  const threadId = ref<string>()
  const streamedText = ref('')
  const finalSummary = ref('')
  const groups = ref<StoryboardQueryGroup[]>([])
  const runError = ref<string>()
  const cancelError = ref<string>()
  let pendingToolFailures: string[] = []

  const active = computed(() => status.value === 'running' || status.value === 'stopping')

  function groupForQuery(query: string, tags: string[] = []) {
    const existing = groups.value.find((group) => group.query === query)
    if (existing) {
      if (tags.length) existing.tags = tags
      return existing
    }
    const group: StoryboardQueryGroup = {
      query,
      tags,
      status: 'searching',
      results: [],
    }
    groups.value.push(group)
    return group
  }

  function matchingGroup(event: Extract<ChatSseEvent, { type: 'tool_call_result' }>) {
    const query = resultQuery(event.result)
    if (query) return groupForQuery(query)
    return undefined
  }

  function reconcilePendingToolFailure() {
    const searching = groups.value.filter((group) => group.status === 'searching')
    if (pendingToolFailures.length !== 1 || searching.length !== 1) return
    const group = searching[0]
    if (!group) return
    group.status = 'failed'
    group.error = pendingToolFailures.shift()
  }

  function applyToolResult(event: Extract<ChatSseEvent, { type: 'tool_call_result' }>) {
    if (event.name !== 'search_videos') return
    const group = matchingGroup(event)
    if (!group) {
      if (event.result.ok !== true) {
        pendingToolFailures.push(resultError(event.result))
        reconcilePendingToolFailure()
        return
      }
      runError.value = '素材检索结果缺少可用于归组的结构化查询文本。'
      return
    }
    const data = isRecord(event.result.data) ? event.result.data : undefined
    if (event.result.ok !== true) {
      group.status = 'failed'
      group.error = resultError(event.result)
      return
    }
    if (!data || !Array.isArray(data.results)) {
      group.status = 'failed'
      group.error = '该分镜返回了无法识别的素材结果。'
      return
    }
    const parsed = data.results.map(parseCandidate)
    if (parsed.some((candidate) => candidate === null)) {
      group.status = 'failed'
      group.error = '该分镜返回了无法识别的素材结果。'
      return
    }
    group.results = parsed.filter((candidate): candidate is ScriptMatchCandidate => candidate !== null)
    group.status = 'completed'
    group.error = undefined
    reconcilePendingToolFailure()
  }

  function applyEvent(event: ChatSseEvent) {
    threadId.value = event.thread_id
    if (event.type === 'text_delta') streamedText.value += event.delta
    if (event.type === 'final_answer') finalSummary.value = event.text
    if (event.type === 'tool_call_start' && event.name === 'search_videos') {
      const query = typeof event.arguments.query === 'string' ? event.arguments.query.trim() : ''
      if (!query) {
        runError.value = '素材检索工具缺少结构化查询文本。'
      } else {
        groupForQuery(query, stringArray(event.arguments.tags))
      }
    }
    if (event.type === 'tool_call_result') applyToolResult(event)
    if (event.type === 'error') {
      const isLocalToolFailure = event.code === 'tool_failure'
        && (pendingToolFailures.length > 0
          || groups.value.some((group) => group.status === 'failed'))
      if (!isLocalToolFailure) runError.value = event.message
    }
    if (event.type === 'done' && pendingToolFailures.length) {
      reconcilePendingToolFailure()
      if (pendingToolFailures.length) {
        runError.value = '部分失败结果缺少结构化查询文本，无法可靠归入对应分镜。'
      }
    }
  }

  async function start(nextScript: string) {
    const normalized = nextScript.trim()
    if (!normalized || active.value) return
    script.value = normalized
    runId.value = crypto.randomUUID()
    threadId.value = crypto.randomUUID()
    streamedText.value = ''
    finalSummary.value = ''
    groups.value = []
    runError.value = undefined
    cancelError.value = undefined
    pendingToolFailures = []
    status.value = 'running'

    try {
      const result = await streamChat({
        message: `${MATERIAL_MATCH_PROMPT}${normalized}`,
        run_id: runId.value,
        thread_id: threadId.value,
      }, applyEvent)
      threadId.value = result.threadId
      if (result.reason === 'cancelled') status.value = 'cancelled'
      else status.value = runError.value ? 'failed' : 'completed'
    } catch (error) {
      runError.value = caughtErrorMessage(error)
      status.value = 'failed'
    }
  }

  async function stop() {
    if (status.value !== 'running' || !threadId.value) return
    status.value = 'stopping'
    cancelError.value = undefined
    try {
      const { data } = await chatApi.cancel({ thread_id: threadId.value })
      if (!data.cancelled) {
        status.value = 'running'
        cancelError.value = '当前素材匹配已经结束或不再可取消。'
      }
    } catch {
      status.value = 'running'
      cancelError.value = '停止请求失败，素材匹配可能仍在继续。'
    }
  }

  return {
    status,
    script,
    runId,
    threadId,
    streamedText,
    finalSummary,
    groups,
    runError,
    cancelError,
    active,
    start,
    stop,
  }
})
