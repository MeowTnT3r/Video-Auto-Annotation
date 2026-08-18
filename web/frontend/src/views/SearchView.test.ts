import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import axe from 'axe-core'

import { annotationsApi, chatApi, knowledgeApi, tasksApi } from '@/api'
import { useChatStore } from '@/stores/chat'
import SearchView from '@/views/SearchView.vue'
import type { KnowledgeSearchResponse, KnowledgeSearchResult, VideoAnnotation } from '@/types'

const MATCH_RUN_ID = '00000000-0000-4000-8000-000000000001'
const SCRIPT_THREAD_ID = '00000000-0000-4000-8000-000000000002'

const videoHit = (overrides: Partial<KnowledgeSearchResult> = {}): KnowledgeSearchResult => ({
  annotation_id: 42,
  file_name: 'street.mp4',
  granularity: 'video',
  relevance: 0.031,
  segment_index: null,
  start_seconds: null,
  end_seconds: null,
  segment_description: null,
  sources: ['vector'],
  ...overrides,
})

const searchResponse = (overrides: Partial<KnowledgeSearchResponse> = {}): KnowledgeSearchResponse => ({
  query: '雨天街道',
  total: 1,
  library_empty: false,
  degraded: false,
  results: [videoHit()],
  ...overrides,
})

const annotationDetail = (overrides: Partial<VideoAnnotation> = {}): VideoAnnotation => ({
  id: 42,
  task_id: 7,
  file_name: 'street.mp4',
  file_path: 'D:/videos/street.mp4',
  status: 'completed',
  description: '雨后的城市街道，行人穿过斑马线。',
  tags: ['城市', '雨天'],
  duration_seconds: 24,
  is_abnormal: false,
  abnormality_reason: null,
  confidence_scores: null,
  segments: [{ start_seconds: 8, end_seconds: 14.5, description: '行人撑伞穿过街道' }],
  keyframes: [{
    frame_idx: 120,
    timestamp_sec: 12,
    thumbnail_url: '/api/annotations/video/42/keyframes/frame-000120.jpg',
  }],
  provider_name: 'MiMo-V2.5',
  indexed: true,
  processing_timestamp: '2026-08-17T08:00:00Z',
  error_message: null,
  ...overrides,
})

async function mountSearch(path = '/search') {
  const pinia = createPinia()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/search', name: 'Search', component: SearchView },
      {
        path: '/annotations/:id',
        name: 'AnnotationDetail',
        component: defineComponent({ template: '<main><h2>标注记录详情</h2></main>' }),
      },
    ],
  })
  await router.push(path)
  await router.isReady()

  const host = defineComponent({
    components: { RouterView },
    template: '<main class="workspace-content"><router-view /></main>',
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [pinia, router, naive] },
  })
  await flushPromises()
  return { wrapper, router, pinia }
}

function encodeSseEvent(sequence: number, event: string, payload: Record<string, unknown>) {
  return new TextEncoder().encode([
    `id: match-${sequence}`,
    `event: ${event}`,
    `data: ${JSON.stringify({ thread_id: SCRIPT_THREAD_ID, sequence, ...payload })}`,
    '',
    '',
  ].join('\n'))
}

function streamResponse(events: Uint8Array[]) {
  return new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      events.forEach((event) => controller.enqueue(event))
      controller.close()
    },
  }), {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

function materialResult(query: string, overrides: Record<string, unknown> = {}) {
  return {
    ok: true,
    data: {
      query,
      total: 1,
      results: [videoHit({
        annotation_id: query === '夜间车流' ? 42 : 43,
        file_name: query === '夜间车流' ? 'night.mp4' : 'control-room.mp4',
        granularity: 'segment',
        segment_index: 0,
        start_seconds: 2,
        end_seconds: 8,
        segment_description: query,
      })],
    },
    ...overrides,
  }
}

describe('知识库检索路由流程', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    vi.spyOn(globalThis.crypto, 'randomUUID')
      .mockReturnValueOnce(MATCH_RUN_ID)
      .mockReturnValueOnce(SCRIPT_THREAD_ID)
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: annotationDetail(),
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('同一标注记录只补取一次详情并展示真实关键帧、标签与时长', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        total: 2,
        results: [
          videoHit(),
          videoHit({
            granularity: 'segment',
            relevance: 0.026,
            segment_index: 0,
            start_seconds: 8,
            end_seconds: 14.5,
            segment_description: '行人撑伞穿过街道',
            sources: ['fts'],
          }),
        ],
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)

    const { wrapper } = await mountSearch('/search?q=雨天街道')

    expect(annotationsApi.get).toHaveBeenCalledTimes(1)
    expect(annotationsApi.get).toHaveBeenCalledWith(42)
    expect(wrapper.get('img[alt="street.mp4 的关键帧，12.0 秒"]').attributes('src'))
      .toBe('/api/annotations/video/42/keyframes/frame-000120.jpg')
    expect(wrapper.text()).toContain('城市')
    expect(wrapper.text()).toContain('雨天')
    expect(wrapper.text()).toContain('24.0 秒')
    expect(wrapper.text()).toContain('雨后的城市街道，行人穿过斑马线。')
  })

  it('详情补取限制并发并在重复搜索时复用会话缓存', async () => {
    const ids = [1, 2, 3, 4, 5, 6]
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        total: ids.length,
        results: ids.map((id) => videoHit({ annotation_id: id, file_name: `video-${id}.mp4` })),
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)

    let active = 0
    let maximumActive = 0
    const resolvers = new Map<number, () => void>()
    vi.spyOn(annotationsApi, 'get').mockImplementation((id) => new Promise((resolve) => {
      active += 1
      maximumActive = Math.max(maximumActive, active)
      resolvers.set(id, () => {
        active -= 1
        const response = { data: annotationDetail({ id, file_name: `video-${id}.mp4` }) } as Awaited<ReturnType<typeof annotationsApi.get>>
        resolve(response)
      })
    }))

    const { router } = await mountSearch('/search?q=街道')

    expect(annotationsApi.get).toHaveBeenCalledTimes(4)
    expect(maximumActive).toBe(4)

    resolvers.get(1)?.()
    await flushPromises()
    expect(annotationsApi.get).toHaveBeenCalledTimes(5)

    resolvers.get(2)?.()
    await flushPromises()
    expect(annotationsApi.get).toHaveBeenCalledTimes(6)

    for (const id of [3, 4, 5, 6]) resolvers.get(id)?.()
    await flushPromises()

    await router.push('/search?q=雨后街道')
    await flushPromises()

    expect(annotationsApi.get).toHaveBeenCalledTimes(6)
  })

  it('缺失缩略图使用稳定空媒体且单个富化失败不抹掉其他结果', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        total: 2,
        results: [
          videoHit(),
          videoHit({ annotation_id: 77, file_name: 'riverside.mp4', relevance: 0.02 }),
        ],
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    const getDetail = vi.spyOn(annotationsApi, 'get').mockImplementation((id) => {
      if (id === 77) return Promise.reject(new Error('detail unavailable'))
      return Promise.resolve({
        data: annotationDetail({ keyframes: [] }),
      } as Awaited<ReturnType<typeof annotationsApi.get>>)
    })

    const { wrapper } = await mountSearch('/search?q=空镜头')

    expect(wrapper.get('[role="img"][aria-label="street.mp4 没有可用关键帧"]').text())
      .toContain('暂无关键帧')
    expect(wrapper.text()).toContain('street.mp4')
    expect(wrapper.text()).toContain('riverside.mp4')
    expect(wrapper.get('[role="alert"]').text()).toContain('详情补充失败')
    expect(wrapper.text()).toContain('相关度 0.0200')

    getDetail.mockResolvedValue({
      data: annotationDetail({ id: 77, file_name: 'riverside.mp4' }),
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    await wrapper.get('button[aria-label="重新补充 riverside.mp4 的详情"]').trigger('click')
    await flushPromises()

    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.get('img[alt="riverside.mp4 的关键帧，12.0 秒"]').attributes('src'))
      .toBe('/api/annotations/video/42/keyframes/frame-000120.jpg')
    expect(getDetail).toHaveBeenCalledTimes(3)
  })

  it('多个分段命中共享时间轴且选择后同步描述与最近关键帧', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        total: 3,
        results: [
          videoHit(),
          videoHit({
            granularity: 'segment',
            relevance: 0.029,
            segment_index: 0,
            start_seconds: 2,
            end_seconds: 6,
            segment_description: '车辆驶入雨中街道',
          }),
          videoHit({
            granularity: 'segment',
            relevance: 0.027,
            segment_index: 1,
            start_seconds: 18,
            end_seconds: 24,
            segment_description: '行人撑伞穿过斑马线',
          }),
        ],
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    vi.spyOn(annotationsApi, 'get').mockResolvedValue({
      data: annotationDetail({
        duration_seconds: 30,
        keyframes: [
          { frame_idx: 30, timestamp_sec: 3, thumbnail_url: '/api/keyframes/30.jpg' },
          { frame_idx: 210, timestamp_sec: 21, thumbnail_url: '/api/keyframes/210.jpg' },
        ],
      }),
    } as Awaited<ReturnType<typeof annotationsApi.get>>)

    const { wrapper } = await mountSearch('/search?q=雨中街道')

    expect(wrapper.text()).toContain('视频级命中')
    expect(wrapper.text()).toContain('整段摘要匹配')
    expect(wrapper.findAll('button[aria-label^="选择分段 "]')).toHaveLength(2)

    await wrapper.get('button[aria-label="选择分段 2，18 秒至 24 秒，行人撑伞穿过斑马线"]').trigger('click')

    const review = wrapper.get('[aria-live="polite"]')
    expect(review.text()).toContain('行人撑伞穿过斑马线')
    expect(review.text()).toContain('最近关键帧 21 秒')
    expect(review.get('img').attributes('src')).toBe('/api/keyframes/210.jpg')
  })

  it('重复搜索改变命中分段集合时重置时间轴选择', async () => {
    const segmentHit = (index: number, start: number, end: number, description: string) => videoHit({
      granularity: 'segment',
      segment_index: index,
      start_seconds: start,
      end_seconds: end,
      segment_description: description,
    })
    vi.spyOn(knowledgeApi, 'search')
      .mockResolvedValueOnce({
        data: searchResponse({
          total: 2,
          results: [
            segmentHit(0, 2, 6, '车辆驶入雨中街道'),
            segmentHit(1, 18, 24, '行人撑伞穿过斑马线'),
          ],
        }),
      } as Awaited<ReturnType<typeof knowledgeApi.search>>)
      .mockResolvedValueOnce({
        data: searchResponse({
          results: [segmentHit(2, 26, 29, '雨后街道恢复安静')],
        }),
      } as Awaited<ReturnType<typeof knowledgeApi.search>>)

    const { wrapper, router } = await mountSearch('/search?q=雨中街道')
    await wrapper.get('button[aria-label="选择分段 2，18 秒至 24 秒，行人撑伞穿过斑马线"]').trigger('click')

    await router.push('/search?q=雨后街道')
    await flushPromises()

    const remainingSegment = wrapper.get('button[aria-label="选择分段 1，26 秒至 29 秒，雨后街道恢复安静"]')
    expect(remainingSegment.attributes('aria-pressed')).toBe('true')
    expect(wrapper.get('[aria-live="polite"]').text()).toContain('雨后街道恢复安静')
  })

  it('从结果进入详情后浏览器返回会恢复查询、结果与原滚动位置', async () => {
    const search = vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse(),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    const scrollTo = vi.spyOn(HTMLElement.prototype, 'scrollTo').mockImplementation(() => undefined)
    const originalPath = '/search?q=雨天街道&tags=城市&tags=雨天'
    const { wrapper, router } = await mountSearch(originalPath)
    const scrollContainer = wrapper.get('.workspace-content').element as HTMLElement
    scrollContainer.scrollTop = 640

    await wrapper.get('a[aria-label="查看 street.mp4 的完整标注记录"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('AnnotationDetail')
    expect(router.currentRoute.value.params.id).toBe('42')
    expect(router.currentRoute.value.query.return_to).toBe(originalPath)
    expect(wrapper.text()).toContain('标注记录详情')

    router.back()
    await flushPromises()

    expect(router.currentRoute.value.query).toEqual({ q: '雨天街道', tags: ['城市', '雨天'] })
    expect(wrapper.text()).toContain('street.mp4')
    expect(search).toHaveBeenCalledTimes(1)
    expect(annotationsApi.get).toHaveBeenCalledTimes(1)
    expect(scrollTo).toHaveBeenCalledWith({ top: 640, behavior: 'auto' })
  })

  it('富媒体结果与可交互时间轴没有明显的自动可访问性违规', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        results: [videoHit({
          granularity: 'segment',
          segment_index: 0,
          start_seconds: 8,
          end_seconds: 14.5,
          segment_description: '行人撑伞穿过街道',
        })],
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)

    const { wrapper } = await mountSearch('/search?q=雨天街道')
    const report = await axe.run(wrapper.element, {
      rules: { 'color-contrast': { enabled: false } },
    })

    expect(report.violations.map((violation) => violation.id)).toEqual([])
  })

  it('提交筛选后写入路由并合并同一标注记录的双粒度命中', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: {
        query: '雨天街道',
        total: 3,
        library_empty: false,
        degraded: false,
        results: [
          {
            annotation_id: 42,
            file_name: 'street.mp4',
            granularity: 'video',
            relevance: 0.031,
            segment_index: null,
            start_seconds: null,
            end_seconds: null,
            segment_description: null,
            sources: ['vector'],
          },
          {
            annotation_id: 42,
            file_name: 'street.mp4',
            granularity: 'segment',
            relevance: 0.026,
            segment_index: 1,
            start_seconds: 8,
            end_seconds: 14.5,
            segment_description: '行人撑伞穿过街道',
            sources: ['fts'],
          },
          {
            annotation_id: 77,
            file_name: 'riverside.mp4',
            granularity: 'video',
            relevance: 0.02,
            segment_index: null,
            start_seconds: null,
            end_seconds: null,
            segment_description: null,
            sources: ['vector', 'fts'],
          },
        ],
      },
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)

    const { wrapper, router } = await mountSearch()
    await wrapper.get('input[name="q"]').setValue('雨天街道')
    await wrapper.get('input[name="tags"]').setValue('城市, 雨天')
    await wrapper.get('input[name="min_duration"]').setValue('5')
    await wrapper.get('input[name="max_duration"]').setValue('90')
    await wrapper.get('select[name="limit"]').setValue('20')
    await wrapper.get('select[name="granularity"]').setValue('segment')
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(router.currentRoute.value.query).toEqual({
      q: '雨天街道',
      tags: ['城市', '雨天'],
      min_duration: '5',
      max_duration: '90',
      limit: '20',
      granularity: 'segment',
    })
    expect(knowledgeApi.search).toHaveBeenCalledWith({
      query: '雨天街道',
      tags: ['城市', '雨天'],
      minDuration: 5,
      maxDuration: 90,
      limit: 20,
      granularity: 'segment',
    }, expect.any(AbortSignal))

    const detailLinks = wrapper.findAll('a[aria-label$="的完整标注记录"]')
    expect(detailLinks).toHaveLength(2)
    const firstCardText = detailLinks[0].element.closest('article')?.textContent ?? ''
    expect(firstCardText).toContain('street.mp4')
    expect(firstCardText).toContain('视频级命中')
    expect(firstCardText).toContain('分段级命中')
    expect(firstCardText).toContain('8 秒至 14.5 秒')
    expect(firstCardText).toContain('行人撑伞穿过街道')
    expect(firstCardText).toContain('语义召回')
    expect(firstCardText).toContain('关键词召回')
  })

  it('非法时长范围在客户端阻止请求并把错误放在筛选字段旁', async () => {
    const search = vi.spyOn(knowledgeApi, 'search')
    const { wrapper, router } = await mountSearch()

    await wrapper.get('input[name="q"]').setValue('街道')
    await wrapper.get('input[name="min_duration"]').setValue('90')
    await wrapper.get('input[name="max_duration"]').setValue('5')
    await wrapper.get('form').trigger('submit')

    expect(search).not.toHaveBeenCalled()
    expect(router.currentRoute.value.fullPath).toBe('/search')
    expect(wrapper.get('[role="alert"]').text()).toContain('最短时长不能大于最长时长')
  })

  it('刷新式进入和浏览器后退都从路由恢复筛选与检索', async () => {
    const search = vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse(),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    const { wrapper, router } = await mountSearch('/search?q=雨天街道&tags=城市&tags=雨天&min_duration=5&limit=20&granularity=segment')

    expect((wrapper.get('input[name="q"]').element as HTMLInputElement).value).toBe('雨天街道')
    expect((wrapper.get('input[name="tags"]').element as HTMLInputElement).value).toBe('城市, 雨天')
    expect((wrapper.get('input[name="min_duration"]').element as HTMLInputElement).value).toBe('5')
    expect((wrapper.get('select[name="granularity"]').element as HTMLSelectElement).value).toBe('segment')

    await router.push('/search?q=河岸&limit=10')
    await flushPromises()
    expect((wrapper.get('input[name="q"]').element as HTMLInputElement).value).toBe('河岸')

    router.back()
    await flushPromises()

    expect(router.currentRoute.value.query.q).toBe('雨天街道')
    expect((wrapper.get('input[name="tags"]').element as HTMLInputElement).value).toBe('城市, 雨天')
    expect(search).toHaveBeenLastCalledWith(expect.objectContaining({
      query: '雨天街道',
      tags: ['城市', '雨天'],
      limit: 20,
      granularity: 'segment',
    }), expect.any(AbortSignal))
  })

  it('空知识库与普通无命中显示不同说明和恢复动作', async () => {
    vi.spyOn(knowledgeApi, 'search')
      .mockResolvedValueOnce({
        data: searchResponse({ total: 0, results: [], library_empty: true }),
      } as Awaited<ReturnType<typeof knowledgeApi.search>>)
      .mockResolvedValueOnce({
        data: searchResponse({ total: 0, results: [] }),
      } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    const { wrapper, router } = await mountSearch('/search?q=空镜头')

    expect(wrapper.text()).toContain('知识库还是空的')
    expect(wrapper.get('a').text()).toBe('查看标注记录')

    await router.push('/search?q=不存在的画面')
    await flushPromises()

    expect(wrapper.text()).toContain('没有找到匹配素材')
    expect(wrapper.text()).not.toContain('知识库还是空的')
    expect(wrapper.find('a').exists()).toBe(false)
    expect(wrapper.text()).toContain('清空筛选')
  })

  it('语义召回降级时保留关键词结果并明确说明降级范围', async () => {
    vi.spyOn(knowledgeApi, 'search').mockResolvedValue({
      data: searchResponse({
        degraded: true,
        results: [videoHit({ sources: ['fts'] })],
      }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    const { wrapper } = await mountSearch('/search?q=雨天街道')

    expect(wrapper.get('[role="status"]').text()).toContain('语义召回暂时降级')
    expect(wrapper.text()).toContain('关键词召回')
    expect(wrapper.text()).toContain('street.mp4')
  })

  it('服务不可用、服务端校验和普通失败使用不同错误反馈', async () => {
    const search = vi.spyOn(knowledgeApi, 'search')
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 503, data: { detail: '知识库不可用: FTS 故障' } } })
      .mockRejectedValueOnce({ isAxiosError: true, response: { status: 422, data: { detail: '查询文本不合法' } } })
      .mockRejectedValueOnce(new Error('network unavailable'))
    const { wrapper, router } = await mountSearch('/search?q=第一次')

    expect(wrapper.get('[role="alert"]').text()).toContain('知识库服务暂不可用')
    expect(wrapper.text()).toContain('知识库不可用: FTS 故障')

    await router.push('/search?q=第二次')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('检索条件未通过服务端校验')
    expect(wrapper.text()).toContain('查询文本不合法')

    await router.push('/search?q=第三次')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('检索请求失败')
    expect(search).toHaveBeenCalledTimes(3)
  })

  it('快速切换路由时取消旧请求且迟到响应不会覆盖当前结果', async () => {
    let resolveFirst!: (value: Awaited<ReturnType<typeof knowledgeApi.search>>) => void
    let resolveSecond!: (value: Awaited<ReturnType<typeof knowledgeApi.search>>) => void
    const firstRequest = new Promise<Awaited<ReturnType<typeof knowledgeApi.search>>>((resolve) => { resolveFirst = resolve })
    const secondRequest = new Promise<Awaited<ReturnType<typeof knowledgeApi.search>>>((resolve) => { resolveSecond = resolve })
    const signals: AbortSignal[] = []
    vi.spyOn(knowledgeApi, 'search').mockImplementation((_criteria, signal) => {
      if (signal) signals.push(signal)
      return signals.length === 1 ? firstRequest : secondRequest
    })
    const { wrapper, router } = await mountSearch('/search?q=旧查询')

    await router.push('/search?q=新查询')
    await flushPromises()
    expect(signals[0].aborted).toBe(true)

    resolveSecond({
      data: searchResponse({ query: '新查询', results: [videoHit({ annotation_id: 88, file_name: 'new.mp4' })] }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    await flushPromises()
    expect(wrapper.text()).toContain('new.mp4')

    resolveFirst({
      data: searchResponse({ query: '旧查询', results: [videoHit({ file_name: 'old.mp4' })] }),
    } as Awaited<ReturnType<typeof knowledgeApi.search>>)
    await flushPromises()

    expect(wrapper.text()).toContain('new.mp4')
    expect(wrapper.text()).not.toContain('old.mp4')
  })

  it('离开页面取消请求时安全处理 Axios 的取消拒绝', async () => {
    let requestSignal: AbortSignal | undefined
    vi.spyOn(knowledgeApi, 'search').mockImplementation((_criteria, signal) => {
      requestSignal = signal
      return new Promise((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject({ isAxiosError: true, code: 'ERR_CANCELED' }))
      })
    })
    const { wrapper } = await mountSearch('/search?q=离开前仍在检索')

    wrapper.unmount()
    await flushPromises()

    expect(requestSignal?.aborted).toBe(true)
  })

  it('脚本匹配使用独立线程并流式保留分镜拆解和最终总结', async () => {
    const search = vi.spyOn(knowledgeApi, 'search')
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    const fetcher = vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
    }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } }))
    vi.stubGlobal('fetch', fetcher)

    const { wrapper, router, pinia } = await mountSearch()
    const chat = useChatStore(pinia)
    chat.$patch({ threadId: 'ordinary-chat-thread' })
    const tabs = wrapper.findAll('[role="tab"]')

    expect(tabs.map((tab) => tab.text())).toEqual(['素材检索', '脚本匹配'])
    await tabs[1].trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.query.mode).toBe('match')
    expect(search).not.toHaveBeenCalled()

    await wrapper.get('textarea[name="script"]').setValue('夜间车流驶过路口\n随后切到监控中心')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    const request = JSON.parse(String(fetcher.mock.calls[0][1]?.body)) as Record<string, string>
    expect(request.message).toContain('夜间车流驶过路口')
    expect(request.thread_id).not.toBe('ordinary-chat-thread')
    expect(request.run_id).toBeTruthy()
    expect(chat.threadId).toBe('ordinary-chat-thread')

    streamController.enqueue(encodeSseEvent(1, 'text_delta', {
      delta: '分镜拆解：\n1. 语义描述：夜间车流；领域标签：交通；时长：6 秒；场景：夜间路口',
    }))
    await flushPromises()
    expect(wrapper.text()).toContain('领域标签：交通')
    expect(wrapper.text()).toContain('场景：夜间路口')

    streamController.enqueue(encodeSseEvent(2, 'final_answer', {
      run_id: request.run_id,
      text: '最终总结：夜间路口素材与监控中心素材可以顺序衔接。',
    }))
    streamController.enqueue(encodeSseEvent(3, 'done', {}))
    streamController.close()
    await flushPromises()

    expect(wrapper.get('[data-testid="script-final-summary"]').text()).toContain('最终总结')
    expect(wrapper.text()).toContain('领域标签：交通')
  })

  it('脚本候选使用领域结果组件展示真实关键帧、精确分段与推荐理由', async () => {
    vi.mocked(annotationsApi.get).mockResolvedValueOnce({
      data: annotationDetail({ file_name: 'night.mp4' }),
    } as Awaited<ReturnType<typeof annotationsApi.get>>)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', {
        name: 'search_videos',
        arguments: { query: '夜间车流', tags: ['交通'] },
      }),
      encodeSseEvent(2, 'tool_call_result', {
        name: 'search_videos',
        result: materialResult('夜间车流', {
          data: {
            query: '夜间车流',
            total: 1,
            results: [videoHit({
              file_name: 'night.mp4',
              granularity: 'segment',
              segment_index: 0,
              start_seconds: 8,
              end_seconds: 14.5,
              segment_description: '车辆驶过湿润的夜间路口',
              sources: ['vector', 'fts'],
            })],
          },
        }),
      }),
      encodeSseEvent(3, 'final_answer', { run_id: MATCH_RUN_ID, text: '夜间车流素材可用于开场。' }),
      encodeSseEvent(4, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流驶过路口')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    expect(annotationsApi.get).toHaveBeenCalledOnce()
    expect(annotationsApi.get).toHaveBeenCalledWith(42)
    expect(wrapper.get('.storyboard-group .search-result img').attributes('src'))
      .toBe('/api/annotations/video/42/keyframes/frame-000120.jpg')
    expect(wrapper.get('.storyboard-group').text()).toContain('命中分段时间轴')
    expect(wrapper.get('.storyboard-group').text()).toContain('语义召回')
    expect(wrapper.get('.storyboard-group').text()).toContain('关键词召回')
    expect(wrapper.get('.storyboard-group').text())
      .toContain('相关度 0.031；命中分段 8 秒至 14.5 秒，可直接定位使用')
    expect(wrapper.get('[data-testid="storyboard-query"]').text()).toBe('夜间车流')
    expect(wrapper.get('[data-testid="script-final-summary"]').text()).toContain('夜间车流素材可用于开场')
  })

  it('同一素材按相关度和分段可用性选择重点分镜并复用详情缓存', async () => {
    const repeatedCandidate = (query: string, relevance: number, granularity: 'video' | 'segment') => videoHit({
      file_name: 'shared-night.mp4',
      granularity,
      relevance,
      segment_index: granularity === 'segment' ? 0 : null,
      start_seconds: granularity === 'segment' ? 8 : null,
      end_seconds: granularity === 'segment' ? 14.5 : null,
      segment_description: granularity === 'segment' ? query : null,
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '夜间车流' } }),
      encodeSseEvent(2, 'tool_call_start', { name: 'search_videos', arguments: { query: '城市转场' } }),
      encodeSseEvent(3, 'tool_call_result', {
        name: 'search_videos',
        result: materialResult('夜间车流', {
          data: {
            query: '夜间车流',
            total: 1,
            results: [repeatedCandidate('夜间城市道路', 0.8, 'video')],
          },
        }),
      }),
      encodeSseEvent(4, 'tool_call_result', {
        name: 'search_videos',
        result: materialResult('城市转场', {
          data: {
            query: '城市转场',
            total: 2,
            results: [
              repeatedCandidate('城市灯光转场', 0.8, 'segment'),
              { ...repeatedCandidate('城市夜景全貌', 0.7, 'video'), sources: ['fts'] },
            ],
          },
        }),
      }),
      encodeSseEvent(5, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流后转入城市全景')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    const groups = wrapper.findAll('[data-testid="storyboard-group"]')
    const groupsByQuery = Object.fromEntries(groups.map((group) => [
      group.get('[data-testid="storyboard-query"]').text(),
      group,
    ]))
    expect(groupsByQuery['夜间车流']?.findAll('.search-result')).toHaveLength(0)
    expect(groupsByQuery['夜间车流']?.text()).toContain('已在「城市转场」分镜重点推荐')
    expect(groupsByQuery['城市转场']?.findAll('.search-result')).toHaveLength(1)
    expect(groupsByQuery['城市转场']?.text()).toContain('分段级命中')
    expect(groupsByQuery['城市转场']?.text()).toContain('视频级命中')
    expect(groupsByQuery['城市转场']?.text()).toContain('关键词召回')
    expect(annotationsApi.get).toHaveBeenCalledOnce()
    expect(annotationsApi.get).toHaveBeenCalledWith(42)
  })

  it('每个分镜只富化与最终总结一致的前三个重点候选', async () => {
    const candidates = [50, 51, 52, 53].map((annotationId, index) => videoHit({
      annotation_id: annotationId,
      file_name: `candidate-${annotationId}.mp4`,
      relevance: 0.9 - index * 0.1,
    }))
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '城市夜景' } }),
      encodeSseEvent(2, 'tool_call_result', {
        name: 'search_videos',
        result: materialResult('城市夜景', {
          data: { query: '城市夜景', total: candidates.length, results: candidates },
        }),
      }),
      encodeSseEvent(3, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('城市夜景')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    expect(wrapper.findAll('.storyboard-group .search-result')).toHaveLength(3)
    expect(wrapper.text()).toContain('candidate-50.mp4')
    expect(wrapper.text()).toContain('candidate-52.mp4')
    expect(wrapper.text()).not.toContain('candidate-53.mp4')
    expect(annotationsApi.get).toHaveBeenCalledTimes(3)
    expect(annotationsApi.get).not.toHaveBeenCalledWith(53)
  })

  it('并行工具结果全部结束后才富化最终胜出的候选', async () => {
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
    }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间道路转入城市全景')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    streamController.enqueue(encodeSseEvent(1, 'tool_call_start', {
      name: 'search_videos',
      arguments: { query: '夜间道路' },
    }))
    streamController.enqueue(encodeSseEvent(2, 'tool_call_result', {
      name: 'search_videos',
      result: materialResult('夜间道路', {
        data: { query: '夜间道路', total: 1, results: [videoHit({ relevance: 0.7 })] },
      }),
    }))
    await flushPromises()

    expect(wrapper.get('[data-testid="storyboard-group"]').text()).toContain('street.mp4')
    expect(annotationsApi.get).not.toHaveBeenCalled()

    streamController.enqueue(encodeSseEvent(3, 'tool_call_start', {
      name: 'search_videos',
      arguments: { query: '城市全景' },
    }))
    streamController.enqueue(encodeSseEvent(4, 'tool_call_result', {
      name: 'search_videos',
      result: materialResult('城市全景', {
        data: {
          query: '城市全景',
          total: 1,
          results: [videoHit({
            relevance: 0.9,
            granularity: 'segment',
            segment_index: 0,
            start_seconds: 8,
            end_seconds: 14.5,
            segment_description: '城市全景',
          })],
        },
      }),
    }))
    streamController.enqueue(encodeSseEvent(5, 'done', {}))
    streamController.close()
    await flushPromises()

    expect(annotationsApi.get).toHaveBeenCalledOnce()
    expect(annotationsApi.get).toHaveBeenCalledWith(42)
  })

  it('候选富化局部失败与缺失关键帧不会清空其他分镜结果', async () => {
    vi.mocked(annotationsApi.get).mockImplementation((id) => {
      if (id === 42) {
        return Promise.resolve({
          data: annotationDetail({ id, file_name: 'no-keyframe.mp4', keyframes: [] }),
        } as Awaited<ReturnType<typeof annotationsApi.get>>)
      }
      return Promise.reject(new Error('detail unavailable'))
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '夜间车流' } }),
      encodeSseEvent(2, 'tool_call_result', {
        name: 'search_videos',
        result: materialResult('夜间车流', {
          data: {
            query: '夜间车流',
            total: 2,
            results: [
              videoHit({
                file_name: 'no-keyframe.mp4',
                granularity: 'segment',
                segment_index: 0,
                start_seconds: 8,
                end_seconds: 14.5,
                segment_description: '夜间车流',
              }),
              videoHit({ annotation_id: 43, file_name: 'detail-failed.mp4', relevance: 0.02 }),
            ],
          },
        }),
      }),
      encodeSseEvent(3, 'final_answer', { run_id: MATCH_RUN_ID, text: '已保留可用的候选素材。' }),
      encodeSseEvent(4, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    expect(wrapper.findAll('.storyboard-group .search-result')).toHaveLength(2)
    expect(wrapper.text()).toContain('暂无关键帧')
    expect(wrapper.text()).toContain('标注记录详情补充失败，基础检索信息仍可使用。')
    expect(wrapper.text()).toContain('no-keyframe.mp4')
    expect(wrapper.text()).toContain('detail-failed.mp4')
    expect(wrapper.get('[data-testid="script-final-summary"]').text()).toContain('已保留可用的候选素材')
  })

  it('乱序工具结果按结构化查询归入稳定分镜组且局部失败不影响其他组', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '监控中心', tags: ['安防'] } }),
      encodeSseEvent(2, 'tool_call_start', { name: 'search_videos', arguments: { query: '夜间车流', tags: ['交通'] } }),
      encodeSseEvent(3, 'tool_call_result', {
        name: 'search_videos',
        result: { ok: false, error: '该分镜检索失败' },
      }),
      encodeSseEvent(4, 'tool_call_result', { name: 'search_videos', result: materialResult('夜间车流') }),
      encodeSseEvent(5, 'error', { code: 'tool_failure', message: '该分镜检索失败' }),
      encodeSseEvent(6, 'final_answer', { run_id: MATCH_RUN_ID, text: '最终总结仍然保留。' }),
      encodeSseEvent(7, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流后切到监控中心')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    const groups = wrapper.findAll('[data-testid="storyboard-group"]')
    const groupsByQuery = Object.fromEntries(groups.map((group) => [
      group.get('[data-testid="storyboard-query"]').text(),
      group.text(),
    ]))
    expect(groupsByQuery['夜间车流']).toContain('night.mp4')
    expect(groupsByQuery['夜间车流']).toContain('检索完成')
    expect(groupsByQuery['监控中心']).toContain('该分镜检索失败')
    expect(wrapper.get('[data-testid="script-final-summary"]').text()).toContain('最终总结仍然保留')
    expect(wrapper.find('[data-testid="script-run-error"]').exists()).toBe(false)
  })

  it('整轮错误保留已经完成的分镜组', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([
      encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '夜间车流' } }),
      encodeSseEvent(2, 'tool_call_result', { name: 'search_videos', result: materialResult('夜间车流') }),
      encodeSseEvent(3, 'error', { code: 'internal_stream_error', message: '素材匹配运行异常' }),
      encodeSseEvent(4, 'done', {}),
    ])))

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()

    expect(wrapper.get('[data-testid="storyboard-group"]').text()).toContain('night.mp4')
    expect(wrapper.get('[data-testid="script-run-error"]').text()).toContain('素材匹配运行异常')
  })

  it('停止只取消当前脚本匹配并保留已完成分镜', async () => {
    let streamController!: ReadableStreamDefaultController<Uint8Array>
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
    }), { status: 200, headers: { 'Content-Type': 'text/event-stream' } })))
    const cancelChat = vi.spyOn(chatApi, 'cancel').mockResolvedValue({
      data: { thread_id: 'script-thread', cancelled: true },
    } as Awaited<ReturnType<typeof chatApi.cancel>>)
    const cancelTask = vi.spyOn(tasksApi, 'cancel')

    const { wrapper } = await mountSearch('/search?mode=match')
    await wrapper.get('textarea[name="script"]').setValue('夜间车流')
    await wrapper.get('form[aria-label="脚本匹配输入"]').trigger('submit')
    await flushPromises()
    streamController.enqueue(encodeSseEvent(1, 'tool_call_start', { name: 'search_videos', arguments: { query: '夜间车流' } }))
    streamController.enqueue(encodeSseEvent(2, 'tool_call_result', { name: 'search_videos', result: materialResult('夜间车流') }))
    await flushPromises()

    await wrapper.get('button[aria-label="停止素材匹配"]').trigger('click')
    await flushPromises()
    expect(cancelChat).toHaveBeenCalledWith({ thread_id: SCRIPT_THREAD_ID })
    expect(cancelTask).not.toHaveBeenCalled()

    streamController.enqueue(encodeSseEvent(3, 'done', { reason: 'cancelled' }))
    streamController.close()
    await flushPromises()

    expect(wrapper.text()).toContain('素材匹配已停止')
    expect(wrapper.get('[data-testid="storyboard-group"]').text()).toContain('night.mp4')
    expect(wrapper.get('[data-testid="storyboard-group"] img').attributes('src'))
      .toBe('/api/annotations/video/42/keyframes/frame-000120.jpg')
  })

  it('检索表单没有明显的自动可访问性违规', async () => {
    const { wrapper } = await mountSearch()

    const report = await axe.run(wrapper.element, {
      rules: { 'color-contrast': { enabled: false } },
    })

    expect(report.violations.map((violation) => violation.id)).toEqual([])
  })
})
