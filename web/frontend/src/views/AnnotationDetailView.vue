<template>
  <section class="annotation-page" aria-labelledby="annotation-detail-heading">
    <router-link class="back-link" :to="{ name: 'Annotations', query: taskId ? { task: taskId } : {} }">返回标注记录</router-link>
    <div v-if="loading" class="annotation-skeleton annotation-skeleton--detail" aria-label="正在加载标注记录详情" />
    <div v-else-if="error" class="state-panel state-panel--error" role="alert">
      <strong>标注记录详情加载失败</strong><span>{{ error }}</span>
      <n-button size="small" @click="loadAnnotation">重试</n-button>
    </div>
    <article v-else-if="annotation" class="annotation-detail">
      <header class="annotation-detail__header">
        <div>
          <p class="eyebrow">标注记录 #{{ annotation.id }}</p>
          <h2 id="annotation-detail-heading">{{ annotation.file_name }}</h2>
          <p v-if="!isEditing">{{ annotation.description || '暂无整段描述' }}</p>
        </div>
        <n-button
          v-if="!isEditing"
          secondary
          :aria-label="`编辑 ${annotation.file_name} 的标注记录`"
          @click="startEditing"
        >编辑记录</n-button>
      </header>

      <form v-if="isEditing" class="annotation-editor" novalidate @submit.prevent="saveAnnotation">
        <div class="editor-field">
          <label for="annotation-description">整段描述</label>
          <n-input
            v-model:value="draft.description"
            type="textarea"
            :input-props="{ id: 'annotation-description', name: 'description' }"
            :autosize="{ minRows: 3, maxRows: 8 }"
            :status="fieldErrors.description ? 'error' : undefined"
          />
          <p v-if="fieldErrors.description" class="field-error">{{ fieldErrors.description }}</p>
        </div>
        <div class="editor-field">
          <label for="annotation-tags">标签</label>
          <n-input v-model:value="draft.tags" :input-props="{ id: 'annotation-tags', name: 'tags' }" placeholder="用逗号分隔多个标签" />
          <p class="field-help">用逗号分隔多个标签，保存时会去除首尾空格。</p>
          <p v-if="fieldErrors.tags" class="field-error">{{ fieldErrors.tags }}</p>
        </div>

        <section class="segment-editor" aria-labelledby="segment-editor-heading">
          <div class="detail-section__heading">
            <div><p class="eyebrow">JSON 分段</p><h3 id="segment-editor-heading">编辑分段</h3></div>
            <n-button size="small" secondary attr-type="button" @click="addSegment">新增分段</n-button>
          </div>
          <div v-if="draft.segments.length" class="segment-editor__rows">
            <fieldset v-for="(segment, index) in draft.segments" :key="segment.key" class="segment-editor__row">
              <legend>分段 {{ index + 1 }}</legend>
              <div class="segment-time-fields">
                <div class="editor-field">
                  <label :for="`segment-${index}-start`">开始时间（秒）</label>
                  <n-input-number v-model:value="segment.start_seconds" :input-props="{ id: `segment-${index}-start`, name: `segments.${index}.start_seconds` }" :min="0" />
                  <p v-if="segmentErrors[index]?.start_seconds" class="field-error">{{ segmentErrors[index]?.start_seconds }}</p>
                </div>
                <div class="editor-field">
                  <label :for="`segment-${index}-end`">结束时间（秒）</label>
                  <n-input-number v-model:value="segment.end_seconds" :input-props="{ id: `segment-${index}-end`, name: `segments.${index}.end_seconds` }" :min="0" />
                  <p v-if="segmentErrors[index]?.end_seconds" class="field-error">{{ segmentErrors[index]?.end_seconds }}</p>
                </div>
              </div>
              <div class="editor-field">
                <label :for="`segment-${index}-description`">分段描述</label>
                <n-input v-model:value="segment.description" :input-props="{ id: `segment-${index}-description`, name: `segments.${index}.description` }" />
                <p v-if="segmentErrors[index]?.description" class="field-error">{{ segmentErrors[index]?.description }}</p>
              </div>
              <n-button tertiary attr-type="button" size="small" :aria-label="`删除分段 ${index + 1}`" @click="removeSegment(index)">删除分段</n-button>
            </fieldset>
          </div>
          <div v-else class="compact-empty">当前没有分段，可新增分段或仅修改整段描述。</div>
        </section>

        <div v-if="saveError" class="inline-feedback is-error" role="alert">{{ saveError }}</div>
        <div class="editor-actions">
          <n-button attr-type="button" :disabled="saving" @click="cancelEditing">取消编辑</n-button>
          <n-button data-testid="save-annotation" type="primary" attr-type="submit" :loading="saving" :disabled="saving || !isDirty">保存修改</n-button>
        </div>
      </form>

      <div v-if="saveFeedback" class="inline-feedback is-success" role="status">{{ saveFeedback }}</div>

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
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import { onBeforeRouteLeave, useRoute } from 'vue-router'
import { annotationsApi } from '@/api'
import SegmentTimeline from '@/components/SegmentTimeline.vue'
import type { AnnotationSegment, AnnotationUpdate, VideoAnnotation } from '@/types'
import { formatSeconds, parsePositiveInteger, statusLabel } from '@/utils/presentation'

const props = defineProps<{ id: string }>()
const route = useRoute()
const taskId = parsePositiveInteger(route.query.task)
const annotation = ref<VideoAnnotation | null>(null)
const loading = ref(true)
const error = ref('')
const failedKeyframes = ref(new Set<number>())
const isEditing = ref(false)
const saving = ref(false)
const saveError = ref('')
const saveFeedback = ref('')
const fieldErrors = reactive<{ description?: string; tags?: string }>({})
const segmentErrors = ref<Record<number, Partial<Record<keyof AnnotationSegment, string>>>>({})
type DraftSegment = AnnotationSegment & { key: number }
const draft = reactive<{ description: string; tags: string; segments: DraftSegment[] }>({ description: '', tags: '', segments: [] })
let segmentKey = 0
let detailRequest: AbortController | undefined
const keyframes = computed(() => annotation.value?.keyframes ?? [])
const segments = computed(() => annotation.value?.segments ?? [])
const timelineDuration = computed(() => {
  const duration = annotation.value?.duration_seconds
  return typeof duration === 'number' && Number.isFinite(duration) && duration > 0 ? duration : null
})
const parsedTags = computed(() => draft.tags.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean))
const draftSegments = computed<AnnotationSegment[]>(() => draft.segments.map(({ start_seconds, end_seconds, description }) => ({ start_seconds, end_seconds, description: description.trim() })))
const isDirty = computed(() => {
  if (!annotation.value || !isEditing.value) return false
  return draft.description.trim() !== (annotation.value.description ?? '')
    || JSON.stringify(parsedTags.value) !== JSON.stringify(annotation.value.tags)
    || JSON.stringify(draftSegments.value) !== JSON.stringify(annotation.value.segments)
})

function resetDraft() {
  if (!annotation.value) return
  draft.description = annotation.value.description ?? ''
  draft.tags = annotation.value.tags.join(', ')
  draft.segments = annotation.value.segments.map((segment) => ({ ...segment, key: ++segmentKey }))
  clearFormErrors()
}
function clearFormErrors() {
  fieldErrors.description = undefined
  fieldErrors.tags = undefined
  segmentErrors.value = {}
  saveError.value = ''
}
function startEditing() {
  resetDraft()
  saveFeedback.value = ''
  isEditing.value = true
}
function cancelEditing() {
  resetDraft()
  isEditing.value = false
}
function addSegment() {
  draft.segments.push({ key: ++segmentKey, start_seconds: 0, end_seconds: 0, description: '' })
}
function removeSegment(index: number) {
  draft.segments.splice(index, 1)
  segmentErrors.value = {}
}
function validateDraft() {
  clearFormErrors()
  if (!draft.description.trim()) fieldErrors.description = '整段描述不能为空。'
  const errors: typeof segmentErrors.value = {}
  draft.segments.forEach((segment, index) => {
    const row: Partial<Record<keyof AnnotationSegment, string>> = {}
    if (!Number.isFinite(segment.start_seconds) || segment.start_seconds < 0) row.start_seconds = '开始时间必须是非负数。'
    if (!Number.isFinite(segment.end_seconds) || segment.end_seconds < 0) row.end_seconds = '结束时间必须是非负数。'
    else if (Number.isFinite(segment.start_seconds) && segment.end_seconds < segment.start_seconds) row.end_seconds = '结束时间不能早于开始时间。'
    else if (timelineDuration.value !== null && segment.end_seconds > timelineDuration.value) row.end_seconds = `结束时间不能超过视频时长 ${timelineDuration.value} 秒。`
    if (!segment.description.trim()) row.description = '分段描述不能为空。'
    if (Object.keys(row).length) errors[index] = row
  })
  segmentErrors.value = errors
  return !fieldErrors.description && Object.keys(errors).length === 0
}
function changedPayload(): AnnotationUpdate {
  if (!annotation.value) return {}
  const payload: AnnotationUpdate = {}
  const description = draft.description.trim()
  if (description !== (annotation.value.description ?? '')) payload.description = description
  if (JSON.stringify(parsedTags.value) !== JSON.stringify(annotation.value.tags)) payload.tags = parsedTags.value
  if (JSON.stringify(draftSegments.value) !== JSON.stringify(annotation.value.segments)) payload.segments = draftSegments.value
  return payload
}
function applyServerErrors(cause: unknown) {
  if (!isAxiosError<{ detail?: unknown }>(cause)) return false
  const detail = cause.response?.data?.detail
  if (typeof detail === 'string') {
    const segmentMatch = detail.match(/第\s*(\d+)\s*个分段/)
    if (segmentMatch) {
      const index = Number(segmentMatch[1]) - 1
      segmentErrors.value[index] = { description: detail }
    } else if (detail.includes('标签')) fieldErrors.tags = detail
    else if (detail.includes('描述')) fieldErrors.description = detail
    else saveError.value = detail
    return true
  }
  if (!Array.isArray(detail)) return false
  for (const issue of detail) {
    if (!issue || typeof issue !== 'object') continue
    const record = issue as { loc?: unknown; msg?: unknown }
    const loc = Array.isArray(record.loc) ? record.loc : []
    const message = typeof record.msg === 'string' ? record.msg : '输入不符合服务端要求。'
    if (loc.includes('description')) fieldErrors.description = message
    else if (loc.includes('tags')) fieldErrors.tags = message
    else {
      const segmentPosition = loc.indexOf('segments')
      const index = segmentPosition >= 0 && typeof loc[segmentPosition + 1] === 'number' ? loc[segmentPosition + 1] as number : -1
      const field = loc.at(-1)
      if (index >= 0 && (field === 'start_seconds' || field === 'end_seconds' || field === 'description')) {
        segmentErrors.value[index] = { ...segmentErrors.value[index], [field]: message }
      } else saveError.value = message
    }
  }
  return true
}
async function saveAnnotation() {
  if (!annotation.value || saving.value || !isDirty.value || !validateDraft()) return
  saving.value = true
  const payload = changedPayload()
  try {
    const { data } = await annotationsApi.update(annotation.value.id, payload)
    annotation.value = data
    isEditing.value = false
    saveFeedback.value = data.indexed ? '修改已保存。' : '修改已保存，知识库内容已失效；当前记录未入库。'
  } catch (cause: unknown) {
    if (!applyServerErrors(cause)) saveError.value = '保存失败，修改内容已保留，请稍后重试。'
  } finally {
    saving.value = false
  }
}
function handleBeforeUnload(event: BeforeUnloadEvent) {
  if (!isDirty.value) return
  event.preventDefault()
  event.returnValue = ''
}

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
    isEditing.value = false
    saveFeedback.value = ''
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
onBeforeRouteLeave(() => !isDirty.value || window.confirm('这条标注记录有未保存修改，确定离开并放弃修改吗？'))
window.addEventListener('beforeunload', handleBeforeUnload)
onBeforeUnmount(() => {
  detailRequest?.abort()
  window.removeEventListener('beforeunload', handleBeforeUnload)
})
</script>

<style src="@/styles/annotations.css"></style>
