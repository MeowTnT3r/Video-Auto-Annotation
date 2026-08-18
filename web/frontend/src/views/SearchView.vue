<template>
  <section ref="searchPage" class="search-page" aria-labelledby="search-workspace-heading">
    <header class="search-intro">
      <div>
        <p class="eyebrow">知识库</p>
        <h2 id="search-workspace-heading">查找可用视频素材</h2>
        <p>用自然语言描述画面，再按标签、时长和命中粒度收敛结果。</p>
      </div>
      <div class="search-mode-tabs" role="tablist" aria-label="知识库工作模式">
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'search'"
          :class="{ 'is-active': mode === 'search' }"
          @click="switchMode('search')"
        >素材检索</button>
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'match'"
          :class="{ 'is-active': mode === 'match' }"
          @click="switchMode('match')"
        >脚本匹配</button>
      </div>
    </header>

    <section v-if="mode === 'match'" class="script-match-workspace" role="tabpanel" aria-labelledby="script-match-heading">
      <form class="script-match-form" aria-label="脚本匹配输入" @submit.prevent="submitScriptMatch">
        <div class="script-match-form__heading">
          <div>
            <p class="eyebrow">独立素材匹配运行</p>
            <h3 id="script-match-heading">按脚本文案匹配分镜素材</h3>
          </div>
          <span v-if="matchStore.status !== 'idle'" class="script-run-status" role="status">{{ scriptRunStatus }}</span>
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
          <n-button type="primary" size="large" attr-type="submit" :disabled="matchStore.active">
            {{ matchStore.active ? '正在匹配' : '拆解并匹配素材' }}
          </n-button>
          <n-button
            v-if="matchStore.active"
            secondary
            size="large"
            aria-label="停止素材匹配"
            :disabled="matchStore.status === 'stopping'"
            @click="matchStore.stop"
          >{{ matchStore.status === 'stopping' ? '正在停止' : '停止素材匹配' }}</n-button>
        </div>
        <p v-if="matchStore.cancelError" class="script-cancel-error" role="alert">{{ matchStore.cancelError }}</p>
      </form>

      <section v-if="matchStore.streamedText" class="script-stream" aria-live="polite" aria-labelledby="script-stream-heading">
        <p class="eyebrow">流式分镜拆解</p>
        <h4 id="script-stream-heading">Agent 正在理解脚本</h4>
        <SafeMarkdown :source="matchStore.streamedText" />
      </section>

      <section v-if="matchStore.groups.length" class="storyboard-groups" aria-labelledby="storyboard-groups-heading">
        <div class="storyboard-groups__heading">
          <div>
            <p class="eyebrow">结构化检索</p>
            <h4 id="storyboard-groups-heading">{{ matchStore.groups.length }} 个分镜</h4>
          </div>
          <span>结果按查询文本归组</span>
        </div>
        <article v-for="(group, index) in matchStore.groups" :key="group.query" class="storyboard-group" data-testid="storyboard-group">
          <header>
            <div>
              <span>分镜 {{ index + 1 }}</span>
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
          <ul v-else class="storyboard-candidates">
            <li v-for="candidate in group.results" :key="`${candidate.annotation_id}-${candidate.segment_index}`">
              <div>
                <strong>{{ candidate.file_name }}</strong>
                <span>{{ candidate.granularity === 'segment' ? '分段命中' : '视频级命中' }}</span>
              </div>
              <p>{{ candidate.segment_description || '该候选暂无描述。' }}</p>
              <small>{{ candidateTime(candidate) }} · 相关度 {{ candidate.relevance.toFixed(3) }}</small>
            </li>
          </ul>
        </article>
      </section>

      <section v-if="matchStore.runError" class="script-run-error" data-testid="script-run-error" role="alert">
        <strong>本轮素材匹配未完整结束</strong>
        <p>{{ matchStore.runError }}</p>
      </section>

      <section v-if="matchStore.finalSummary" class="script-final-summary" data-testid="script-final-summary" aria-labelledby="script-summary-heading">
        <p class="eyebrow">最终总结</p>
        <h4 id="script-summary-heading">Agent 素材编排说明</h4>
        <SafeMarkdown :source="matchStore.finalSummary" />
      </section>

      <section v-if="matchStore.status === 'cancelled'" class="script-cancelled" role="status">
        <strong>素材匹配已停止</strong>
        <p>已完成的分镜与查询结果已保留，可以调整脚本文案后重新运行。</p>
      </section>

      <section v-if="matchStore.status === 'idle'" class="search-state is-initial">
        <strong>从完整文案开始</strong>
        <p>运行中会先展示分镜语义、领域标签、目标时长与场景，再按分镜归入结构化查询结果。</p>
      </section>
    </section>

    <template v-else>
      <form class="search-form" role="search" novalidate @submit.prevent="submitSearch">
        <div class="query-field">
          <label for="knowledge-query">画面描述</label>
          <div class="query-control">
            <input
              id="knowledge-query"
              v-model="form.q"
              name="q"
              type="search"
              autocomplete="off"
              placeholder="例如：雨天街道上行人撑伞经过"
              :aria-invalid="Boolean(errors.q)"
              :aria-describedby="errors.q ? 'query-error' : undefined"
            >
            <n-button type="primary" size="large" attr-type="submit" :loading="store.loading">检索素材</n-button>
          </div>
          <p v-if="errors.q" id="query-error" class="field-error">{{ errors.q }}</p>
        </div>

        <div class="search-filters" aria-label="检索筛选条件">
          <label>
            <span>标签</span>
            <input v-model="form.tags" name="tags" type="text" placeholder="多个标签用逗号分隔">
          </label>
          <label>
            <span>最短时长（秒）</span>
            <input v-model="form.minDuration" name="min_duration" type="number" min="0" step="0.1" :aria-invalid="Boolean(errors.duration)">
          </label>
          <label>
            <span>最长时长（秒）</span>
            <input v-model="form.maxDuration" name="max_duration" type="number" min="0" step="0.1" :aria-invalid="Boolean(errors.duration)">
          </label>
          <label>
            <span>结果数量</span>
            <select v-model="form.limit" name="limit">
              <option value="10">10 条命中</option>
              <option value="20">20 条命中</option>
              <option value="50">50 条命中</option>
              <option value="100">100 条命中</option>
            </select>
          </label>
          <label>
            <span>命中粒度</span>
            <select v-model="form.granularity" name="granularity">
              <option value="">全部粒度</option>
              <option value="video">视频级</option>
              <option value="segment">分段级</option>
            </select>
          </label>
        </div>
        <p v-if="errors.duration" class="field-error" role="alert">{{ errors.duration }}</p>
      </form>

      <div v-if="store.loading" class="search-loading" aria-label="正在检索知识库">
        <div v-for="index in 3" :key="index" class="search-skeleton" />
      </div>

      <section v-else-if="store.errorKind" class="search-state is-error" role="alert">
        <strong>{{ errorContent.title }}</strong>
        <p>{{ errorContent.description }}</p>
        <n-button secondary size="large" @click="retrySearch">重新检索</n-button>
      </section>

      <section v-else-if="store.response?.library_empty" class="search-state">
        <strong>知识库还是空的</strong>
        <p>请先完成视频分析并将标注记录入库，再返回这里检索素材。</p>
        <router-link to="/annotations">查看标注记录</router-link>
      </section>

      <section v-else-if="store.response && store.results.length === 0" class="search-state">
        <strong>{{ store.response.degraded ? '关键词检索没有命中' : '没有找到匹配素材' }}</strong>
        <p>{{ store.response.degraded ? '语义召回当前不可用，本次仅完成关键词检索。可以稍后重试。' : '尝试换一种画面描述，或放宽标签、时长与命中粒度。' }}</p>
        <n-button secondary size="large" @click="clearFilters">清空筛选</n-button>
      </section>

      <section v-else-if="store.response" class="search-results" aria-labelledby="search-results-heading">
        <div class="result-summary">
          <div>
            <p class="eyebrow">检索结果</p>
            <h3 id="search-results-heading">{{ store.results.length }} 条标注记录</h3>
          </div>
          <span>{{ store.response.total }} 个命中</span>
        </div>

        <div v-if="store.response.degraded" class="degraded-notice" role="status">
          <strong>语义召回暂时降级</strong>
          <span>当前结果来自关键词召回，可以继续使用或稍后重试。</span>
        </div>

        <div class="result-list">
          <VideoResultCard
            v-for="result in store.results"
            :key="result.annotationId"
            :result="result"
            :detail="store.annotationDetails[result.annotationId]"
            :detail-loading="store.detailLoading[result.annotationId]"
            :detail-error="store.detailErrors[result.annotationId]"
            :return-to="route.fullPath"
            @open-detail="rememberSearchPosition"
            @retry-detail="store.retryAnnotationDetail(result.annotationId)"
          />
        </div>
      </section>

      <section v-else class="search-state is-initial">
        <strong>描述你想找的画面</strong>
        <p>检索条件会保存在地址中，刷新页面或使用浏览器前进后退都不会丢失。</p>
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter, type LocationQuery, type LocationQueryRaw } from 'vue-router'

import SafeMarkdown from '@/components/SafeMarkdown.vue'
import VideoResultCard from '@/components/VideoResultCard.vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useScriptMatchStore, type StoryboardQueryStatus } from '@/stores/scriptMatch'
import type { KnowledgeSearchCriteria, SearchGranularity, KnowledgeSearchResult } from '@/types'

type SearchMode = 'search' | 'match'

const route = useRoute()
const router = useRouter()
const store = useKnowledgeStore()
const matchStore = useScriptMatchStore()
const searchPage = ref<HTMLElement>()
const form = reactive({ q: '', tags: '', minDuration: '', maxDuration: '', limit: '10', granularity: '' })
const errors = reactive({ q: '', duration: '' })
const scriptDraft = ref('')
const scriptError = ref('')
const mode = computed<SearchMode>(() => route.query.mode === 'match' ? 'match' : 'search')

const scriptRunStatus = computed(() => ({
  idle: '',
  running: '正在匹配',
  stopping: '正在停止',
  completed: '匹配完成',
  cancelled: '已停止',
  failed: '运行未完整结束',
})[matchStore.status])

const errorContent = computed(() => {
  if (store.errorKind === 'validation') {
    return { title: '检索条件未通过服务端校验', description: store.errorDetail || '请检查查询文本和筛选范围后重试。' }
  }
  if (store.errorKind === 'unavailable') {
    return { title: '知识库服务暂不可用', description: store.errorDetail || '检索依赖当前未就绪，请稍后重新尝试。' }
  }
  return { title: '检索请求失败', description: '请检查后端连接后重新尝试，当前筛选条件已保留。' }
})

function firstQueryValue(value: LocationQuery[string]) {
  return Array.isArray(value) ? value[0] ?? '' : value ?? ''
}

function queryTags(value: LocationQuery[string]) {
  const values = Array.isArray(value) ? value : value ? [value] : []
  return values.flatMap((item) => String(item).split(',')).map((item) => item.trim()).filter(Boolean)
}

function formTags() {
  return form.tags.split(/[，,]/).map((item) => item.trim()).filter(Boolean)
}

function applyRouteQuery(query: LocationQuery) {
  form.q = String(firstQueryValue(query.q))
  form.tags = queryTags(query.tags).join(', ')
  form.minDuration = String(firstQueryValue(query.min_duration))
  form.maxDuration = String(firstQueryValue(query.max_duration))
  form.limit = String(firstQueryValue(query.limit) || '10')
  form.granularity = String(firstQueryValue(query.granularity))
}

function criteriaFromForm(requireQuery = true): KnowledgeSearchCriteria | null {
  errors.q = ''
  errors.duration = ''
  const query = form.q.trim()
  if (requireQuery && !query) errors.q = '请输入要查找的画面描述。'

  const minDuration = form.minDuration === '' ? undefined : Number(form.minDuration)
  const maxDuration = form.maxDuration === '' ? undefined : Number(form.maxDuration)
  if ((minDuration !== undefined && (!Number.isFinite(minDuration) || minDuration < 0))
    || (maxDuration !== undefined && (!Number.isFinite(maxDuration) || maxDuration < 0))) {
    errors.duration = '时长必须是大于或等于 0 的数字。'
  } else if (minDuration !== undefined && maxDuration !== undefined && minDuration > maxDuration) {
    errors.duration = '最短时长不能大于最长时长。'
  }

  const limit = Number(form.limit)
  if (errors.q || errors.duration || !Number.isInteger(limit) || limit < 1 || limit > 100) return null
  return {
    query,
    tags: formTags(),
    minDuration,
    maxDuration,
    limit,
    granularity: form.granularity ? form.granularity as SearchGranularity : undefined,
  }
}

function queryFromCriteria(criteria: KnowledgeSearchCriteria): LocationQueryRaw {
  const query: LocationQueryRaw = { q: criteria.query }
  if (criteria.tags.length) query.tags = criteria.tags
  if (criteria.minDuration !== undefined) query.min_duration = String(criteria.minDuration)
  if (criteria.maxDuration !== undefined) query.max_duration = String(criteria.maxDuration)
  if (criteria.limit !== 10) query.limit = String(criteria.limit)
  if (criteria.granularity) query.granularity = criteria.granularity
  return query
}

async function runRouteSearch() {
  if (mode.value === 'match') {
    store.reset()
    return
  }
  if (!form.q.trim()) {
    store.reset()
    errors.q = ''
    errors.duration = ''
    return
  }
  const criteria = criteriaFromForm()
  if (criteria) {
    await store.search(criteria)
    const scrollPosition = store.consumeScrollPosition(route.fullPath)
    if (scrollPosition !== undefined) {
      await nextTick()
      const container = searchPage.value?.closest<HTMLElement>('.workspace-content')
      if (container) container.scrollTo({ top: scrollPosition, behavior: 'auto' })
      else window.scrollTo({ top: scrollPosition, behavior: 'auto' })
    }
  }
  else store.reset()
}

async function submitSearch() {
  const criteria = criteriaFromForm()
  if (!criteria) return
  const target = router.resolve({ name: 'Search', query: queryFromCriteria(criteria) })
  if (target.fullPath === route.fullPath) await store.search(criteria, true)
  else await router.push(target)
}

function retrySearch() {
  const criteria = criteriaFromForm()
  if (criteria) void store.search(criteria, true)
}

function clearFilters() {
  void router.push({ name: 'Search' })
}

function switchMode(nextMode: SearchMode) {
  const query: LocationQueryRaw = { ...route.query }
  if (nextMode === 'match') query.mode = 'match'
  else delete query.mode
  void router.push({ name: 'Search', query })
}

function submitScriptMatch() {
  scriptError.value = ''
  if (!scriptDraft.value.trim()) {
    scriptError.value = '请输入需要拆解和匹配的脚本文案。'
    return
  }
  void matchStore.start(scriptDraft.value)
}

function storyboardStatus(status: StoryboardQueryStatus) {
  return {
    searching: '正在检索',
    completed: '检索完成',
    failed: '检索失败',
  }[status]
}

function candidateTime(candidate: KnowledgeSearchResult) {
  if (candidate.start_seconds === null || candidate.end_seconds === null) return '整段素材'
  return `${candidate.start_seconds.toFixed(1)} 至 ${candidate.end_seconds.toFixed(1)} 秒`
}

function rememberSearchPosition() {
  const container = searchPage.value?.closest<HTMLElement>('.workspace-content')
  store.rememberScrollPosition(route.fullPath, container?.scrollTop ?? window.scrollY)
}

watch(
  () => route.query,
  (query) => {
    applyRouteQuery(query)
    void runRouteSearch()
  },
  { immediate: true },
)

onBeforeUnmount(() => store.cancel())
</script>

<style src="@/styles/search.css"></style>
