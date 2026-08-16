<template>
  <section class="annotation-page" aria-labelledby="annotation-detail-heading">
    <router-link class="back-link" :to="{ name: 'Annotations', query: taskId ? { task: taskId } : {} }">返回标注记录</router-link>
    <div v-if="loading" class="annotation-skeleton annotation-skeleton--detail" aria-label="正在加载标注记录详情" />
    <div v-else-if="error" class="state-panel state-panel--error" role="alert">
      <strong>标注记录详情加载失败</strong><span>{{ error }}</span>
      <n-button size="small" @click="loadAnnotation">重试</n-button>
    </div>
    <article v-else-if="annotation" class="annotation-detail">
      <header>
        <p class="eyebrow">标注记录 #{{ annotation.id }}</p>
        <h2 id="annotation-detail-heading">{{ annotation.file_name }}</h2>
        <p>{{ annotation.description || '暂无整段描述' }}</p>
      </header>

      <dl class="detail-facts">
        <div><dt>文件路径</dt><dd>{{ annotation.file_path || '未记录' }}</dd></div>
        <div><dt>视频时长</dt><dd>{{ formatSeconds(annotation.duration_seconds) }}</dd></div>
        <div><dt>处理状态</dt><dd>{{ statusLabel(annotation.status) }}</dd></div>
        <div><dt>入库状态</dt><dd>{{ annotation.indexed ? '已入库' : '未入库' }}</dd></div>
        <div><dt>Provider</dt><dd>{{ annotation.provider_name || '未记录' }}</dd></div>
        <div><dt>质量状态</dt><dd>{{ annotation.is_abnormal ? '异常记录' : '质量正常' }}</dd></div>
      </dl>

      <section class="detail-section" aria-labelledby="keyframe-heading">
        <div class="detail-section__heading">
          <div><p class="eyebrow">视觉采样</p><h3 id="keyframe-heading">关键帧</h3></div>
          <span>{{ keyframes.length }} 帧</span>
        </div>
        <div v-if="keyframes.length" class="keyframe-grid">
          <figure v-for="keyframe in keyframes" :key="`${keyframe.frame_idx}-${keyframe.timestamp_sec}`" class="keyframe-item">
            <img
              v-if="!failedKeyframes.has(keyframe.frame_idx)"
              :src="keyframe.thumbnail_url"
              :alt="`${annotation.file_name} 在 ${formatSeconds(keyframe.timestamp_sec)}的关键帧`"
              loading="lazy"
              @error="markKeyframeUnavailable(keyframe.frame_idx)"
            />
            <div v-else class="keyframe-unavailable" role="img" :aria-label="`${formatSeconds(keyframe.timestamp_sec)}的关键帧缩略图不可用`">缩略图不可用</div>
            <figcaption><strong>{{ formatSeconds(keyframe.timestamp_sec) }}</strong><span>帧 {{ keyframe.frame_idx }}</span></figcaption>
          </figure>
        </div>
        <div v-else class="compact-empty">这条兼容记录没有持久关键帧，仍可查看整段描述。</div>
      </section>

      <section class="detail-section" aria-labelledby="segment-heading">
        <div class="detail-section__heading"><div><p class="eyebrow">内容结构</p><h3 id="segment-heading">分段</h3></div><span>{{ segments.length }} 段</span></div>
        <SegmentTimeline
          v-if="segments.length && timelineDuration !== null"
          :duration-seconds="timelineDuration"
          :segments="segments"
          :keyframes="keyframes"
        />
        <div v-else-if="segments.length" class="segment-fallback">
          <p>视频时长不可用，已按顺序展示分段。</p>
          <ol class="segment-list" aria-label="按顺序展示的分段">
            <li v-for="segment in segments" :key="`${segment.start_seconds}-${segment.end_seconds}-${segment.description}`">
              <span>{{ formatSeconds(segment.start_seconds) }}至 {{ formatSeconds(segment.end_seconds) }}</span>
              <p>{{ segment.description }}</p>
            </li>
          </ol>
        </div>
        <div v-else class="compact-empty">这条兼容记录没有分段，整段描述是当前可用内容。</div>
      </section>
    </article>
  </section>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { useRoute } from 'vue-router'
import { annotationsApi } from '@/api'
import SegmentTimeline from '@/components/SegmentTimeline.vue'
import type { VideoAnnotation } from '@/types'
import { formatSeconds, parsePositiveInteger, statusLabel } from '@/utils/presentation'

const props = defineProps<{ id: string }>()
const route = useRoute()
const taskId = parsePositiveInteger(route.query.task)
const annotation = ref<VideoAnnotation | null>(null)
const loading = ref(true)
const error = ref('')
const failedKeyframes = ref(new Set<number>())
let detailRequest: AbortController | undefined
const keyframes = computed(() => annotation.value?.keyframes ?? [])
const segments = computed(() => annotation.value?.segments ?? [])
const timelineDuration = computed(() => {
  const duration = annotation.value?.duration_seconds
  return typeof duration === 'number' && Number.isFinite(duration) && duration > 0 ? duration : null
})

function markKeyframeUnavailable(frameIndex: number) {
  failedKeyframes.value = new Set(failedKeyframes.value).add(frameIndex)
}
async function loadAnnotation() {
  detailRequest?.abort()
  const controller = new AbortController()
  const annotationId = Number(props.id)
  detailRequest = controller
  loading.value = true
  error.value = ''
  try {
    const { data } = await annotationsApi.get(annotationId, controller.signal)
    if (detailRequest !== controller || Number(props.id) !== annotationId) return
    annotation.value = data
    failedKeyframes.value = new Set()
  } catch (cause: unknown) {
    if (controller.signal.aborted) return
    error.value = isAxiosError<{ detail?: string }>(cause) && typeof cause.response?.data?.detail === 'string' ? cause.response.data.detail : '无法读取这条标注记录。'
  } finally {
    if (detailRequest === controller) {
      detailRequest = undefined
      loading.value = false
    }
  }
}
watch(() => props.id, loadAnnotation, { immediate: true })
onBeforeUnmount(() => detailRequest?.abort())
</script>

<style src="@/styles/annotations.css"></style>
