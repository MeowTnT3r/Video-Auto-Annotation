<template>
  <article class="search-result">
    <header>
      <div>
        <h4>{{ result.fileName }}</h4>
        <span>标注记录 {{ result.annotationId }}</span>
      </div>
      <span class="relevance-value">相关度 {{ result.relevance.toFixed(4) }}</span>
    </header>

    <router-link
      class="result-detail-link"
      :to="{ name: 'AnnotationDetail', params: { id: result.annotationId }, query: { return_to: returnTo } }"
      :aria-label="`查看 ${result.fileName} 的完整标注记录`"
      @click="emit('openDetail')"
    >查看完整详情</router-link>

    <p v-if="recommendationReason" class="recommendation-reason">
      <strong>推荐理由</strong>
      <span>{{ recommendationReason }}</span>
    </p>

    <div v-if="detail" class="result-rich-media">
      <figure class="result-thumbnail">
        <img
          v-if="primaryKeyframe && !thumbnailFailed"
          :src="primaryKeyframe.thumbnail_url"
          :alt="`${result.fileName} 的关键帧，${formatSeconds(primaryKeyframe.timestamp_sec)}`"
          loading="lazy"
          @error="thumbnailFailed = true"
        >
        <div v-else class="result-thumbnail__empty" role="img" :aria-label="`${result.fileName} 没有可用关键帧`">
          <span>暂无关键帧</span>
          <small>仍可查看命中描述与完整元数据</small>
        </div>
      </figure>
      <dl class="result-metadata">
        <div><dt>时长</dt><dd>{{ formatSeconds(detail.duration_seconds) }}</dd></div>
        <div><dt>标签</dt><dd>{{ detail.tags.length ? detail.tags.join('、') : '暂无标签' }}</dd></div>
        <div><dt>Provider</dt><dd>{{ detail.provider_name || '未记录' }}</dd></div>
        <div><dt>知识库状态</dt><dd>{{ detail.indexed ? '已入库' : '未入库' }}</dd></div>
      </dl>
    </div>

    <div v-else-if="detailError" class="enrichment-error" role="alert">
      <span>{{ detailError }}</span>
      <button type="button" :aria-label="`重新补充 ${result.fileName} 的详情`" @click="emit('retryDetail')">重新补充</button>
    </div>
    <div v-else-if="detailLoading" class="result-enrichment-loading" role="status">正在补充关键帧与完整元数据</div>

    <section v-if="detail && timelineDuration && segmentHits.length" class="result-hit-timeline" :aria-label="`${result.fileName} 的命中分段时间轴`">
      <div class="result-hit-timeline__heading">
        <strong>命中分段时间轴</strong>
        <span>{{ segmentHits.length }} 个精确区间</span>
      </div>
      <SegmentTimeline
        :duration-seconds="timelineDuration"
        :segments="segmentHits"
        :keyframes="detail.keyframes"
      />
    </section>

    <ul>
      <li v-for="(hit, index) in result.hits" :key="`${hit.granularity}-${hit.segment_index ?? index}`">
        <div class="hit-heading">
          <span class="granularity-label">{{ hit.granularity === 'video' ? '视频级命中' : '分段级命中' }}</span>
          <span v-if="hit.granularity === 'segment'" class="time-range">{{ formatTimeRange(hit.start_seconds, hit.end_seconds) }}</span>
          <span v-else class="time-range">整段摘要匹配</span>
        </div>
        <p>{{ hit.granularity === 'segment'
          ? hit.segment_description || '该分段暂缺描述'
          : detail?.description || '该视频暂缺整段描述' }}</p>
        <div class="source-list" aria-label="召回来源">
          <span v-for="source in hit.sources" :key="source">{{ source === 'vector' ? '语义召回' : '关键词召回' }}</span>
        </div>
      </li>
    </ul>
  </article>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import SegmentTimeline from '@/components/SegmentTimeline.vue'
import type { GroupedKnowledgeSearchResult, KnowledgeSearchResult, VideoAnnotation } from '@/types'
import { formatSeconds, formatTimeRange } from '@/utils/presentation'

const props = defineProps<{
  result: GroupedKnowledgeSearchResult
  detail?: VideoAnnotation
  detailLoading?: boolean
  detailError?: string
  returnTo: string
  recommendationReason?: string
}>()
const emit = defineEmits<{ openDetail: []; retryDetail: [] }>()

const thumbnailFailed = ref(false)
const primaryKeyframe = computed(() => props.detail?.keyframes.find((keyframe) => Boolean(keyframe.thumbnail_url)))

function isSegmentHitWithRange(hit: KnowledgeSearchResult): hit is KnowledgeSearchResult & {
  granularity: 'segment'
  start_seconds: number
  end_seconds: number
} {
  return hit.granularity === 'segment'
    && typeof hit.start_seconds === 'number'
    && typeof hit.end_seconds === 'number'
}

const segmentHits = computed(() => props.result.hits
  .filter(isSegmentHitWithRange)
  .map((hit) => ({
    start_seconds: hit.start_seconds,
    end_seconds: hit.end_seconds,
    description: hit.segment_description || '该分段暂缺描述',
  })))
const timelineDuration = computed(() => {
  const duration = props.detail?.duration_seconds
  return typeof duration === 'number' && Number.isFinite(duration) && duration > 0 ? duration : null
})

watch(() => primaryKeyframe.value?.thumbnail_url, () => {
  thumbnailFailed.value = false
})
</script>
