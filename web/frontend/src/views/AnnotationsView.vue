<template>
  <section class="annotation-page" aria-labelledby="annotation-list-heading">
    <header class="annotation-toolbar">
      <div>
        <p class="eyebrow">复核工作区</p>
        <h2 id="annotation-list-heading">标注记录</h2>
        <p class="section-intro">按任务检查描述质量、处理状态与知识库入库状态。</p>
      </div>
      <div class="annotation-actions">
        <n-select v-model:value="selectedTaskId" :options="taskOptions" aria-label="选择任务" placeholder="选择任务" clearable @update:value="handleTaskChange" />
        <n-button :disabled="!selectedTaskId || downloading" @click="handleDownloadAll">
          {{ downloading ? '正在准备下载…' : '下载任务标注数据' }}
        </n-button>
      </div>
    </header>

    <div v-if="taskError" class="state-panel state-panel--error" role="alert">
      <strong>任务列表不可用</strong><span>{{ taskError }}</span>
      <n-button size="small" @click="loadTasks">重新加载</n-button>
    </div>
    <div v-if="downloadFeedback" class="inline-feedback" :class="`is-${downloadFeedback.kind}`" role="status">{{ downloadFeedback.text }}</div>

    <div v-if="loading" class="annotation-skeletons" aria-label="正在加载标注记录">
      <div v-for="index in 3" :key="index" class="annotation-skeleton" />
    </div>
    <div v-else-if="annotationError" class="state-panel state-panel--error" role="alert">
      <strong>标注记录加载失败</strong><span>{{ annotationError }}</span>
      <n-button size="small" @click="reloadAnnotations">重试</n-button>
    </div>
    <div v-else-if="!selectedTaskId" class="state-panel">
      <strong>选择一个任务</strong><span>选择后将在这里显示该任务产生的标注记录。</span>
    </div>
    <div v-else-if="annotations.length === 0" class="state-panel">
      <strong>该任务暂无标注记录</strong><span>任务完成分析后，描述、标签和关键帧会出现在这里。</span>
    </div>
    <div v-else class="annotation-list">
      <article v-for="item in annotations" :key="item.id" class="annotation-row">
        <div class="annotation-row__identity">
          <span class="file-name">{{ item.file_name }}</span>
          <p>{{ item.description || '暂无整段描述' }}</p>
          <div v-if="item.tags.length" class="tag-list" aria-label="标签">
            <span v-for="tag in item.tags" :key="tag" class="domain-tag">{{ tag }}</span>
          </div>
        </div>
        <dl class="annotation-facts">
          <div><dt>时长</dt><dd>{{ formatDuration(item.duration_seconds) }}</dd></div>
          <div><dt>Provider</dt><dd>{{ item.provider_name || '未记录' }}</dd></div>
          <div><dt>处理状态</dt><dd>{{ statusLabel(item.status) }}</dd></div>
          <div><dt>入库状态</dt><dd>{{ item.indexed ? '已入库' : '未入库' }}</dd></div>
        </dl>
        <div class="annotation-row__status">
          <span v-if="item.is_abnormal" class="status-label is-error">异常记录</span>
          <span v-else class="status-label is-success">质量正常</span>
          <router-link class="detail-link" :to="detailLocation(item.id)" :aria-label="`查看 ${item.file_name} 的标注记录详情`">查看详情</router-link>
          <button type="button" class="delete-link" :aria-label="`删除 ${item.file_name} 的标注记录`" @click="requestDelete(item)">删除</button>
        </div>
      </article>
    </div>

    <div v-if="deleteCandidate" class="delete-confirmation" role="alertdialog" aria-labelledby="delete-title" aria-describedby="delete-consequence">
      <div>
        <p class="eyebrow">不可撤销</p>
        <h3 id="delete-title">确认删除 {{ deleteCandidate.file_name }}</h3>
        <p id="delete-consequence">标注记录、持久关键帧和知识库中的关联内容也会被移除。</p>
        <p v-if="deleteError" class="delete-error" role="alert">{{ deleteError }}</p>
      </div>
      <div class="confirmation-actions">
        <n-button :disabled="deleting" @click="cancelDelete">保留记录</n-button>
        <n-button type="error" :loading="deleting" data-testid="confirm-delete" @click="confirmDelete">{{ deleteError ? '重试删除' : '确认删除' }}</n-button>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { isAxiosError } from 'axios'
import { useRoute, useRouter } from 'vue-router'
import { annotationsApi, tasksApi } from '@/api'
import type { Task, VideoAnnotation } from '@/types'

type FeedbackKind = 'success' | 'error'
const route = useRoute()
const router = useRouter()
const annotations = ref<VideoAnnotation[]>([])
const taskList = ref<Task[]>([])
const selectedTaskId = ref<number | null>(parseTaskId(route.query.task))
const loading = ref(false)
const downloading = ref(false)
const taskError = ref('')
const annotationError = ref('')
const downloadFeedback = ref<{ kind: FeedbackKind; text: string } | null>(null)
const deleteCandidate = ref<VideoAnnotation | null>(null)
const deleting = ref(false)
const deleteError = ref('')
const taskOptions = computed(() => taskList.value.map((item) => ({ label: `${item.name} · ${statusLabel(item.status)}`, value: item.id })))

function parseTaskId(value: unknown) {
  const candidate = Array.isArray(value) ? value[0] : value
  const parsed = Number(candidate)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}
function apiErrorMessage(error: unknown, fallback: string) {
  if (isAxiosError<{ detail?: string }>(error) && typeof error.response?.data?.detail === 'string') return error.response.data.detail
  return fallback
}
function formatDuration(seconds: number | null) {
  return typeof seconds === 'number' && Number.isFinite(seconds) ? `${seconds.toFixed(1)} 秒` : '未知'
}
function statusLabel(status: string) {
  return ({ pending: '等待处理', processing: '处理中', completed: '处理完成', failed: '处理失败' })[status] ?? status
}
function detailLocation(id: number) {
  return { name: 'AnnotationDetail', params: { id }, query: selectedTaskId.value ? { task: selectedTaskId.value } : {} }
}
function requestDelete(item: VideoAnnotation) {
  deleteCandidate.value = item
  deleteError.value = ''
}
function cancelDelete() {
  if (deleting.value) return
  deleteCandidate.value = null
  deleteError.value = ''
}
async function confirmDelete() {
  if (!deleteCandidate.value || deleting.value) return
  deleting.value = true
  deleteError.value = ''
  const target = deleteCandidate.value
  try {
    await annotationsApi.delete(target.id)
    annotations.value = annotations.value.filter((item) => item.id !== target.id)
    deleteCandidate.value = null
    downloadFeedback.value = { kind: 'success', text: `标注记录已删除：${target.file_name}` }
  } catch (error: unknown) {
    deleteError.value = apiErrorMessage(error, '删除失败，记录仍然保留。请检查后端连接后重试。')
  } finally { deleting.value = false }
}
async function loadTasks() {
  taskError.value = ''
  try {
    const { data } = await tasksApi.list()
    taskList.value = data.tasks
  } catch (error: unknown) {
    taskError.value = apiErrorMessage(error, '无法读取任务，请检查后端连接后重试。')
  }
}
async function reloadAnnotations() {
  if (!selectedTaskId.value) return
  loading.value = true
  annotationError.value = ''
  try {
    const { data } = await annotationsApi.list(selectedTaskId.value)
    annotations.value = data
  } catch (error: unknown) {
    annotationError.value = apiErrorMessage(error, '无法读取当前任务的标注记录。')
  } finally { loading.value = false }
}
async function handleTaskChange(taskId: number | null) {
  selectedTaskId.value = taskId
  annotations.value = []
  annotationError.value = ''
  downloadFeedback.value = null
  await router.replace({ name: 'Annotations', query: taskId ? { task: taskId } : {} })
  if (taskId) await reloadAnnotations()
}
async function handleDownloadAll() {
  if (!selectedTaskId.value || downloading.value) return
  downloading.value = true
  downloadFeedback.value = null
  try {
    const response = await annotationsApi.download(selectedTaskId.value)
    const url = URL.createObjectURL(response.data)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `annotations_task_${selectedTaskId.value}.json`
    anchor.click()
    URL.revokeObjectURL(url)
    downloadFeedback.value = { kind: 'success', text: '下载已开始，请在浏览器下载列表中查看。' }
  } catch (error: unknown) {
    downloadFeedback.value = { kind: 'error', text: apiErrorMessage(error, '下载失败，请稍后重试。') }
  } finally { downloading.value = false }
}
onMounted(async () => {
  await loadTasks()
  if (selectedTaskId.value) await reloadAnnotations()
})
</script>

<style src="@/styles/annotations.css"></style>
