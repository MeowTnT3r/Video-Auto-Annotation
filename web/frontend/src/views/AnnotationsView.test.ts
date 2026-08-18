import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { annotationsApi, tasksApi } from '@/api'
import { accessibilityViolationIds } from '@/test/accessibility'
import AnnotationsView from '@/views/AnnotationsView.vue'
import AnnotationDetailView from '@/views/AnnotationDetailView.vue'
import type { Task, VideoAnnotation } from '@/types'

const task: Task = {
  id: 7,
  name: '城市素材',
  status: 'completed',
  created_at: '2026-08-16T08:00:00Z',
  started_at: '2026-08-16T08:01:00Z',
  completed_at: '2026-08-16T08:04:00Z',
  total_videos: 1,
  processed_videos: 1,
  successful_videos: 1,
  failed_videos: 0,
  current_video: null,
  max_workers: 1,
  progress: 100,
}

const annotation: VideoAnnotation = {
  id: 42,
  task_id: 7,
  file_name: 'street.mp4',
  file_path: 'D:/videos/street.mp4',
  status: 'completed',
  description: '雨后的城市街道，行人穿过斑马线。',
  tags: ['城市', '雨天'],
  duration_seconds: 12.4,
  is_abnormal: false,
  abnormality_reason: null,
  confidence_scores: null,
  segments: [],
  keyframes: [],
  provider_name: 'MiMo-V2.5',
  indexed: true,
  processing_timestamp: '2026-08-16T08:03:00Z',
  error_message: null,
}

async function mountAt(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/annotations', name: 'Annotations', component: AnnotationsView },
      { path: '/annotations/:id', name: 'AnnotationDetail', component: AnnotationDetailView, props: true },
      { path: '/tasks/:id', name: 'TaskDetail', component: { template: '<p>任务详情</p>' } },
    ],
  })
  await router.push(path)
  await router.isReady()

  const host = defineComponent({
    components: { RouterView },
    template: '<router-view />',
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('标注记录路由流程', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    vi.spyOn(window, 'fetch').mockResolvedValue(new Response(
      new Uint8Array([0xff, 0xd8, 0xff, 0xd9]),
      { headers: { 'Content-Type': 'image/jpeg' } },
    ))
    vi.spyOn(tasksApi, 'list').mockResolvedValue({
      data: { tasks: [task], total: 1 },
    } as Awaited<ReturnType<typeof tasksApi.list>>)
    vi.spyOn(annotationsApi, 'list').mockResolvedValue({
      data: [annotation],
    } as Awaited<ReturnType<typeof annotationsApi.list>>)
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: annotation,
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
  })

  it('用户可判断标注记录质量并从列表进入稳定详情路由', async () => {
    const { wrapper, router } = await mountAt('/annotations?task=7')

    expect(wrapper.text()).toContain('雨后的城市街道')
    expect(wrapper.text()).toContain('12.4 秒')
    expect(wrapper.text()).toContain('MiMo-V2.5')
    expect(wrapper.text()).toContain('已入库')
    expect(wrapper.text()).toContain('处理完成')

    await wrapper.get('a[aria-label="查看 street.mp4 的标注记录详情"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/annotations/42?task=7')
  })

  it('从任务进入标注复核时，详情返回入口重建原筛选和展开上下文', async () => {
    const { wrapper, router } = await mountAt('/annotations/42?fromTask=7&taskFilter=failed&taskAnnotation=42')

    const backLink = wrapper.get('a.back-link')
    expect(backLink.text()).toBe('返回任务详情')
    await backLink.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.fullPath).toBe('/tasks/7?video=failed&annotation=42')
  })

  it('深链详情使用后端公开地址展示持久关键帧及秒级时间戳', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        segments: [{ start_seconds: 0, end_seconds: 6.5, description: '车辆驶入画面' }],
        keyframes: [{
          frame_idx: 96,
          timestamp_sec: 3.2,
          thumbnail_url: '/api/annotations/video/42/keyframes/frame-000096.jpg',
        }],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42?task=7')

    const thumbnail = wrapper.get('img[alt="street.mp4 在 3.2 秒的关键帧"]')
    expect(thumbnail.attributes('src')).toBe('/api/annotations/video/42/keyframes/frame-000096.jpg')
    expect(wrapper.text()).toContain('3.2 秒')
    expect(wrapper.text()).toContain('帧 96')
    expect(wrapper.text()).toContain('车辆驶入画面')
  })

  it('用户选择分段后同步复核区间、描述和时间上最近的关键帧', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: 20,
        segments: [
          { start_seconds: 0, end_seconds: 5, description: '车辆驶入画面' },
          { start_seconds: 12, end_seconds: 18, description: '行人穿过斑马线' },
        ],
        keyframes: [
          { frame_idx: 30, timestamp_sec: 3, thumbnail_url: '/api/annotations/video/42/keyframes/frame-000030.jpg' },
          { frame_idx: 150, timestamp_sec: 15, thumbnail_url: '/api/annotations/video/42/keyframes/frame-000150.jpg' },
        ],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="选择分段 2，12 秒至 18 秒，行人穿过斑马线"]').trigger('click')

    const review = wrapper.get('[aria-live="polite"]')
    expect(review.text()).toContain('已选择分段 2')
    expect(review.text()).toContain('12 秒至 18 秒')
    expect(review.text()).toContain('行人穿过斑马线')
    expect(review.get('img').attributes('src')).toBe('/api/annotations/video/42/keyframes/frame-000150.jpg')
    expect(review.text()).toContain('最近关键帧 15 秒')
  })

  it('键盘用户可用方向键依次选择分段且焦点跟随当前选择', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: 20,
        segments: [
          { start_seconds: 0, end_seconds: 5, description: '车辆驶入画面' },
          { start_seconds: 12, end_seconds: 18, description: '行人穿过斑马线' },
        ],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')
    const firstSegment = wrapper.get('button[aria-label^="选择分段 1"]')

    ;(firstSegment.element as HTMLElement).focus()
    await firstSegment.trigger('keydown', { key: 'ArrowRight' })

    const secondSegment = wrapper.get('button[aria-label^="选择分段 2"]')
    expect(secondSegment.attributes('aria-pressed')).toBe('true')
    expect(document.activeElement).toBe(secondSegment.element)
    expect(wrapper.get('[aria-live="polite"]').text()).toContain('已选择分段 2')
  })

  it('视频时长不可用时按顺序展示分段并说明时间轴已降级', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: null,
        segments: [
          { start_seconds: 0, end_seconds: 0, description: '开场静帧' },
          { start_seconds: 4, end_seconds: 9, description: '镜头转向街道' },
        ],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')

    expect(wrapper.text()).toContain('视频时长不可用，已按顺序展示分段。')
    expect(wrapper.find('[aria-label="分段时间轴"]').exists()).toBe(false)
    const fallback = wrapper.get('[aria-label="按顺序展示的分段"]')
    expect(fallback.text()).toContain('开场静帧')
    expect(fallback.text()).toContain('镜头转向街道')
  })

  it('非有限视频时长不会进入比例时间轴', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: Number.POSITIVE_INFINITY,
        segments: [{ start_seconds: 1, end_seconds: 2, description: '不可计算比例的分段' }],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')

    expect(wrapper.find('[aria-label="分段时间轴"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('视频时长不可用，已按顺序展示分段。')
    expect(wrapper.text()).toContain('不可计算比例的分段')
  })

  it('重叠与零长度分段及边界关键帧仍保留为可访问的时间轴内容', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: 20,
        segments: [
          { start_seconds: 0, end_seconds: 0, description: '开场定格' },
          { start_seconds: 1, end_seconds: 1, description: '相邻的短分段' },
          { start_seconds: 19.9, end_seconds: 19.9, description: '结束定格' },
        ],
        keyframes: [
          { frame_idx: 0, timestamp_sec: 0, thumbnail_url: '/api/annotations/video/42/keyframes/frame-000000.jpg' },
          { frame_idx: 200, timestamp_sec: 20, thumbnail_url: '/api/annotations/video/42/keyframes/frame-000200.jpg' },
        ],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')

    const nearbySegment = wrapper.get('button[aria-label="选择分段 2，1 秒至 1 秒，相邻的短分段"]')
    await nearbySegment.trigger('click')
    expect(wrapper.get('[aria-live="polite"]').text()).toContain('已选择分段 2')
    expect(wrapper.get('button[aria-label="选择分段 3，19.9 秒至 19.9 秒，结束定格"]').text()).toContain('3')
    wrapper.get('[role="img"][aria-label="关键帧 0 秒"]')
    wrapper.get('[role="img"][aria-label="关键帧 20 秒"]')
  })

  it('删除前说明对象与后果，成功后从当前列表移除记录', async () => {
    vi.spyOn(annotationsApi, 'delete').mockResolvedValue({
      data: { success: true, message: '已删除' },
    } as Awaited<ReturnType<typeof annotationsApi.delete>>)
    const { wrapper } = await mountAt('/annotations?task=7')

    await wrapper.get('button[aria-label="删除 street.mp4 的标注记录"]').trigger('click')

    expect(wrapper.text()).toContain('确认删除 street.mp4')
    expect(wrapper.text()).toContain('持久关键帧和知识库中的关联内容也会被移除')

    await wrapper.get('button[data-testid="confirm-delete"]').trigger('click')
    await flushPromises()

    expect(annotationsApi.delete).toHaveBeenCalledWith(42)
    expect(wrapper.text()).not.toContain('雨后的城市街道')
    expect(wrapper.text()).toContain('标注记录已删除')
    expect(document.activeElement).toBe(wrapper.get('#annotation-list-heading').element)
  })

  it('没有关键帧、分段或完整元数据的兼容记录仍显示整段描述', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        description: '旧版记录保留的整段描述。',
        duration_seconds: null,
        provider_name: null,
        segments: [],
        keyframes: [],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountAt('/annotations/42')

    expect(wrapper.text()).toContain('旧版记录保留的整段描述。')
    expect(wrapper.text()).toContain('没有持久关键帧')
    expect(wrapper.text()).toContain('没有分段')
    expect(wrapper.find('img').exists()).toBe(false)
  })

  it('用户可编辑描述、标签和分段且保存时只提交实际修改字段', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        segments: [{ start_seconds: 0, end_seconds: 6, description: '车辆驶入画面' }],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    const update = vi.spyOn(annotationsApi, 'update').mockResolvedValue({
      data: {
        ...annotation,
        description: '人工修正后的城市街道。',
        segments: [{ start_seconds: 0, end_seconds: 6, description: '车辆驶入画面' }],
        indexed: false,
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.update>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('人工修正后的城市街道。')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(42, { description: '人工修正后的城市街道。' })
    expect(wrapper.text()).toContain('人工修正后的城市街道。')
    expect(wrapper.text()).toContain('修改已保存，知识库内容已失效')
    expect(wrapper.text()).toContain('未入库')
  })

  it('未入库标注记录可重新入库并以服务端响应更新状态', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    const reingest = vi.spyOn(annotationsApi, 'reingest').mockResolvedValue({
      data: { annotation_id: 42, status: 'indexed', indexed: true, reason: null },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()

    expect(reingest).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('重新入库成功，当前记录已可在知识库中检索。')
    expect(wrapper.text()).toContain('已入库')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('雨后的城市街道，行人穿过斑马线。')
  })

  it('重新入库被跳过时显示服务端原因且不伪装为成功', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, indexed: false, is_abnormal: true },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'reingest').mockResolvedValue({
      data: { annotation_id: 42, status: 'skipped', indexed: false, reason: '异常记录不参与入库' },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="reingest-feedback"]').text()).toContain('已跳过：异常记录不参与入库')
    expect(wrapper.get('[data-testid="reingest-feedback"]').attributes('role')).toBe('status')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('未入库')
  })

  it('重新入库业务失败时保留记录内容、失败原因和重试入口', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, description: '已经保存的人工修正', indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'reingest').mockResolvedValue({
      data: { annotation_id: 42, status: 'failed', indexed: false, reason: '嵌入 Provider 响应超时' },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()

    const feedback = wrapper.get('[data-testid="reingest-feedback"]')
    expect(feedback.text()).toContain('重新入库失败：嵌入 Provider 响应超时')
    expect(feedback.attributes('role')).toBe('alert')
    expect(wrapper.text()).toContain('已经保存的人工修正')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(true)
  })

  it('重新入库期间禁止同一记录重复提交但保留页面其他操作', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    let resolveReingest!: (value: Awaited<ReturnType<typeof annotationsApi.reingest>>) => void
    const pending = new Promise<Awaited<ReturnType<typeof annotationsApi.reingest>>>((resolve) => {
      resolveReingest = resolve
    })
    const reingest = vi.spyOn(annotationsApi, 'reingest').mockReturnValue(pending)
    const { wrapper } = await mountAt('/annotations/42')
    const button = wrapper.get('button[data-testid="reingest-annotation"]')

    await button.trigger('click')
    await button.trigger('click')

    expect(reingest).toHaveBeenCalledTimes(1)
    expect(button.attributes('disabled')).toBeDefined()
    expect(wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('a.back-link').attributes('href')).toBe('/annotations')

    resolveReingest({
      data: { annotation_id: 42, status: 'indexed', indexed: true, reason: null },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    await flushPromises()
  })

  it('知识库不可用时保留记录上下文并提供重试动作', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'reingest').mockRejectedValue({
      isAxiosError: true,
      response: { status: 503, data: { detail: '知识库不可用: 嵌入 Provider 未配置' } },
    })
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="reingest-feedback"]').text()).toContain('知识库当前不可用：嵌入 Provider 未配置')
    expect(wrapper.text()).toContain('雨后的城市街道，行人穿过斑马线。')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(true)
  })

  it('人工保存使索引失效后可在同一记录上下文完成重新入库', async () => {
    vi.spyOn(annotationsApi, 'update').mockResolvedValue({
      data: { ...annotation, description: '人工确认后的街道描述', indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.update>>)
    const reingest = vi.spyOn(annotationsApi, 'reingest').mockResolvedValue({
      data: { annotation_id: 42, status: 'indexed', indexed: true, reason: null },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    const { wrapper } = await mountAt('/annotations/42')

    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(false)
    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('人工确认后的街道描述')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('知识库内容已失效')
    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()

    expect(reingest).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('人工确认后的街道描述')
    expect(wrapper.text()).toContain('重新入库成功')
    expect(wrapper.text()).toContain('已入库')
  })

  it('重新入库成功后再次编辑会清除过期成功反馈并隐藏入库操作', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'reingest').mockResolvedValue({
      data: { annotation_id: 42, status: 'indexed', indexed: true, reason: null },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    vi.spyOn(annotationsApi, 'update').mockResolvedValue({
      data: { ...annotation, description: '再次人工修正', indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.update>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('重新入库成功')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('重新入库成功')
    await wrapper.get('textarea[name="description"]').setValue('再次人工修正')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('再次人工修正')
    expect(wrapper.text()).toContain('知识库内容已失效')
    expect(wrapper.text()).not.toContain('当前记录已可在知识库中检索')
  })

  it('切换详情记录时取消重新入库请求且旧响应不会覆盖新记录', async () => {
    vi.spyOn(annotationsApi, 'get').mockImplementation((id) => Promise.resolve({
      data: { ...annotation, id, file_name: id === 42 ? 'street.mp4' : 'riverside.mp4', indexed: false },
    } as Awaited<ReturnType<typeof annotationsApi.get>>))
    let resolveReingest!: (value: Awaited<ReturnType<typeof annotationsApi.reingest>>) => void
    vi.spyOn(annotationsApi, 'reingest').mockImplementation(() => {
      return new Promise((resolve) => { resolveReingest = resolve })
    })
    const { wrapper, router } = await mountAt('/annotations/42')

    await wrapper.get('button[data-testid="reingest-annotation"]').trigger('click')
    await router.push('/annotations/43')
    await flushPromises()

    expect(wrapper.get('#annotation-detail-heading').text()).toBe('riverside.mp4')
    resolveReingest({
      data: { annotation_id: 42, status: 'indexed', indexed: true, reason: null },
    } as Awaited<ReturnType<typeof annotationsApi.reingest>>)
    await flushPromises()

    expect(wrapper.text()).toContain('未入库')
    expect(wrapper.text()).not.toContain('重新入库成功')
    expect(wrapper.find('button[data-testid="reingest-annotation"]').exists()).toBe(true)
  })

  it('用户可整体替换标签并调整分段而不重复提交未修改描述', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, segments: [{ start_seconds: 0, end_seconds: 6, description: '车辆驶入画面' }] },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    const update = vi.spyOn(annotationsApi, 'update').mockResolvedValue({
      data: {
        ...annotation,
        tags: ['城市', '夜景'],
        segments: [{ start_seconds: 1, end_seconds: 7, description: '车辆驶入夜间街道' }],
        indexed: false,
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.update>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('input[name="tags"]').setValue('城市， 夜景')
    await wrapper.get('input[name="segments.0.start_seconds"]').setValue('1')
    await wrapper.get('input[name="segments.0.end_seconds"]').setValue('7')
    await wrapper.get('input[name="segments.0.description"]').setValue('车辆驶入夜间街道')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(42, {
      tags: ['城市', '夜景'],
      segments: [{ start_seconds: 1, end_seconds: 7, description: '车辆驶入夜间街道' }],
    })
  })

  it('提交前在对应分段行提示时间边界和必填描述错误', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: {
        ...annotation,
        duration_seconds: 12.4,
        segments: [
          { start_seconds: 2, end_seconds: 6, description: '车辆驶入画面' },
          { start_seconds: 8, end_seconds: 12, description: '行人离开画面' },
          { start_seconds: 1, end_seconds: 2, description: '镜头扫过路面' },
        ],
      },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    const update = vi.spyOn(annotationsApi, 'update')
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('input[name="segments.0.start_seconds"]').setValue('8')
    await wrapper.get('input[name="segments.0.end_seconds"]').setValue('7')
    await wrapper.get('input[name="segments.1.start_seconds"]').setValue('13')
    await wrapper.get('input[name="segments.1.end_seconds"]').setValue('13')
    await wrapper.get('input[name="segments.1.description"]').setValue('')
    await wrapper.get('input[name="segments.2.start_seconds"]').setValue('')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')

    const rows = wrapper.findAll('fieldset')
    expect(rows[0].text()).toContain('结束时间不能早于开始时间')
    expect(rows[1].text()).toContain('开始时间不能超过视频时长 12.4 秒')
    expect(rows[1].text()).toContain('结束时间不能超过视频时长 12.4 秒')
    expect(rows[1].text()).toContain('分段描述不能为空')
    expect(rows[2].text()).toContain('开始时间必须是非负数')
    expect(update).not.toHaveBeenCalled()
  })

  it('服务端字段错误映射回表单且不会清空人工输入', async () => {
    const update = vi.spyOn(annotationsApi, 'update').mockRejectedValue({
      isAxiosError: true,
      response: {
        data: { detail: [{ loc: ['body', 'description'], msg: '描述超过服务端允许长度' }] },
      },
    })
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('需要继续修正的人工描述')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('描述超过服务端允许长度')
    expect((wrapper.get('textarea[name="description"]').element as HTMLTextAreaElement).value).toBe('需要继续修正的人工描述')
    expect(wrapper.find('button[data-testid="save-annotation"]').exists()).toBe(true)
  })

  it('服务端分段描述错误映射到对应分段行', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, segments: [{ start_seconds: 0, end_seconds: 6, description: '服务器分段' }] },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'update').mockRejectedValue({
      isAxiosError: true,
      response: {
        data: { detail: [{ loc: ['body', 'segments', 0, 'description'], msg: '分段描述超过服务端允许长度' }] },
      },
    })
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('input[name="segments.0.description"]').setValue('需要保留的分段描述')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('fieldset').text()).toContain('分段描述超过服务端允许长度')
    expect((wrapper.get('input[name="segments.0.description"]').element as HTMLInputElement).value).toBe('需要保留的分段描述')
  })

  it('服务端字符串分段时间错误映射到对应时间字段', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, segments: [{ start_seconds: 0, end_seconds: 6, description: '服务器分段' }] },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.spyOn(annotationsApi, 'update').mockRejectedValue({
      isAxiosError: true,
      response: { data: { detail: '第 1 个分段的结束时间不能超过视频时长。' } },
    })
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('触发服务端最终边界校验')
    await wrapper.get('button[data-testid="save-annotation"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('#segment-0-end-error').text()).toBe('第 1 个分段的结束时间不能超过视频时长。')
    expect(wrapper.find('#segment-0-description-error').exists()).toBe(false)
  })

  it('保存中禁止重复提交且未知失败后可保留修改重试', async () => {
    let rejectUpdate!: (reason?: unknown) => void
    const pending = new Promise<Awaited<ReturnType<typeof annotationsApi.update>>>((_, reject) => {
      rejectUpdate = reject
    })
    const update = vi.spyOn(annotationsApi, 'update').mockReturnValue(pending)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('网络失败后仍要保留')
    const save = wrapper.get('button[data-testid="save-annotation"]')
    await save.trigger('click')
    await save.trigger('click')

    expect(update).toHaveBeenCalledTimes(1)
    rejectUpdate(new Error('network unavailable'))
    await flushPromises()

    expect(wrapper.text()).toContain('保存失败，修改内容已保留，请稍后重试。')
    expect((wrapper.get('textarea[name="description"]').element as HTMLTextAreaElement).value).toBe('网络失败后仍要保留')
    expect(wrapper.get('button[data-testid="save-annotation"]').attributes('disabled')).toBeUndefined()
  })

  it('取消编辑恢复服务器版本且不保留半提交分段', async () => {
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: { ...annotation, segments: [{ start_seconds: 0, end_seconds: 6, description: '服务器分段' }] },
    } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    const { wrapper } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('尚未保存的描述')
    await wrapper.get('button[aria-label="删除分段 1"]').trigger('click')
    const cancel = wrapper.findAll('button').find((button) => button.text() === '取消编辑')
    expect(cancel).toBeDefined()
    await cancel!.trigger('click')

    expect(wrapper.text()).toContain('雨后的城市街道，行人穿过斑马线。')
    expect(wrapper.text()).toContain('服务器分段')
    expect(wrapper.text()).not.toContain('尚未保存的描述')
  })

  it('只有存在未保存修改时路由离开才请求确认', async () => {
    const confirm = vi.fn(() => false)
    Object.defineProperty(window, 'confirm', { configurable: true, value: confirm })
    const { wrapper, router } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await router.push('/annotations')
    expect(router.currentRoute.value.fullPath).toBe('/annotations')
    expect(confirm).not.toHaveBeenCalled()

    await router.push('/annotations/42')
    await flushPromises()
    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('未保存的人工修正')
    await router.push('/annotations')

    expect(confirm).toHaveBeenCalledWith('这条标注记录有未保存修改，确定离开并放弃修改吗？')
    expect(router.currentRoute.value.fullPath).toBe('/annotations/42')

    confirm.mockReturnValue(true)
    await router.push('/annotations')
    expect(router.currentRoute.value.fullPath).toBe('/annotations')
  })

  it('详情路由复用切换标注记录时也保护未保存修改', async () => {
    const confirm = vi.fn(() => false)
    Object.defineProperty(window, 'confirm', { configurable: true, value: confirm })
    const { wrapper, router } = await mountAt('/annotations/42')

    await wrapper.get('button[aria-label="编辑 street.mp4 的标注记录"]').trigger('click')
    await wrapper.get('textarea[name="description"]').setValue('同一路由下未保存的修改')
    await router.push('/annotations/43')

    expect(confirm).toHaveBeenCalledTimes(1)
    expect(router.currentRoute.value.fullPath).toBe('/annotations/42')
    expect((wrapper.get('textarea[name="description"]').element as HTMLTextAreaElement).value).toBe('同一路由下未保存的修改')
  })

  it('下载失败时保留任务上下文且进行中不会重复启动请求', async () => {
    let rejectDownload!: (reason?: unknown) => void
    const pendingDownload = new Promise<Awaited<ReturnType<typeof annotationsApi.download>>>((_, reject) => {
      rejectDownload = reject
    })
    vi.spyOn(annotationsApi, 'download').mockReturnValue(pendingDownload)
    const { wrapper } = await mountAt('/annotations?task=7')
    const downloadButton = wrapper.get('.annotation-actions button')

    await downloadButton.trigger('click')
    await downloadButton.trigger('click')

    expect(wrapper.text()).toContain('正在准备下载')
    expect(annotationsApi.download).toHaveBeenCalledTimes(1)

    rejectDownload(new Error('network unavailable'))
    await flushPromises()

    expect(wrapper.text()).toContain('下载失败，请稍后重试。')
    expect(wrapper.text()).toContain('雨后的城市街道')
  })

  it('快速切换任务时取消旧请求且旧响应不会覆盖当前列表', async () => {
    const secondTask: Task = { ...task, id: 8, name: '河岸素材' }
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [task, secondTask], total: 2 },
    } as Awaited<ReturnType<typeof tasksApi.list>>)

    let resolveFirst!: (value: Awaited<ReturnType<typeof annotationsApi.list>>) => void
    const firstRequest = new Promise<Awaited<ReturnType<typeof annotationsApi.list>>>((resolve) => {
      resolveFirst = resolve
    })
    const requestSignals: AbortSignal[] = []
    vi.mocked(annotationsApi.list).mockImplementation((taskId, signal) => {
      if (signal) requestSignals.push(signal)
      if (taskId === 7) return firstRequest
      return Promise.resolve({
        data: [{ ...annotation, id: 43, task_id: 8, file_name: 'riverside.mp4', description: '清晨的河岸步道。' }],
      } as unknown as Awaited<ReturnType<typeof annotationsApi.list>>)
    })

    const { wrapper } = await mountAt('/annotations?task=7')
    const taskFilter = wrapper.getComponent('[data-testid="task-filter"]') as VueWrapper
    taskFilter.vm.$emit('update:value', 8)
    await flushPromises()

    expect(requestSignals[0]?.aborted).toBe(true)
    expect(wrapper.text()).toContain('清晨的河岸步道')

    resolveFirst({ data: [annotation] } as unknown as Awaited<ReturnType<typeof annotationsApi.list>>)
    await flushPromises()

    expect(wrapper.text()).toContain('清晨的河岸步道')
    expect(wrapper.text()).not.toContain('雨后的城市街道')
  })

  it('详情路由复用时取消旧请求并显示新路由对应的记录', async () => {
    let resolveFirst!: (value: Awaited<ReturnType<typeof annotationsApi.get>>) => void
    const firstRequest = new Promise<Awaited<ReturnType<typeof annotationsApi.get>>>((resolve) => {
      resolveFirst = resolve
    })
    const requestSignals: AbortSignal[] = []
    vi.mocked(annotationsApi.get).mockImplementation((id, signal) => {
      if (signal) requestSignals.push(signal)
      if (id === 42) return firstRequest
      return Promise.resolve({
        data: { ...annotation, id: 43, file_name: 'riverside.mp4', description: '清晨的河岸步道。' },
      } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    })

    const { wrapper, router } = await mountAt('/annotations/42')
    await router.push('/annotations/43')
    await flushPromises()

    expect(requestSignals[0]?.aborted).toBe(true)
    expect(wrapper.text()).toContain('riverside.mp4')
    expect(wrapper.text()).toContain('清晨的河岸步道')

    resolveFirst({ data: annotation } as unknown as Awaited<ReturnType<typeof annotationsApi.get>>)
    await flushPromises()

    expect(wrapper.get('#annotation-detail-heading').text()).toBe('riverside.mp4')
    expect(wrapper.text()).not.toContain('雨后的城市街道')
  })

  it('标注记录页没有明显的自动可访问性违规', async () => {
    const { wrapper } = await mountAt('/annotations')
    expect(await accessibilityViolationIds(wrapper.element)).toEqual([])
  })
})
