<template>
  <section class="task-page" aria-labelledby="task-list-heading">
    <header ref="listHeading" class="task-toolbar" tabindex="-1">
      <div>
        <h2 id="task-list-heading" class="task-page__visually-hidden">任务列表</h2>
        <p class="section-intro">创建视频分析任务，并根据当前状态继续处理或复核结果。</p>
      </div>
      <div class="task-toolbar__actions">
        <n-button :disabled="loadingTasks" @click="loadTasks">
          {{ loadingTasks ? '正在刷新…' : '刷新列表' }}
        </n-button>
        <n-button type="primary" data-testid="open-create-task" @click="openCreatePanel($event)">
          创建任务
        </n-button>
      </div>
    </header>

    <div v-if="listError" class="state-panel state-panel--error" role="alert">
      <strong>任务列表加载失败</strong>
      <span>{{ listError }}</span>
      <n-button size="small" @click="loadTasks">重新加载</n-button>
    </div>
    <p v-if="pageFeedback" class="inline-feedback is-success" role="status">{{ pageFeedback }}</p>

    <div v-if="loadingTasks && taskStore.tasks.length === 0" class="task-skeletons" aria-label="正在加载任务">
      <div v-for="index in 4" :key="index" class="task-skeleton" />
    </div>
    <div v-else-if="taskStore.tasks.length === 0 && !listError" class="state-panel">
      <strong>还没有任务</strong>
      <span>创建任务后，可在这里查看分析进度和处理结果。</span>
      <n-button type="primary" size="small" @click="openCreatePanel($event)">创建第一个任务</n-button>
    </div>
    <div v-else class="task-list" aria-label="任务列表" :data-layout="compactLayout ? 'compact' : 'wide'">
      <article
        v-for="task in taskStore.tasks"
        :key="task.id"
        class="task-row"
        data-testid="task-row"
        :aria-labelledby="`task-name-${task.id}`"
      >
        <div class="task-row__identity">
          <div class="task-row__heading">
            <h3 :id="`task-name-${task.id}`">{{ task.name }}</h3>
            <span class="task-status" :class="`is-${task.status}`">{{ statusLabel(task.status) }}</span>
          </div>
          <p>创建于 {{ formatDateTime(task.created_at) }}</p>
          <p v-if="task.current_video" class="task-current-video">正在处理 {{ task.current_video }}</p>
        </div>

        <div class="task-row__progress">
          <div class="task-progress-copy">
            <span>总体进度</span>
            <strong>{{ progressPercent(task) }}%</strong>
          </div>
          <progress :value="progressPercent(task)" max="100" :aria-label="`${task.name} 总体进度 ${progressPercent(task)}%`" />
          <dl class="task-facts">
            <div><dt>已处理</dt><dd>{{ task.processed_videos }} / {{ task.total_videos }}</dd></div>
            <div><dt>成功</dt><dd>{{ task.successful_videos }}</dd></div>
            <div><dt>失败</dt><dd>{{ task.failed_videos }}</dd></div>
            <div><dt>并发数</dt><dd>{{ task.max_workers }}</dd></div>
          </dl>
        </div>

        <div class="task-row__actions" :aria-label="`${task.name} 的任务操作`">
          <n-button size="small" @click="openTask(task.id)">查看详情</n-button>
          <n-button
            v-if="task.status === 'pending'"
            size="small"
            type="primary"
            :disabled="isTaskBusy(task.id)"
            @click="runLifecycleAction(task, 'start')"
          >
            {{ taskAction(task.id) === 'start' ? '正在启动…' : '开始任务' }}
          </n-button>
          <n-button
            v-if="task.status === 'processing'"
            size="small"
            :disabled="isTaskBusy(task.id)"
            @click="runLifecycleAction(task, 'cancel')"
          >
            {{ taskAction(task.id) === 'cancel' ? '正在取消…' : '取消任务' }}
          </n-button>
          <n-button
            v-if="task.status === 'failed' || task.status === 'partial'"
            size="small"
            :disabled="isTaskBusy(task.id)"
            @click="runLifecycleAction(task, 'retry')"
          >
            {{ taskAction(task.id) === 'retry' ? '正在重试…' : '重试失败视频' }}
          </n-button>
          <button
            type="button"
            class="task-delete-control"
            :disabled="isTaskBusy(task.id)"
            :aria-label="`删除任务 ${task.name}`"
            @click="requestDelete(task, $event)"
          >
            删除
          </button>
        </div>
        <p
          v-if="taskFeedback[task.id]"
          class="task-row__feedback"
          :class="`is-${taskFeedback[task.id].kind}`"
          :role="taskFeedback[task.id].kind === 'error' ? 'alert' : 'status'"
        >
          {{ taskFeedback[task.id].text }}
        </p>
      </article>
    </div>

    <div v-if="createPanelOpen" class="task-dialog-overlay">
      <section ref="createDialog" class="task-dialog" role="dialog" aria-modal="true" aria-labelledby="create-task-title" @keydown="handleCreateKeydown">
        <header class="task-dialog__header">
          <div>
            <h3 id="create-task-title">创建任务</h3>
            <p>选择视频来源并设置本次分析使用的并发数。</p>
          </div>
          <button type="button" class="dialog-close" :disabled="creating" aria-label="关闭创建任务" @click="closeCreatePanel">关闭</button>
        </header>

        <form class="task-form" novalidate @submit.prevent="submitCreateTask">
          <div class="task-field">
            <label for="task-name">任务名称</label>
            <input id="task-name" ref="taskNameInput" v-model="createModel.name" name="task-name" maxlength="255" autocomplete="off" :aria-invalid="Boolean(createErrors.name)" :aria-describedby="createErrors.name ? 'task-name-error' : 'task-name-help'" @input="createErrors.name = ''">
            <p id="task-name-help" class="field-help">使用能区分视频批次与处理目的的名称。</p>
            <p v-if="createErrors.name" id="task-name-error" class="field-error" data-testid="task-name-error">{{ createErrors.name }}</p>
          </div>

          <fieldset class="task-source-picker">
            <legend>视频来源</legend>
            <div class="source-options">
              <label :class="{ 'is-selected': createMode === 'path' }">
                <input v-model="createMode" type="radio" name="input-mode" value="path" @change="handleCreateModeChange">
                <span><strong>本地路径</strong><small>由运行后端的机器读取视频</small></span>
              </label>
              <label :class="{ 'is-selected': createMode === 'upload' }">
                <input v-model="createMode" type="radio" name="input-mode" value="upload" @change="handleCreateModeChange">
                <span><strong>上传文件</strong><small>从当前设备发送视频副本</small></span>
              </label>
            </div>
          </fieldset>

          <div v-if="createMode === 'path'" class="task-field">
            <label for="video-paths">视频文件路径</label>
            <textarea id="video-paths" v-model="createModel.localPaths" name="video-paths" rows="5" placeholder="D:\videos\sample.mp4" :aria-invalid="Boolean(createErrors.paths)" :aria-describedby="createErrors.paths ? 'local-paths-error' : 'local-paths-help'" @input="createErrors.paths = ''" />
            <p id="local-paths-help" class="field-help">每行填写一个视频文件路径。本地路径由后端读取，且必须位于后端允许的目录中。</p>
            <p v-if="createErrors.paths" id="local-paths-error" class="field-error" data-testid="local-paths-error">{{ createErrors.paths }}</p>
          </div>

          <div v-else class="task-field">
            <label for="video-files">上传视频</label>
            <input id="video-files" name="video-files" type="file" multiple accept="video/*,.mp4,.mov,.avi,.mkv,.webm" :aria-invalid="Boolean(createErrors.files)" :aria-describedby="createErrors.files ? 'upload-files-error' : 'upload-files-help'" @change="handleFileChange">
            <p id="upload-files-help" class="field-help">文件会复制到后端管理的上传目录。可多选，后端会最终校验格式和大小限制。</p>
            <p v-if="uploadFiles.length" class="selected-file-summary">已选择 {{ uploadFiles.length }} 个文件：{{ uploadFiles.map((file) => file.name).join('、') }}</p>
            <p v-if="createErrors.files" id="upload-files-error" class="field-error" data-testid="upload-files-error">{{ createErrors.files }}</p>
          </div>

          <div class="task-field task-field--workers">
            <label for="max-workers">并发数</label>
            <input id="max-workers" v-model.number="createModel.maxWorkers" name="max-workers" type="number" min="1" max="20" inputmode="numeric" :aria-invalid="Boolean(createErrors.workers)" :aria-describedby="createErrors.workers ? 'max-workers-error' : 'max-workers-help'" @input="createErrors.workers = ''">
            <p id="max-workers-help" class="field-help">可填写 1 到 20。并发越高，对本机与 Provider 的压力越大。</p>
            <p v-if="createErrors.workers" id="max-workers-error" class="field-error">{{ createErrors.workers }}</p>
          </div>

          <p v-if="createErrors.submit" class="inline-feedback is-error" role="alert">{{ createErrors.submit }}</p>
          <footer class="task-dialog__actions">
            <n-button :disabled="creating" @click="closeCreatePanel">取消</n-button>
            <n-button type="primary" attr-type="submit" :disabled="creating" data-testid="submit-create-task">{{ creating ? '正在创建…' : '创建任务' }}</n-button>
          </footer>
        </form>
      </section>
    </div>

    <div v-if="deleteCandidate" class="task-dialog-overlay">
      <section class="delete-task-dialog" role="alertdialog" aria-modal="true" aria-labelledby="delete-task-title" aria-describedby="delete-task-consequence" @keydown="handleDeleteKeydown">
        <div>
          <p class="eyebrow">不可撤销</p>
          <h3 id="delete-task-title">确认删除任务“{{ deleteCandidate.name }}”</h3>
          <p id="delete-task-consequence">任务及关联标注记录、关键帧和知识库内容也会被移除。</p>
          <p v-if="deleteCandidate.status === 'processing'" class="delete-running-note">该任务正在运行，删除时会先请求停止处理。</p>
          <p v-if="deleteError" class="field-error" role="alert">{{ deleteError }}</p>
        </div>
        <footer class="task-dialog__actions">
          <button ref="cancelDeleteButton" type="button" class="confirmation-button" :disabled="deleting" @click="cancelDelete">保留任务</button>
          <button ref="confirmDeleteButton" type="button" class="confirmation-button is-danger" :disabled="deleting" data-testid="confirm-delete-task" @click="confirmDelete">{{ deleting ? '正在删除…' : deleteError ? '重试删除' : '确认删除' }}</button>
        </footer>
      </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { isAxiosError } from 'axios'
import { useRouter } from 'vue-router'
import { useTaskStore } from '@/stores/task'
import type { Task } from '@/types'
import { statusLabel } from '@/utils/presentation'

type LifecycleAction = 'start' | 'cancel' | 'retry' | 'delete'
type UserLifecycleAction = Exclude<LifecycleAction, 'delete'>
type Feedback = { kind: 'success' | 'error'; text: string }
type LifecycleDefinition = {
  run: (taskId: number) => Promise<void>
  success: string
  failure: string
  nextStatus: Task['status']
}
type ApiErrorInfo = { message: string; code?: string; field?: string }

const router = useRouter()
const taskStore = useTaskStore()
const listHeading = ref<HTMLElement>()
const loadingTasks = ref(false)
const listError = ref('')
const pageFeedback = ref('')
const activeActions = ref<Record<number, LifecycleAction | undefined>>({})
const taskFeedback = ref<Record<number, Feedback>>({})
const createPanelOpen = ref(false)
const creating = ref(false)
const createMode = ref<'path' | 'upload'>('path')
const taskNameInput = ref<HTMLInputElement>()
const createDialog = ref<HTMLElement>()
const uploadFiles = ref<File[]>([])
const createModel = reactive({ name: '', localPaths: '', maxWorkers: 2 })
const createErrors = reactive({ name: '', paths: '', files: '', workers: '', submit: '' })
const deleteCandidate = ref<Task | null>(null)
const deleting = ref(false)
const deleteError = ref('')
const cancelDeleteButton = ref<HTMLButtonElement>()
const confirmDeleteButton = ref<HTMLButtonElement>()
const compactLayout = ref(false)
let deleteTrigger: HTMLElement | null = null
let createTrigger: HTMLElement | null = null
let compactMediaQuery: MediaQueryList | null = null

const hasActiveAction = computed(() => Object.values(activeActions.value).some(Boolean))
const lifecycleDefinitions: Record<UserLifecycleAction, LifecycleDefinition> = {
  start: {
    run: (taskId) => taskStore.startTask(taskId),
    success: '任务已开始。',
    failure: '启动任务失败，请重试。',
    nextStatus: 'processing',
  },
  cancel: {
    run: (taskId) => taskStore.cancelTask(taskId),
    success: '取消请求已发送。',
    failure: '取消任务失败，请重试。',
    nextStatus: 'cancelled',
  },
  retry: {
    run: (taskId) => taskStore.retryTask(taskId),
    success: '失败视频已开始重试。',
    failure: '重试任务失败，请重试。',
    nextStatus: 'processing',
  },
}

function apiErrorInfo(error: unknown, fallback: string): ApiErrorInfo {
  if (!isAxiosError<{ detail?: unknown }>(error)) return { message: fallback }
  const detail = error.response?.data?.detail
  if (typeof detail === 'string') return { message: detail }
  if (detail && typeof detail === 'object' && !Array.isArray(detail) && 'message' in detail && typeof detail.message === 'string') {
    return {
      message: detail.message,
      code: 'code' in detail && typeof detail.code === 'string' ? detail.code : undefined,
    }
  }
  if (Array.isArray(detail)) {
    const validationError = detail.find((item): item is { msg: string; loc?: unknown[] } => (
      Boolean(item) && typeof item === 'object' && 'msg' in item && typeof item.msg === 'string'
    ))
    if (validationError) {
      const field = validationError.loc?.at(-1)
      return { message: validationError.msg, field: typeof field === 'string' ? field : undefined }
    }
  }
  return { message: fallback }
}

function apiErrorMessage(error: unknown, fallback: string) {
  return apiErrorInfo(error, fallback).message
}

function formatDateTime(value: string) {
  if (!value) return '时间未知'
  const normalized = value.endsWith('Z') || value.includes('+') ? value : `${value}Z`
  return new Date(normalized).toLocaleString('zh-CN')
}

function progressPercent(task: Task) {
  if (!Number.isFinite(task.progress)) return 0
  return Math.min(100, Math.max(0, Math.round(task.progress)))
}

function isTaskBusy(taskId: number) {
  return Boolean(activeActions.value[taskId])
}

function taskAction(taskId: number) {
  return activeActions.value[taskId]
}

function openTask(taskId: number) {
  void router.push({ name: 'TaskDetail', params: { id: taskId } })
}

function openCreatePanel(event: MouseEvent) {
  pageFeedback.value = ''
  createTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  createPanelOpen.value = true
  void nextTick(() => taskNameInput.value?.focus())
}

function closeCreatePanel() {
  if (creating.value) return
  createPanelOpen.value = false
  void nextTick(() => createTrigger?.focus())
}

function focusableDialogControls(container: HTMLElement | undefined) {
  return container
    ? Array.from(container.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled)'))
    : []
}

function handleDialogKeydown(event: KeyboardEvent, close: () => void, controls: HTMLElement[]) {
  if (event.key === 'Escape') {
    event.preventDefault()
    close()
    return
  }
  if (event.key !== 'Tab') return
  const first = controls[0]
  const last = controls.at(-1)
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last?.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first?.focus()
  }
}

function handleCreateKeydown(event: KeyboardEvent) {
  handleDialogKeydown(event, closeCreatePanel, focusableDialogControls(createDialog.value))
}

function handleCreateModeChange() {
  createErrors.paths = ''
  createErrors.files = ''
  createErrors.submit = ''
}

function handleFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  createErrors.files = ''
  const unsupported = files.find((file) => !file.type.startsWith('video/') && !/\.(mp4|mov|avi|mkv|webm)$/i.test(file.name))
  if (unsupported) {
    uploadFiles.value = []
    createErrors.files = `${unsupported.name} 不是支持的视频文件。`
    return
  }
  const normalizedNames = files.map((file) => file.name.toLocaleLowerCase())
  if (new Set(normalizedNames).size !== normalizedNames.length) {
    uploadFiles.value = []
    createErrors.files = '上传文件名不能重复。'
    return
  }
  uploadFiles.value = files
}

function localVideoPaths() {
  return createModel.localPaths.split(/\r?\n/).map((path) => path.trim()).filter(Boolean)
}

function validateCreateForm() {
  Object.assign(createErrors, { name: '', paths: '', files: '', workers: '', submit: '' })
  const name = createModel.name.trim()
  const paths = localVideoPaths()
  if (!name) createErrors.name = '请输入任务名称。'
  if (name.length > 255) createErrors.name = '任务名称不能超过 255 个字符。'
  if (!Number.isInteger(createModel.maxWorkers) || createModel.maxWorkers < 1 || createModel.maxWorkers > 20) createErrors.workers = '并发数必须是 1 到 20 之间的整数。'
  if (createMode.value === 'path' && paths.length === 0) createErrors.paths = '请至少填写一个视频文件路径。'
  if (createMode.value === 'path' && new Set(paths.map((path) => path.toLocaleLowerCase())).size !== paths.length) createErrors.paths = '视频文件路径不能重复。'
  if (createMode.value === 'upload' && uploadFiles.value.length === 0) createErrors.files = '请选择至少一个视频文件。'
  return !createErrors.name && !createErrors.paths && !createErrors.files && !createErrors.workers
}

function assignCreateServerError(error: unknown) {
  const { message: detail, code, field } = apiErrorInfo(error, '创建任务失败，请检查输入后重试。')
  if (code) {
    createErrors[createMode.value === 'path' ? 'paths' : 'files'] = detail
    return
  }
  if (field === 'name') {
    createErrors.name = detail
    return
  }
  if (field === 'max_workers') {
    createErrors.workers = detail
    return
  }
  if (detail.includes('任务名称')) {
    createErrors.name = detail
  } else if (detail.includes('并发') || detail.includes('max_workers')) {
    createErrors.workers = detail
  } else if (createMode.value === 'path' && (detail.includes('视频') || detail.includes('路径') || detail.includes('目录'))) {
    createErrors.paths = detail
  } else if (createMode.value === 'upload' && (detail.includes('视频') || detail.includes('文件') || detail.includes('上传'))) {
    createErrors.files = detail
  } else {
    createErrors.submit = detail
  }
}

function resetCreateForm() {
  createModel.name = ''
  createModel.localPaths = ''
  createModel.maxWorkers = 2
  createMode.value = 'path'
  uploadFiles.value = []
  Object.assign(createErrors, { name: '', paths: '', files: '', workers: '', submit: '' })
}

async function submitCreateTask() {
  if (creating.value || !validateCreateForm()) return
  creating.value = true
  try {
    let created: Task
    if (createMode.value === 'upload') {
      const formData = new FormData()
      formData.append('name', createModel.name.trim())
      formData.append('max_workers', String(createModel.maxWorkers))
      uploadFiles.value.forEach((file) => formData.append('files', file))
      created = await taskStore.createTaskWithUpload(formData)
    } else {
      created = await taskStore.createTask({ name: createModel.name.trim(), video_paths: localVideoPaths(), max_workers: createModel.maxWorkers })
    }
    pageFeedback.value = `任务已创建：${created.name}`
    createPanelOpen.value = false
    resetCreateForm()
    void nextTick(() => listHeading.value?.focus())
  } catch (error: unknown) {
    assignCreateServerError(error)
  } finally {
    creating.value = false
  }
}

function requestDelete(task: Task, event: MouseEvent) {
  deleteCandidate.value = task
  deleteError.value = ''
  deleteTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  void nextTick(() => confirmDeleteButton.value?.focus())
}

function cancelDelete() {
  if (deleting.value) return
  deleteCandidate.value = null
  deleteError.value = ''
  void nextTick(() => deleteTrigger?.focus())
}

function handleDeleteKeydown(event: KeyboardEvent) {
  const controls = [cancelDeleteButton.value, confirmDeleteButton.value]
    .filter((control): control is HTMLButtonElement => Boolean(control))
  handleDialogKeydown(event, cancelDelete, controls)
}

async function confirmDelete() {
  if (!deleteCandidate.value || deleting.value) return
  const target = deleteCandidate.value
  deleting.value = true
  deleteError.value = ''
  activeActions.value[target.id] = 'delete'
  try {
    await taskStore.deleteTask(target.id)
    deleteCandidate.value = null
    pageFeedback.value = `任务已删除：${target.name}`
    void nextTick(() => listHeading.value?.focus())
  } catch (error: unknown) {
    deleteError.value = apiErrorMessage(error, '删除任务失败，任务仍然保留。请检查后端连接后重试。')
  } finally {
    deleting.value = false
    delete activeActions.value[target.id]
  }
}

async function loadTasks() {
  if (loadingTasks.value || hasActiveAction.value) return
  loadingTasks.value = true
  listError.value = ''
  try {
    await taskStore.fetchTasks()
  } catch (error: unknown) {
    listError.value = apiErrorMessage(error, '无法读取任务，请检查后端连接后重试。')
  } finally {
    loadingTasks.value = false
  }
}

async function runLifecycleAction(task: Task, action: UserLifecycleAction) {
  if (isTaskBusy(task.id)) return
  const definition = lifecycleDefinitions[action]
  activeActions.value[task.id] = action
  delete taskFeedback.value[task.id]
  try {
    await definition.run(task.id)
    taskStore.updateTaskInList({ id: task.id, status: definition.nextStatus })
    taskFeedback.value[task.id] = {
      kind: 'success',
      text: definition.success,
    }
  } catch (error: unknown) {
    taskFeedback.value[task.id] = {
      kind: 'error',
      text: apiErrorMessage(error, definition.failure),
    }
  } finally {
    delete activeActions.value[task.id]
  }
}

function updateCompactLayout(mediaQuery: MediaQueryList | MediaQueryListEvent) {
  compactLayout.value = mediaQuery.matches
}

onMounted(() => {
  compactMediaQuery = window.matchMedia('(max-width: 720px)')
  updateCompactLayout(compactMediaQuery)
  compactMediaQuery.addEventListener('change', updateCompactLayout)
  void loadTasks()
})

onBeforeUnmount(() => {
  compactMediaQuery?.removeEventListener('change', updateCompactLayout)
})
</script>

<style src="@/styles/tasks.css"></style>
