<template>
  <section class="annotation-page" aria-labelledby="annotation-detail-heading">
    <router-link class="back-link" :to="returnTarget">{{ returnLabel }}</router-link>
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
          :disabled="reingesting"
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
                  <p v-if="segmentErrors[index]?.start_seconds" :id="`segment-${index}-start-error`" class="field-error">{{ segmentErrors[index]?.start_seconds }}</p>
                </div>
                <div class="editor-field">
                  <label :for="`segment-${index}-end`">结束时间（秒）</label>
                  <n-input-number v-model:value="segment.end_seconds" :input-props="{ id: `segment-${index}-end`, name: `segments.${index}.end_seconds` }" :min="0" />
                  <p v-if="segmentErrors[index]?.end_seconds" :id="`segment-${index}-end-error`" class="field-error">{{ segmentErrors[index]?.end_seconds }}</p>
                </div>
              </div>
              <div class="editor-field">
                <label :for="`segment-${index}-description`">分段描述</label>
                <n-input v-model:value="segment.description" :input-props="{ id: `segment-${index}-description`, name: `segments.${index}.description` }" />
                <p v-if="segmentErrors[index]?.description" :id="`segment-${index}-description-error`" class="field-error">{{ segmentErrors[index]?.description }}</p>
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

      <section v-if="(!annotation.indexed || reingestFeedback) && !isEditing" class="reingest-panel" aria-labelledby="reingest-heading">
        <div>
          <p class="eyebrow">知识库状态</p>
          <h3 id="reingest-heading">重新入库</h3>
          <p v-if="!annotation.indexed">这条标注记录当前无法被知识库检索，可在确认人工修改后重新入库。</p>
        </div>
        <n-button
          v-if="!annotation.indexed"
          data-testid="reingest-annotation"
          type="primary"
          :loading="reingesting"
          :disabled="reingesting"
          @click="reingestAnnotation"
        >{{ reingesting ? '正在重新入库' : '重新入库' }}</n-button>
        <div
          v-if="reingestFeedback"
          data-testid="reingest-feedback"
          class="inline-feedback"
          :class="`is-${reingestFeedback.kind}`"
          :role="reingestFeedback.kind === 'error' ? 'alert' : 'status'"
        >{{ reingestFeedback.message }}</div>
      </section>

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
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, type RouteLocationRaw } from 'vue-router'
import { annotationsApi } from '@/api'
import SegmentTimeline from '@/components/SegmentTimeline.vue'
import type { AnnotationSegment, VideoAnnotation } from '@/types'
import {
  annotationUpdateErrors,
  buildAnnotationUpdate,
  validateAnnotationDraft,
  type AnnotationDraft,
} from '@/utils/annotationEditing'
import {
  annotationReingestFeedback,
  annotationReingestRequestError,
  type AnnotationReingestFeedback,
} from '@/utils/annotationReingest'
import { formatSeconds, parsePositiveInteger, statusLabel } from '@/utils/presentation'

const props = defineProps<{ id: string }>()
const route = useRoute()
const taskId = parsePositiveInteger(route.query.task)
const returnToSearch = computed(() => {
  const returnTo = route.query.return_to
  return typeof returnTo === 'string' && returnTo.startsWith('/search') ? returnTo : null
})
const fromTaskId = parsePositiveInteger(route.query.fromTask)
const returnLabel = computed(() => returnToSearch.value ? '返回检索结果' : fromTaskId ? '返回任务详情' : '返回标注记录')
const returnTarget = computed<RouteLocationRaw>(() => {
  if (returnToSearch.value) return returnToSearch.value
  if (!fromTaskId) return { name: 'Annotations', query: taskId ? { task: taskId } : {} }
  const taskFilter = Array.isArray(route.query.taskFilter) ? route.query.taskFilter[0] : route.query.taskFilter
  const taskAnnotation = parsePositiveInteger(route.query.taskAnnotation)
  return {
    name: 'TaskDetail',
    params: { id: fromTaskId },
    query: {
      ...(taskFilter && taskFilter !== 'all' ? { video: taskFilter } : {}),
      ...(taskAnnotation ? { annotation: taskAnnotation } : {}),
    },
  }
})
const annotation = ref<VideoAnnotation | null>(null)
const loading = ref(true)
const error = ref('')
const failedKeyframes = ref(new Set<number>())
const isEditing = ref(false)
const saving = ref(false)
const saveError = ref('')
const saveFeedback = ref('')
const reingesting = ref(false)
const reingestFeedback = ref<AnnotationReingestFeedback | null>(null)
const fieldErrors = reactive<{ description?: string; tags?: string }>({})
const segmentErrors = ref<Record<number, Partial<Record<keyof AnnotationSegment, string>>>>({})
const draft = reactive<AnnotationDraft>({ description: '', tags: '', segments: [] })
let segmentKey = 0
let detailRequest: AbortController | undefined
let reingestRequest: AbortController | undefined
const keyframes = computed(() => annotation.value?.keyframes ?? [])
const segments = computed(() => annotation.value?.segments ?? [])
const timelineDuration = computed(() => {
  const duration = annotation.value?.duration_seconds
  return typeof duration === 'number' && Number.isFinite(duration) && duration > 0 ? duration : null
})
const isDirty = computed(() => {
  if (!annotation.value || !isEditing.value) return false
  return Object.keys(buildAnnotationUpdate(annotation.value, draft)).length > 0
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
  reingestFeedback.value = null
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
  const errors = validateAnnotationDraft(draft, timelineDuration.value)
  Object.assign(fieldErrors, errors.fieldErrors)
  segmentErrors.value = errors.segmentErrors
  return Object.keys(errors.fieldErrors).length === 0 && Object.keys(errors.segmentErrors).length === 0
}
async function saveAnnotation() {
  if (!annotation.value || saving.value || !isDirty.value || !validateDraft()) return
  saving.value = true
  const payload = buildAnnotationUpdate(annotation.value, draft)
  try {
    const { data } = await annotationsApi.update(annotation.value.id, payload)
    annotation.value = data
    isEditing.value = false
    reingestFeedback.value = null
    saveFeedback.value = data.indexed ? '修改已保存。' : '修改已保存，知识库内容已失效；当前记录未入库。'
  } catch (cause: unknown) {
    const errors = annotationUpdateErrors(cause)
    if (errors) {
      Object.assign(fieldErrors, errors.fieldErrors)
      segmentErrors.value = errors.segmentErrors
      saveError.value = errors.saveError
    } else saveError.value = '保存失败，修改内容已保留，请稍后重试。'
  } finally {
    saving.value = false
  }
}
async function reingestAnnotation() {
  if (!annotation.value || annotation.value.indexed || reingesting.value) return
  const controller = new AbortController()
  const annotationId = annotation.value.id
  reingestRequest = controller
  reingesting.value = true
  reingestFeedback.value = null
  try {
    const { data } = await annotationsApi.reingest(annotationId, controller.signal)
    if (reingestRequest !== controller || annotation.value?.id !== annotationId) return
    annotation.value = { ...annotation.value, indexed: data.indexed }
    reingestFeedback.value = annotationReingestFeedback(data)
  } catch (cause: unknown) {
    if (controller.signal.aborted || reingestRequest !== controller) return
    reingestFeedback.value = annotationReingestRequestError(cause)
  } finally {
    if (reingestRequest === controller) {
      reingestRequest = undefined
      reingesting.value = false
    }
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
  reingestRequest?.abort()
  reingestRequest = undefined
  reingesting.value = false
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
    reingestFeedback.value = null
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
onBeforeRouteUpdate(() => !isDirty.value || window.confirm('这条标注记录有未保存修改，确定离开并放弃修改吗？'))
window.addEventListener('beforeunload', handleBeforeUnload)
onBeforeUnmount(() => {
  detailRequest?.abort()
  reingestRequest?.abort()
  window.removeEventListener('beforeunload', handleBeforeUnload)
})
</script>

<style src="@/styles/annotations.css"></style>
