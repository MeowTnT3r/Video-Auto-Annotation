<template>
  <section class="search-page" aria-labelledby="search-workspace-heading">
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

    <div v-if="mode === 'match'" class="script-match-placeholder" role="tabpanel">
      <div>
        <h3>按脚本文案匹配分镜素材</h3>
        <p>脚本匹配的流式分镜拆解与候选素材将在后续工单接入。</p>
      </div>
      <n-tag size="small" :bordered="false">入口已就绪</n-tag>
    </div>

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
          <article v-for="result in store.results" :key="result.annotationId" class="search-result">
            <header>
              <div>
                <h4>{{ result.fileName }}</h4>
                <span>标注记录 {{ result.annotationId }}</span>
              </div>
              <span class="relevance-value">相关度 {{ result.relevance.toFixed(4) }}</span>
            </header>
            <ul>
              <li v-for="(hit, index) in result.hits" :key="`${hit.granularity}-${hit.segment_index ?? index}`">
                <div class="hit-heading">
                  <span class="granularity-label">{{ hit.granularity === 'video' ? '视频级命中' : '分段级命中' }}</span>
                  <span v-if="hit.granularity === 'segment'" class="time-range">{{ formatTimeRange(hit.start_seconds, hit.end_seconds) }}</span>
                  <span v-else class="time-range">整段摘要匹配</span>
                </div>
                <p v-if="hit.granularity === 'segment'">{{ hit.segment_description || '该分段暂缺描述' }}</p>
                <div class="source-list" aria-label="召回来源">
                  <span v-for="source in hit.sources" :key="source">{{ source === 'vector' ? '语义召回' : '关键词召回' }}</span>
                </div>
              </li>
            </ul>
          </article>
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
import { computed, onBeforeUnmount, reactive, watch } from 'vue'
import { useRoute, useRouter, type LocationQuery, type LocationQueryRaw } from 'vue-router'

import { useKnowledgeStore } from '@/stores/knowledge'
import type { KnowledgeSearchCriteria, SearchGranularity } from '@/types'
import { formatTimeRange } from '@/utils/presentation'

type SearchMode = 'search' | 'match'

const route = useRoute()
const router = useRouter()
const store = useKnowledgeStore()
const form = reactive({ q: '', tags: '', minDuration: '', maxDuration: '', limit: '10', granularity: '' })
const errors = reactive({ q: '', duration: '' })
const mode = computed<SearchMode>(() => route.query.mode === 'match' ? 'match' : 'search')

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
  if (criteria) await store.search(criteria)
  else store.reset()
}

async function submitSearch() {
  const criteria = criteriaFromForm()
  if (!criteria) return
  const target = router.resolve({ name: 'Search', query: queryFromCriteria(criteria) })
  if (target.fullPath === route.fullPath) await store.search(criteria)
  else await router.push(target)
}

function retrySearch() {
  const criteria = criteriaFromForm()
  if (criteria) void store.search(criteria)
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
