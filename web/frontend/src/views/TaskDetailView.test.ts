import { defineComponent, nextTick } from 'vue'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { annotationsApi, tasksApi } from '@/api'
import type { TaskDetail, TaskStatus, VideoAnnotation, WsProgressData } from '@/types'
import TaskDetailView from '@/views/TaskDetailView.vue'

class DeterministicWebSocket {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSING = 2
  static readonly CLOSED = 3
  static instances: DeterministicWebSocket[] = []

  readonly url: string
  readyState = DeterministicWebSocket.CONNECTING
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent<string>) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  send = vi.fn()

  constructor(url: string | URL) {
    this.url = String(url)
    DeterministicWebSocket.instances.push(this)
  }

  open() {
    this.readyState = DeterministicWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  emit(data: WsProgressData) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }

  emitRaw(data: unknown) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }

  serverClose() {
    this.readyState = DeterministicWebSocket.CLOSED
    this.onclose?.(new CloseEvent('close'))
  }

  close() {
    if (this.readyState === DeterministicWebSocket.CLOSED) return
    this.serverClose()
  }
}

function annotation(id: number, status: VideoAnnotation['status']): VideoAnnotation {
  return {
    id,
    task_id: 7,
    file_name: status === 'failed' ? 'failed-camera.mp4' : 'completed-camera.mp4',
    file_path: `D:\\videos\\${id}.mp4`,
    status,
    description: status === 'failed' ? null : '街道巡检画面',
    tags: status === 'failed' ? [] : ['巡检'],
    duration_seconds: 42,
    is_abnormal: false,
    abnormality_reason: null,
    confidence_scores: null,
    segments: status === 'failed' ? [] : [{ start_seconds: 0, end_seconds: 12, description: '车辆驶入画面' }],
    keyframes: [],
    provider_name: status === 'failed' ? null : 'primary',
    indexed: status === 'completed',
    processing_timestamp: '2026-08-17T08:02:00Z',
    error_message: status === 'failed' ? 'Provider 超时' : null,
  }
}

function taskDetail(status: TaskStatus = 'processing', overrides: Partial<TaskDetail> = {}): TaskDetail {
  return {
    id: 7,
    name: '夜间巡检任务',
    status,
    created_at: '2026-08-17T08:00:00Z',
    started_at: status === 'pending' ? null : '2026-08-17T08:01:00Z',
    completed_at: ['pending', 'processing'].includes(status) ? null : '2026-08-17T08:05:00Z',
    total_videos: 4,
    processed_videos: status === 'processing' ? 1 : 4,
    successful_videos: status === 'processing' ? 1 : 3,
    failed_videos: status === 'processing' ? 0 : 1,
    current_video: status === 'processing' ? 'camera-02.mp4' : null,
    max_workers: 2,
    progress: status === 'processing' ? 25 : 100,
    video_annotations: [annotation(201, 'completed'), annotation(202, 'failed')],
    ...overrides,
  }
}

const TestApp = defineComponent({
  template: '<n-message-provider><router-view /></n-message-provider>',
})

async function mountTaskDetail(initialPath = '/tasks/7'):
Promise<{ wrapper: VueWrapper; router: Router }> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tasks', name: 'Tasks', component: { template: '<p>任务列表</p>' } },
      { path: '/tasks/:id', name: 'TaskDetail', component: TaskDetailView, props: true },
      { path: '/annotations/:id', name: 'AnnotationDetail', component: { template: '<p>标注记录复核</p>' } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()
  const wrapper = mount(TestApp, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return { wrapper, router }
}

function latestSocket() {
  const socket = DeterministicWebSocket.instances.at(-1)
  if (!socket) throw new Error('Expected the task detail page to create a WebSocket')
  return socket
}

describe('任务实时详情与标注记录衔接', () => {
  beforeEach(() => {
    DeterministicWebSocket.instances = []
    vi.stubGlobal('WebSocket', DeterministicWebSocket)
    vi.spyOn(tasksApi, 'get').mockResolvedValue({ data: taskDetail() } as Awaited<ReturnType<typeof tasksApi.get>>)
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('增量展示真实统计和当前视频，并把高频事件合并为一次权威刷新', async () => {
    const refreshed = taskDetail('processing', {
      processed_videos: 3,
      successful_videos: 2,
      failed_videos: 1,
      current_video: 'camera-04.mp4',
      progress: 75,
    })
    vi.mocked(tasksApi.get)
      .mockResolvedValueOnce({ data: taskDetail() } as Awaited<ReturnType<typeof tasksApi.get>>)
      .mockResolvedValueOnce({ data: refreshed } as Awaited<ReturnType<typeof tasksApi.get>>)
    const { wrapper } = await mountTaskDetail()
    vi.useFakeTimers()
    const socket = latestSocket()
    socket.open()

    socket.emit({ type: 'progress', task_id: 7, status: 'processing', total_videos: 4, processed_videos: 2, successful_videos: 2, failed_videos: 0, current_video: 'camera-03.mp4', progress: 50 })
    socket.emit({ type: 'progress', task_id: 7, status: 'processing', total_videos: 4, processed_videos: 3, successful_videos: 2, failed_videos: 1, current_video: 'camera-04.mp4' })
    await nextTick()

    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('总量4')
    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('已处理3')
    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('成功2')
    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('失败1')
    expect(wrapper.get('[data-testid="task-progress"]').text()).toContain('75%')
    expect(wrapper.get('[data-testid="current-video"]').text()).toContain('camera-04.mp4')
    expect(tasksApi.get).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(2_000)
    await flushPromises()
    expect(tasksApi.get).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('已处理3')
  })

  it('畸形 WebSocket 字段不会越过网络边界污染已加载任务详情', async () => {
    const { wrapper } = await mountTaskDetail()
    const socket = latestSocket()
    socket.open()
    socket.emitRaw({ type: 'progress', task_id: 7, status: 'processing', processed_videos: '99', current_video: 42 })
    await nextTick()

    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('已处理1')
    expect(wrapper.get('[data-testid="current-video"]').text()).toContain('camera-02.mp4')
    expect(wrapper.text()).toContain('夜间巡检任务')
  })

  it('把 Provider 降级、断开、重连和恢复显示为局部状态且保留任务内容', async () => {
    const { wrapper } = await mountTaskDetail()
    const firstSocket = latestSocket()
    firstSocket.open()
    await nextTick()

    firstSocket.emit({
      type: 'progress', task_id: 7, status: 'processing', event: 'provider_fallback',
      from_provider: 'primary', to_provider: 'backup', message: '主 Provider 超时，已切换备用 Provider',
    })
    await nextTick()
    expect(wrapper.get('[data-testid="provider-fallback"]').text()).toContain('已切换备用 Provider')

    vi.useFakeTimers()
    firstSocket.serverClose()
    await nextTick()
    expect(wrapper.get('[data-testid="realtime-status"]').text()).toContain('实时连接已断开，正在重连')
    expect(wrapper.text()).toContain('夜间巡检任务')
    expect(wrapper.text()).toContain('camera-02.mp4')

    await vi.advanceTimersByTimeAsync(1_000)
    expect(DeterministicWebSocket.instances).toHaveLength(2)
    latestSocket().open()
    await nextTick()
    expect(wrapper.get('[data-testid="realtime-status"]').text()).toContain('实时连接已恢复')
    expect(wrapper.get('[data-testid="provider-fallback"]').text()).toContain('主 Provider 超时')
  })

  it('终态事件立即更新生命周期，并在权威刷新后保留筛选与展开上下文', async () => {
    vi.mocked(tasksApi.get)
      .mockResolvedValueOnce({ data: taskDetail() } as Awaited<ReturnType<typeof tasksApi.get>>)
      .mockResolvedValueOnce({ data: taskDetail('partial') } as Awaited<ReturnType<typeof tasksApi.get>>)
    const { wrapper, router } = await mountTaskDetail('/tasks/7?video=failed&annotation=202')
    vi.useFakeTimers()
    const socket = latestSocket()
    socket.open()

    expect(wrapper.text()).toContain('failed-camera.mp4')
    expect(wrapper.text()).not.toContain('completed-camera.mp4')
    expect(wrapper.get('[data-testid="annotation-summary-202"]').text()).toContain('Provider 超时')

    socket.emit({ type: 'progress', task_id: 7, status: 'partial', total_videos: 4, processed_videos: 4, successful_videos: 3, failed_videos: 1, current_video: undefined, progress: 100 })
    await nextTick()
    expect(wrapper.get('[data-testid="task-lifecycle"]').text()).toContain('部分完成')

    await vi.advanceTimersByTimeAsync(2_000)
    await flushPromises()
    expect(router.currentRoute.value.query).toMatchObject({ video: 'failed', annotation: '202' })
    expect(wrapper.text()).toContain('failed-camera.mp4')
    expect(wrapper.get('[data-testid="annotation-summary-202"]').text()).toContain('Provider 超时')
  })

  it('生命周期动作使用独立提交状态、阻止重复请求并展示权威失败原因', async () => {
    let resolveStart!: (value: Awaited<ReturnType<typeof tasksApi.start>>) => void
    const pendingStart = new Promise<Awaited<ReturnType<typeof tasksApi.start>>>((resolve) => { resolveStart = resolve })
    vi.mocked(tasksApi.get)
      .mockResolvedValueOnce({ data: taskDetail('pending') } as Awaited<ReturnType<typeof tasksApi.get>>)
      .mockResolvedValueOnce({ data: taskDetail('processing') } as Awaited<ReturnType<typeof tasksApi.get>>)
    const start = vi.spyOn(tasksApi, 'start').mockReturnValue(pendingStart)
    const { wrapper } = await mountTaskDetail()

    const startButton = wrapper.get('[data-testid="start-task"]')
    await startButton.trigger('click')
    await startButton.trigger('click')
    expect(start).toHaveBeenCalledTimes(1)
    expect(startButton.text()).toContain('正在启动任务')

    resolveStart({ data: { message: 'started', success: true } } as Awaited<ReturnType<typeof tasksApi.start>>)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-action-feedback"]').text()).toContain('任务已开始')
    expect(wrapper.find('[data-testid="cancel-task"]').exists()).toBe(true)

    vi.spyOn(tasksApi, 'cancel').mockRejectedValue({
      isAxiosError: true,
      response: { data: { detail: '任务已经结束，无法取消' } },
    })
    await wrapper.get('[data-testid="cancel-task"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="task-action-feedback"]').text()).toContain('任务已经结束，无法取消')
    expect(wrapper.text()).toContain('夜间巡检任务')
  })

  it('取消请求成功后保持实时通道并等待服务端终态事件', async () => {
    let resolveCancel!: (value: Awaited<ReturnType<typeof tasksApi.cancel>>) => void
    const pendingCancel = new Promise<Awaited<ReturnType<typeof tasksApi.cancel>>>((resolve) => { resolveCancel = resolve })
    const cancel = vi.spyOn(tasksApi, 'cancel').mockReturnValue(pendingCancel)
    const { wrapper } = await mountTaskDetail()

    const cancelButton = wrapper.get('[data-testid="cancel-task"]')
    await cancelButton.trigger('click')
    await cancelButton.trigger('click')
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(cancelButton.text()).toContain('正在发送取消请求')

    resolveCancel({ data: { message: 'cancellation requested', success: true } } as Awaited<ReturnType<typeof tasksApi.cancel>>)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-action-feedback"]').text()).toContain('等待当前处理安全停止')
    expect(wrapper.get('[data-testid="cancel-task"]').text()).toContain('等待任务停止')
    expect(wrapper.get('[data-testid="realtime-status"]').text()).toContain('实时')
  })

  it('部分完成任务重试失败视频时阻止重复提交并切回处理生命周期', async () => {
    let resolveRetry!: (value: Awaited<ReturnType<typeof tasksApi.retry>>) => void
    const pendingRetry = new Promise<Awaited<ReturnType<typeof tasksApi.retry>>>((resolve) => { resolveRetry = resolve })
    vi.mocked(tasksApi.get).mockResolvedValue({ data: taskDetail('partial') } as Awaited<ReturnType<typeof tasksApi.get>>)
    const retry = vi.spyOn(tasksApi, 'retry').mockReturnValue(pendingRetry)
    const { wrapper } = await mountTaskDetail()

    const retryButton = wrapper.get('[data-testid="retry-task"]')
    await retryButton.trigger('click')
    await retryButton.trigger('click')
    expect(retry).toHaveBeenCalledTimes(1)
    expect(retryButton.text()).toContain('正在重试失败视频')

    resolveRetry({ data: { message: 'retry started', success: true } } as Awaited<ReturnType<typeof tasksApi.retry>>)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-action-feedback"]').text()).toContain('重试已开始')
    expect(wrapper.get('[data-testid="task-lifecycle"]').text()).toContain('处理中')
    expect(wrapper.find('[data-testid="cancel-task"]').exists()).toBe(true)
  })

  it('从筛选后的任务上下文进入关键帧与分段详情，浏览器返回后上下文不丢失', async () => {
    vi.mocked(tasksApi.get).mockResolvedValue({ data: taskDetail('partial') } as Awaited<ReturnType<typeof tasksApi.get>>)
    const { wrapper, router } = await mountTaskDetail('/tasks/7?video=failed&annotation=202')

    await wrapper.get('[data-testid="review-annotation-202"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('AnnotationDetail')
    expect(router.currentRoute.value.params.id).toBe('202')
    expect(router.currentRoute.value.query).toMatchObject({ fromTask: '7', taskFilter: 'failed', taskAnnotation: '202' })

    router.back()
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/tasks/7?video=failed&annotation=202')
    expect(wrapper.text()).toContain('failed-camera.mp4')
    expect(wrapper.text()).not.toContain('completed-camera.mp4')
    expect(wrapper.get('[data-testid="annotation-summary-202"]').text()).toContain('Provider 超时')
  })

  it('下载任务标注数据时阻止重复提交并在页面内保留失败反馈', async () => {
    let rejectDownload!: (reason: unknown) => void
    const pendingDownload = new Promise<Awaited<ReturnType<typeof annotationsApi.download>>>((_, reject) => { rejectDownload = reject })
    vi.mocked(tasksApi.get).mockResolvedValue({ data: taskDetail('completed') } as Awaited<ReturnType<typeof tasksApi.get>>)
    const download = vi.spyOn(annotationsApi, 'download').mockReturnValue(pendingDownload)
    const { wrapper } = await mountTaskDetail()

    const downloadButton = wrapper.get('[data-testid="download-annotations"]')
    await downloadButton.trigger('click')
    await downloadButton.trigger('click')
    expect(download).toHaveBeenCalledTimes(1)
    expect(downloadButton.text()).toContain('正在准备下载')
    expect(wrapper.get('[data-testid="download-feedback"]').text()).toContain('正在生成任务标注数据')

    rejectDownload(new Error('下载服务暂不可用'))
    await flushPromises()
    expect(wrapper.get('[data-testid="download-feedback"]').text()).toContain('下载服务暂不可用')
    expect(wrapper.text()).toContain('夜间巡检任务')
  })

  it('路由复用切换任务时重新拉取数据并切换实时通道', async () => {
    vi.mocked(tasksApi.get)
      .mockResolvedValueOnce({ data: taskDetail() } as Awaited<ReturnType<typeof tasksApi.get>>)
      .mockResolvedValueOnce({ data: taskDetail('processing', { id: 9, name: '白天巡检任务' }) } as Awaited<ReturnType<typeof tasksApi.get>>)
    const { wrapper, router } = await mountTaskDetail('/tasks/7')
    const firstSocket = latestSocket()
    firstSocket.open()
    expect(wrapper.text()).toContain('夜间巡检任务')

    await router.push('/tasks/9')
    await flushPromises()

    expect(tasksApi.get).toHaveBeenLastCalledWith(9)
    expect(wrapper.text()).toContain('白天巡检任务')
    expect(wrapper.text()).not.toContain('夜间巡检任务')
    expect(firstSocket.readyState).toBe(DeterministicWebSocket.CLOSED)
    expect(latestSocket().url).toContain('/api/ws/progress/9')

    firstSocket.emit({ type: 'progress', task_id: 7, status: 'processing', processed_videos: 99, progress: 99 })
    await nextTick()
    expect(wrapper.get('[data-testid="task-statistics"]').text()).toContain('已处理1')
    expect(wrapper.get('[data-testid="task-statistics"]').text()).not.toContain('已处理99')
  })

  it('切换任务后旧请求的迟到响应不会覆盖新任务视图', async () => {
    let resolveStale!: (value: Awaited<ReturnType<typeof tasksApi.get>>) => void
    const staleRequest = new Promise<Awaited<ReturnType<typeof tasksApi.get>>>((resolve) => { resolveStale = resolve })
    vi.mocked(tasksApi.get)
      .mockReturnValueOnce(staleRequest)
      .mockResolvedValueOnce({ data: taskDetail('processing', { id: 9, name: '白天巡检任务' }) } as Awaited<ReturnType<typeof tasksApi.get>>)
    const { wrapper, router } = await mountTaskDetail('/tasks/7')
    expect(wrapper.find('.task-detail-skeleton').exists()).toBe(true)

    await router.push('/tasks/9')
    await flushPromises()
    expect(wrapper.text()).toContain('白天巡检任务')

    resolveStale({ data: taskDetail() } as Awaited<ReturnType<typeof tasksApi.get>>)
    await flushPromises()
    expect(wrapper.text()).toContain('白天巡检任务')
    expect(wrapper.text()).not.toContain('夜间巡检任务')
    expect(wrapper.get('[data-testid="task-lifecycle"]').text()).toContain('处理中')
  })
})
