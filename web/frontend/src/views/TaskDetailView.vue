<template>
  <section class="task-detail-page" aria-labelledby="task-detail-heading">
    <router-link class="task-detail-back" :to="{ name: 'Tasks' }">返回任务列表</router-link>

    <div v-if="initialLoading" class="task-detail-skeleton" aria-label="正在加载任务详情" />
    <div v-else-if="loadError || !effectiveTask" class="task-detail-state is-error" role="alert">
      <strong>任务详情加载失败</strong>
      <span>{{ loadError || '该任务可能已被删除。' }}</span>
      <n-button size="small" @click="loadTask">重试</n-button>
    </div>

    <template v-else>
      <header class="task-detail-header">
        <div>
          <p class="eyebrow">任务 #{{ effectiveTask.id }}</p>
          <h2 id="task-detail-heading">{{ effectiveTask.name }}</h2>
          <p>实时查看处理进度，并从产出记录继续复核关键帧与分段。</p>
        </div>
        <div class="task-detail-actions" aria-label="任务操作">
          <n-button
            v-if="effectiveTask.status === 'pending'"
            data-testid="start-task"
            type="primary"
            :loading="submittingAction === 'start'"
            :disabled="submittingAction !== null"
            @click="handleStart"
          >{{ submittingAction === 'start' ? '正在启动任务…' : '开始任务' }}</n-button>
          <n-button
            v-if="effectiveTask.status === 'processing'"
            data-testid="cancel-task"
            secondary
            :loading="submittingAction === 'cancel'"
            :disabled="submittingAction !== null || cancelRequested"
            @click="handleCancel"
          >{{ cancelRequested ? '等待任务停止…' : submittingAction === 'cancel' ? '正在发送取消请求…' : '取消任务' }}</n-button>
          <n-button
            v-if="effectiveTask.status === 'failed' || effectiveTask.status === 'partial'"
            data-testid="retry-task"
            type="primary"
            :loading="submittingAction === 'retry'"
            :disabled="submittingAction !== null"
            @click="handleRetry"
          >{{ submittingAction === 'retry' ? '正在重试失败视频…' : '重试失败视频' }}</n-button>
          <n-button
            v-if="effectiveTask.status === 'completed' || effectiveTask.status === 'partial'"
            data-testid="download-annotations"
            secondary
            :loading="downloading"
            :disabled="downloading"
            @click="handleDownload"
          >{{ downloading ? '正在准备下载…' : '下载任务标注数据' }}</n-button>
          <n-button secondary :loading="refreshing" :disabled="refreshing" @click="manualRefresh">刷新详情</n-button>
        </div>
      </header>

      <p
        v-if="actionFeedback"
        data-testid="task-action-feedback"
        class="task-detail-feedback"
        :class="`is-${actionFeedback.kind}`"
        :role="actionFeedback.kind === 'error' ? 'alert' : 'status'"
      >{{ actionFeedback.message }}</p>

      <p
        v-if="downloadFeedback"
        data-testid="download-feedback"
        class="task-detail-feedback"
        :class="`is-${downloadFeedback.kind}`"
        :role="downloadFeedback.kind === 'error' ? 'alert' : 'status'"
      >{{ downloadFeedback.message }}</p>

      <section class="task-progress-panel" aria-labelledby="task-progress-heading">
        <div class="task-progress-panel__heading">
          <div>
            <p class="eyebrow">实时执行</p>
            <h3 id="task-progress-heading">处理进度</h3>
          </div>
          <span data-testid="task-lifecycle" class="task-detail-status" :class="`is-${effectiveTask.status}`">
            {{ statusLabel(effectiveTask.status) }}
          </span>
        </div>

        <dl data-testid="task-statistics" class="task-detail-statistics">
          <div><dt>总量</dt><dd>{{ effectiveTask.total_videos }}</dd></div>
          <div><dt>已处理</dt><dd>{{ effectiveTask.processed_videos }}</dd></div>
          <div><dt>成功</dt><dd>{{ effectiveTask.successful_videos }}</dd></div>
          <div><dt>失败</dt><dd>{{ effectiveTask.failed_videos }}</dd></div>
        </dl>

        <div data-testid="task-progress" class="task-detail-progress">
          <div><span>总体进度</span><strong>{{ progressPercentage }}%</strong></div>
          <progress :value="progressPercentage" max="100">{{ progressPercentage }}%</progress>
        </div>

        <div class="task-runtime-context">
          <div data-testid="current-video">
            <span>当前视频</span>
            <strong>{{ effectiveTask.current_video || currentVideoFallback }}</strong>
          </div>
          <div data-testid="realtime-status" class="task-realtime-status" :class="`is-${connectionState}`" role="status">
            <span>实时通道</span>
            <strong>{{ realtimeStatusText }}</strong>
          </div>
        </div>

        <p v-if="fallbackNotice" data-testid="provider-fallback" class="task-detail-feedback is-warning" role="status">
          <strong>Provider 降级：</strong>{{ fallbackNotice }}
        </p>
        <p v-if="retryNotice" class="task-detail-feedback is-warning" role="status">{{ retryNotice }}</p>
      </section>

      <section class="task-detail-panel" aria-labelledby="task-information-heading">
        <div class="task-progress-panel__heading">
          <div><p class="eyebrow">执行配置</p><h3 id="task-information-heading">任务信息</h3></div>
        </div>
        <dl class="task-information-grid">
          <div><dt>任务 ID</dt><dd>{{ effectiveTask.id }}</dd></div>
          <div><dt>并发数</dt><dd>{{ effectiveTask.max_workers }}</dd></div>
          <div><dt>创建时间</dt><dd>{{ formatDateTime(effectiveTask.created_at) }}</dd></div>
          <div><dt>开始时间</dt><dd>{{ formatDateTime(effectiveTask.started_at) }}</dd></div>
          <div><dt>完成时间</dt><dd>{{ formatDateTime(effectiveTask.completed_at) }}</dd></div>
        </dl>
      </section>

      <section class="task-detail-panel" aria-labelledby="task-annotations-heading">
        <div class="task-annotation-toolbar">
          <div>
            <p class="eyebrow">任务产出</p>
            <h3 id="task-annotations-heading">标注记录</h3>
            <p>筛选任务内的视频状态，展开摘要或继续进入关键帧与分段复核。</p>
          </div>
          <label class="task-annotation-filter">
            <span>记录状态</span>
            <select :value="videoFilter" @change="handleFilterChange">
              <option value="all">全部</option>
              <option value="completed">已完成</option>
              <option value="failed">失败</option>
              <option value="pending">待处理与处理中</option>
            </select>
          </label>
        </div>

        <div v-if="filteredAnnotations.length" class="task-annotation-list">
          <article v-for="item in filteredAnnotations" :key="item.id" class="task-annotation-row">
            <div class="task-annotation-row__heading">
              <div>
                <strong>{{ item.file_name }}</strong>
                <span class="task-detail-status" :class="`is-${item.status}`">{{ statusLabel(item.status) }}</span>
                <span v-if="item.is_abnormal" class="task-detail-status is-failed">异常</span>
              </div>
              <div class="task-annotation-row__actions">
                <button type="button" class="task-detail-text-button" @click="toggleAnnotation(item.id)">
                  {{ expandedAnnotationId === item.id ? '收起摘要' : '展开摘要' }}
                </button>
                <router-link
                  class="task-detail-link"
                  :data-testid="`review-annotation-${item.id}`"
                  :to="annotationDetailTarget(item.id)"
                >复核关键帧与分段</router-link>
              </div>
            </div>
            <dl class="task-annotation-facts">
              <div><dt>时长</dt><dd>{{ formatDuration(item.duration_seconds) }}</dd></div>
              <div><dt>Provider</dt><dd>{{ item.provider_name || '尚未产出' }}</dd></div>
              <div><dt>入库状态</dt><dd>{{ item.indexed ? '已入库' : '未入库' }}</dd></div>
            </dl>
            <div
              v-if="expandedAnnotationId === item.id"
              :data-testid="`annotation-summary-${item.id}`"
              class="task-annotation-summary"
            >
              <p>{{ item.description || '暂无整段描述。' }}</p>
              <p v-if="item.error_message" class="is-error">{{ item.error_message }}</p>
              <div v-if="item.tags.length" class="task-annotation-tags">
                <span v-for="tag in item.tags" :key="tag">{{ tag }}</span>
              </div>
            </div>
          </article>
        </div>
        <div v-else class="task-detail-empty">当前筛选条件下没有标注记录。</div>
      </section>
    </template>
  </section>
</template>

<script setup lang="ts">
import { NButton } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter, type RouteLocationRaw } from 'vue-router'

import { annotationsApi } from '@/api'
import { useTaskProgressSocket } from '@/composables/useTaskProgressSocket'
import { useTaskStore } from '@/stores/task'
import type { Task, TaskStatus, WsProgressData } from '@/types'
import { apiErrorMessage } from '@/utils/apiErrors'
import { formatDateTime, formatSeconds, statusLabel } from '@/utils/presentation'

type VideoFilter = 'all' | 'completed' | 'failed' | 'pending'
type TaskAction = 'start' | 'cancel' | 'retry'
type Feedback = { kind: 'success' | 'warning' | 'error' | 'progress'; message: string }
type LiveTaskPatch = Partial<Pick<Task,
  'status' | 'total_videos' | 'processed_videos' | 'successful_videos' | 'failed_videos' | 'current_video' | 'progress'>>

const AUTHORITY_REFRESH_THROTTLE_MS = 2_000
const terminalStatuses: TaskStatus[] = ['completed', 'failed', 'cancelled', 'partial']
const props = defineProps<{ id: string }>()
const route = useRoute()
const router = useRouter()
const taskStore = useTaskStore()
const taskId = computed(() => Number(props.id))
const initialLoading = ref(true)
const refreshing = ref(false)
const loadError = ref('')
const submittingAction = ref<TaskAction | null>(null)
const cancelRequested = ref(false)
const actionFeedback = ref<Feedback | null>(null)
const downloading = ref(false)
const downloadFeedback = ref<Feedback | null>(null)
const fallbackNotice = ref('')
const retryNotice = ref('')
const livePatch = ref<LiveTaskPatch>({})
let liveRevision = 0
let lastAuthorityRefreshAt = 0
let refreshTimer: ReturnType<typeof setTimeout> | undefined

const task = computed(() => taskStore.currentTask?.id === taskId.value ? taskStore.currentTask : null)
const effectiveTask = computed<Task | null>(() => task.value ? { ...task.value, ...livePatch.value } : null)
const videoFilter = computed<VideoFilter>(() => {
  const value = Array.isArray(route.query.video) ? route.query.video[0] : route.query.video
  return value === 'completed' || value === 'failed' || value === 'pending' ? value : 'all'
})
const expandedAnnotationId = computed(() => {
  const value = Array.isArray(route.query.annotation) ? route.query.annotation[0] : route.query.annotation
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
})
const filteredAnnotations = computed(() => {
  const annotations = task.value?.video_annotations ?? []
  if (videoFilter.value === 'completed') return annotations.filter((item) => item.status === 'completed')
  if (videoFilter.value === 'failed') return annotations.filter((item) => item.status === 'failed')
  if (videoFilter.value === 'pending') return annotations.filter((item) => item.status === 'pending' || item.status === 'processing')
  return annotations
})
const progressPercentage = computed(() => {
  if (Object.prototype.hasOwnProperty.call(livePatch.value, 'progress')) {
    return clampProgress(livePatch.value.progress ?? 0)
  }
  if (Object.prototype.hasOwnProperty.call(livePatch.value, 'processed_videos')
    || Object.prototype.hasOwnProperty.call(livePatch.value, 'total_videos')) {
    const total = effectiveTask.value?.total_videos ?? 0
    if (total <= 0) return 0
    return clampProgress(((effectiveTask.value?.processed_videos ?? 0) / total) * 100)
  }
  return clampProgress(task.value?.progress ?? 0)
})
const currentVideoFallback = computed(() => {
  const status = effectiveTask.value?.status
  return status !== undefined && terminalStatuses.includes(status) ? '当前运行已结束' : '等待下一个视频'
})

const {
  connectionState,
  reconnectAttempt,
  hasReconnected,
  lastData: wsProgress,
  connect,
  stop,
} = useTaskProgressSocket(taskId)

const realtimeStatusText = computed(() => {
  if (connectionState.value === 'connecting') return '正在连接实时进度'
  if (connectionState.value === 'connected') return hasReconnected.value ? '实时连接已恢复' : '实时连接中'
  if (connectionState.value === 'reconnecting') return `实时连接已断开，正在重连（第 ${reconnectAttempt.value} 次）`
  if (connectionState.value === 'disconnected') return '实时连接已断开，请刷新详情后重试'
  return effectiveTask.value?.status === 'processing' ? '实时连接未启动' : '实时更新已结束'
})

function formatDuration(value: number | null) {
  return typeof value === 'number' ? formatSeconds(value) : '未知'
}

function clampProgress(value: number) {
  return Number.isFinite(value) ? Math.min(100, Math.max(0, Math.round(value))) : 0
}

async function refreshAuthority(mode: 'initial' | 'manual' | 'scheduled') {
  if (refreshTimer !== undefined) clearTimeout(refreshTimer)
  refreshTimer = undefined
  const requestedId = taskId.value
  const revisionAtStart = liveRevision
  if (mode === 'initial') initialLoading.value = true
  if (mode === 'manual') refreshing.value = true
  try {
    await taskStore.fetchTask(requestedId)
  } catch (cause: unknown) {
    if (taskId.value !== requestedId) return
    if (mode === 'initial') loadError.value = apiErrorMessage(cause, '无法读取该任务。')
    else actionFeedback.value = { kind: 'error', message: apiErrorMessage(cause, '刷新任务详情失败，请稍后重试。') }
    return
  } finally {
    if (taskId.value === requestedId) {
      if (mode === 'initial') initialLoading.value = false
      if (mode === 'manual') refreshing.value = false
    }
  }
  if (taskId.value !== requestedId) return
  if (revisionAtStart === liveRevision) livePatch.value = {}
  lastAuthorityRefreshAt = Date.now()
  loadError.value = ''
}

function scheduleAuthorityRefresh() {
  if (refreshTimer !== undefined) return
  const wait = Math.max(0, AUTHORITY_REFRESH_THROTTLE_MS - (Date.now() - lastAuthorityRefreshAt))
  refreshTimer = setTimeout(() => void refreshAuthority('scheduled'), wait)
}

async function loadTask() {
  const requestedId = taskId.value
  await refreshAuthority('initial')
  if (taskId.value !== requestedId) return
  if (task.value?.status === 'processing') connect()
}

async function manualRefresh() {
  const requestedId = taskId.value
  await refreshAuthority('manual')
  if (taskId.value !== requestedId) return
  if (effectiveTask.value?.status === 'processing') connect()
}

function applyLivePatch(data: WsProgressData) {
  const next: LiveTaskPatch = { ...livePatch.value }
  const keys: (keyof LiveTaskPatch)[] = [
    'status', 'total_videos', 'processed_videos', 'successful_videos', 'failed_videos', 'current_video', 'progress',
  ]
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(data, key)) {
      Object.assign(next, { [key]: data[key as keyof WsProgressData] })
    }
  }
  liveRevision += 1
  livePatch.value = next
  taskStore.updateTaskInList({ id: taskId.value, ...next })
}

watch(wsProgress, (data) => {
  if (!data || data.task_id !== taskId.value || !task.value) return
  applyLivePatch(data)
  if (data.event === 'provider_fallback') {
    fallbackNotice.value = data.message || `${data.from_provider || '当前 Provider'} 已切换至 ${data.to_provider || '下一 Provider'}`
  } else if (data.message?.includes('重试') || data.message?.toLowerCase().includes('retry')) {
    retryNotice.value = data.message
  }
  if (data.status && terminalStatuses.includes(data.status)) {
    cancelRequested.value = false
    retryNotice.value = ''
    stop()
  }
  if (data.event !== 'provider_fallback') scheduleAuthorityRefresh()
})

function setLiveStatus(status: TaskStatus) {
  liveRevision += 1
  livePatch.value = { ...livePatch.value, status }
  taskStore.updateTaskInList({ id: taskId.value, status })
}

async function handleStart() {
  if (submittingAction.value || effectiveTask.value?.status !== 'pending') return
  submittingAction.value = 'start'
  actionFeedback.value = null
  const requestedId = taskId.value
  try {
    await taskStore.startTask(requestedId)
    if (taskId.value !== requestedId) return
    setLiveStatus('processing')
    cancelRequested.value = false
    fallbackNotice.value = ''
    actionFeedback.value = { kind: 'success', message: '任务已开始，实时进度连接正在建立。' }
    connect()
    scheduleAuthorityRefresh()
  } catch (cause: unknown) {
    if (taskId.value !== requestedId) return
    actionFeedback.value = { kind: 'error', message: apiErrorMessage(cause, '启动任务失败。') }
  } finally {
    if (taskId.value === requestedId) submittingAction.value = null
  }
}

async function handleCancel() {
  if (submittingAction.value || cancelRequested.value || effectiveTask.value?.status !== 'processing') return
  submittingAction.value = 'cancel'
  actionFeedback.value = null
  const requestedId = taskId.value
  try {
    await taskStore.cancelTask(requestedId)
    if (taskId.value !== requestedId) return
    cancelRequested.value = true
    actionFeedback.value = { kind: 'warning', message: '任务取消请求已发送，等待当前处理安全停止。' }
  } catch (cause: unknown) {
    if (taskId.value !== requestedId) return
    actionFeedback.value = { kind: 'error', message: apiErrorMessage(cause, '取消任务失败。') }
  } finally {
    if (taskId.value === requestedId) submittingAction.value = null
  }
}

async function handleRetry() {
  if (submittingAction.value || !effectiveTask.value) return
  if (!['failed', 'partial'].includes(effectiveTask.value.status)) return
  submittingAction.value = 'retry'
  actionFeedback.value = null
  const requestedId = taskId.value
  try {
    await taskStore.retryTask(requestedId)
    if (taskId.value !== requestedId) return
    setLiveStatus('processing')
    cancelRequested.value = false
    fallbackNotice.value = ''
    retryNotice.value = '失败视频已重新排队。'
    actionFeedback.value = { kind: 'success', message: '重试已开始，实时进度连接正在建立。' }
    connect()
    scheduleAuthorityRefresh()
  } catch (cause: unknown) {
    if (taskId.value !== requestedId) return
    actionFeedback.value = { kind: 'error', message: apiErrorMessage(cause, '重试任务失败。') }
  } finally {
    if (taskId.value === requestedId) submittingAction.value = null
  }
}

async function handleDownload() {
  if (downloading.value) return
  downloading.value = true
  const requestedId = taskId.value
  downloadFeedback.value = { kind: 'progress', message: '正在生成任务标注数据，请稍候。' }
  try {
    const response = await annotationsApi.download(requestedId)
    const blob = new Blob([response.data], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `annotations_task_${requestedId}.json`
    anchor.click()
    URL.revokeObjectURL(url)
    if (taskId.value === requestedId) {
      downloadFeedback.value = { kind: 'success', message: '下载已开始，请在浏览器下载列表中查看。' }
    }
  } catch (cause: unknown) {
    if (taskId.value === requestedId) {
      downloadFeedback.value = { kind: 'error', message: apiErrorMessage(cause, '下载任务标注数据失败。') }
    }
  } finally {
    downloading.value = false
  }
}

function nextTaskQuery(video: VideoFilter, annotation: number | null) {
  const query = { ...route.query }
  if (video === 'all') delete query.video
  else query.video = video
  if (annotation === null) delete query.annotation
  else query.annotation = String(annotation)
  return query
}

function handleFilterChange(event: Event) {
  const value = (event.target as HTMLSelectElement).value as VideoFilter
  void router.replace({ query: nextTaskQuery(value, null) })
}

function toggleAnnotation(annotationId: number) {
  const next = expandedAnnotationId.value === annotationId ? null : annotationId
  void router.replace({ query: nextTaskQuery(videoFilter.value, next) })
}

function annotationDetailTarget(annotationId: number): RouteLocationRaw {
  return {
    name: 'AnnotationDetail',
    params: { id: annotationId },
    query: {
      fromTask: String(taskId.value),
      taskFilter: videoFilter.value,
      taskAnnotation: String(expandedAnnotationId.value ?? annotationId),
    },
  }
}

function resetForTaskChange() {
  if (refreshTimer !== undefined) clearTimeout(refreshTimer)
  refreshTimer = undefined
  liveRevision += 1
  livePatch.value = {}
  lastAuthorityRefreshAt = 0
  initialLoading.value = true
  refreshing.value = false
  loadError.value = ''
  submittingAction.value = null
  cancelRequested.value = false
  actionFeedback.value = null
  downloadFeedback.value = null
  fallbackNotice.value = ''
  retryNotice.value = ''
  stop()
}

watch(() => props.id, () => {
  resetForTaskChange()
  void loadTask()
}, { immediate: true })

onBeforeUnmount(() => {
  if (refreshTimer !== undefined) clearTimeout(refreshTimer)
  stop()
})
</script>

<style src="@/styles/taskDetail.css"></style>
