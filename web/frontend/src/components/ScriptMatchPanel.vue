<template>
  <section class="script-match-workspace" role="tabpanel" aria-labelledby="script-match-heading">
    <form class="script-match-form" aria-label="脚本匹配输入" @submit.prevent="submitScriptMatch">
      <div class="script-match-form__heading">
        <div>
          <p class="eyebrow">独立素材匹配运行</p>
          <h3 id="script-match-heading">按脚本文案匹配分镜素材</h3>
        </div>
        <span v-if="store.status !== 'idle'" class="script-run-status" role="status">{{ runStatus }}</span>
      </div>
      <label for="script-copy">脚本文案</label>
      <textarea
        id="script-copy"
        v-model="scriptDraft"
        name="script"
        rows="7"
        placeholder="粘贴多行脚本文案，Agent 会拆解分镜并分别检索素材。"
        :aria-invalid="Boolean(scriptError)"
        :aria-describedby="scriptError ? 'script-error' : 'script-help'"
      />
      <p id="script-help">每次运行使用独立对话线程，不会写入普通对话记录。</p>
      <p v-if="scriptError" id="script-error" class="field-error">{{ scriptError }}</p>
      <div class="script-match-actions">
        <n-button type="primary" size="large" attr-type="submit" :disabled="store.active">
          {{ store.active ? '正在匹配' : '拆解并匹配素材' }}
        </n-button>
        <n-button
          v-if="store.active"
          secondary
          size="large"
          aria-label="停止素材匹配"
          :disabled="store.status === 'stopping'"
          @click="store.stop"
        >{{ store.status === 'stopping' ? '正在停止' : '停止素材匹配' }}</n-button>
      </div>
      <p v-if="store.cancelError" class="script-cancel-error" role="alert">{{ store.cancelError }}</p>
    </form>

    <section v-if="store.streamedText" class="script-stream" aria-live="polite" aria-labelledby="script-stream-heading">
      <p class="eyebrow">流式分镜拆解</p>
      <h4 id="script-stream-heading">Agent 正在理解脚本</h4>
      <SafeMarkdown :source="store.streamedText" />
    </section>

    <section v-if="store.groups.length" class="storyboard-groups" aria-labelledby="storyboard-groups-heading">
      <div class="storyboard-groups__heading">
        <div>
          <p class="eyebrow">结构化检索</p>
          <h4 id="storyboard-groups-heading">{{ store.groups.length }} 个分镜</h4>
        </div>
        <span>结果按查询文本归组</span>
      </div>
      <article v-for="group in store.groups" :key="group.query" class="storyboard-group" data-testid="storyboard-group">
        <header>
          <div>
            <span>分镜查询</span>
            <h5 data-testid="storyboard-query">{{ group.query }}</h5>
          </div>
          <strong :class="`is-${group.status}`">{{ storyboardStatus(group.status) }}</strong>
        </header>
        <div v-if="group.tags.length" class="storyboard-tags" aria-label="领域标签">
          <span v-for="tag in group.tags" :key="tag">{{ tag }}</span>
        </div>
        <p v-if="group.error" class="storyboard-error" role="status">{{ group.error }}</p>
        <p v-else-if="group.status === 'searching'" class="storyboard-progress">正在查询知识库</p>
        <p v-else-if="group.results.length === 0" class="storyboard-empty">该分镜暂未找到候选素材。</p>
        <div v-else class="storyboard-candidates">
          <VideoResultCard
            v-for="candidate in candidatePresentation(group.query).featured"
            :key="candidate.result.annotationId"
            :result="candidate.result"
            :detail="knowledgeStore.annotationDetails[candidate.result.annotationId]"
            :detail-loading="knowledgeStore.detailLoading[candidate.result.annotationId]"
            :detail-error="knowledgeStore.detailErrors[candidate.result.annotationId]"
            :recommendation-reason="candidate.recommendationReason"
            :return-to="route.fullPath"
            @retry-detail="knowledgeStore.retryAnnotationDetail(candidate.result.annotationId)"
          />
          <ul v-if="candidatePresentation(group.query).duplicates.length" class="storyboard-duplicates">
            <li
              v-for="candidate in candidatePresentation(group.query).duplicates"
              :key="candidate.result.annotationId"
              data-testid="script-duplicate-candidate"
            >
              <div>
                <strong>{{ candidate.result.fileName }}</strong>
                <span>重复候选</span>
              </div>
              <p>已在「{{ candidate.featuredQuery }}」分镜重点推荐</p>
            </li>
          </ul>
        </div>
      </article>
    </section>

    <section v-if="store.runError" class="script-run-error" data-testid="script-run-error" role="alert">
      <strong>本轮素材匹配未完整结束</strong>
      <p>{{ store.runError }}</p>
    </section>

    <section v-if="store.finalSummary" class="script-final-summary" data-testid="script-final-summary" aria-labelledby="script-summary-heading">
      <p class="eyebrow">最终总结</p>
      <h4 id="script-summary-heading">Agent 素材编排说明</h4>
      <SafeMarkdown :source="store.finalSummary" />
    </section>

    <section v-if="store.status === 'cancelled'" class="script-cancelled" role="status">
      <strong>素材匹配已停止</strong>
      <p>已完成的分镜与查询结果已保留，可以调整脚本文案后重新运行。</p>
    </section>

    <section v-if="store.status === 'idle'" class="search-state is-initial">
      <strong>从完整文案开始</strong>
      <p>运行中会先展示分镜语义、领域标签、目标时长与场景，再按分镜归入结构化查询结果。</p>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import SafeMarkdown from '@/components/SafeMarkdown.vue'
import VideoResultCard from '@/components/VideoResultCard.vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import {
  useScriptMatchStore,
  type ScriptMatchCandidate,
  type StoryboardQueryStatus,
} from '@/stores/scriptMatch'
import type { GroupedKnowledgeSearchResult } from '@/types'

const store = useScriptMatchStore()
const knowledgeStore = useKnowledgeStore()
const route = useRoute()
const scriptDraft = ref('')
const scriptError = ref('')

interface CandidateCard {
  result: GroupedKnowledgeSearchResult
  recommendationReason?: string
}

interface DuplicateCandidate extends CandidateCard {
  featuredQuery: string
}

interface CandidatePresentation {
  featured: CandidateCard[]
  duplicates: DuplicateCandidate[]
}

const runStatus = computed(() => ({
  idle: '',
  running: '正在匹配',
  stopping: '正在停止',
  completed: '匹配完成',
  cancelled: '已停止',
  failed: '运行未完整结束',
})[store.status])

function submitScriptMatch() {
  scriptError.value = ''
  if (!scriptDraft.value.trim()) {
    scriptError.value = '请输入需要拆解和匹配的脚本文案。'
    return
  }
  void store.start(scriptDraft.value)
}

function storyboardStatus(status: StoryboardQueryStatus) {
  return {
    searching: '正在检索',
    completed: '检索完成',
    failed: '检索失败',
  }[status]
}

function groupCandidates(candidates: ScriptMatchCandidate[]): CandidateCard[] {
  const grouped = new Map<number, CandidateCard>()
  for (const candidate of candidates) {
    const existing = grouped.get(candidate.annotation_id)
    if (!existing) {
      grouped.set(candidate.annotation_id, {
        result: {
          annotationId: candidate.annotation_id,
          fileName: candidate.file_name,
          relevance: candidate.relevance,
          sources: [...candidate.sources],
          hits: [candidate],
        },
        recommendationReason: candidate.recommendation_reason,
      })
      continue
    }
    existing.result.hits.push(candidate)
    existing.result.sources = Array.from(new Set([...existing.result.sources, ...candidate.sources]))
    if (candidate.relevance > existing.result.relevance) {
      existing.result.relevance = candidate.relevance
      existing.recommendationReason = candidate.recommendation_reason
    }
  }
  return Array.from(grouped.values()).sort((left, right) => right.result.relevance - left.result.relevance)
}

const candidatePresentations = computed(() => {
  const featuredQueries = new Map<number, { query: string; relevance: number }>()
  for (const group of store.groups) {
    for (const candidate of group.results) {
      const current = featuredQueries.get(candidate.annotation_id)
      if (!current || candidate.relevance > current.relevance) {
        featuredQueries.set(candidate.annotation_id, { query: group.query, relevance: candidate.relevance })
      }
    }
  }

  const presentations = new Map<string, CandidatePresentation>()
  for (const group of store.groups) {
    const presentation: CandidatePresentation = { featured: [], duplicates: [] }
    for (const candidate of groupCandidates(group.results)) {
      const featuredQuery = featuredQueries.get(candidate.result.annotationId)?.query ?? group.query
      if (featuredQuery === group.query) presentation.featured.push(candidate)
      else presentation.duplicates.push({ ...candidate, featuredQuery })
    }
    presentations.set(group.query, presentation)
  }
  return presentations
})

function candidatePresentation(query: string): CandidatePresentation {
  return candidatePresentations.value.get(query) ?? { featured: [], duplicates: [] }
}

watch(
  () => store.groups.flatMap((group) => group.results.map((candidate) => candidate.annotation_id)),
  (annotationIds) => {
    for (const annotationId of new Set(annotationIds)) void knowledgeStore.loadAnnotationDetail(annotationId)
  },
  { immediate: true },
)
</script>
