import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import axe from 'axe-core'

import { knowledgeApi } from '@/api'
import SearchView from '@/views/SearchView.vue'
import type { KnowledgeSearchResponse, KnowledgeSearchResult } from '@/types'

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

async function mountSearch(path = '/search') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/search', name: 'Search', component: SearchView }],
  })
  await router.push(path)
  await router.isReady()

  const wrapper = mount(SearchView, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('知识库检索路由流程', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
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

    const resultCards = wrapper.findAll('article')
    expect(resultCards).toHaveLength(2)
    expect(resultCards[0].text()).toContain('street.mp4')
    expect(resultCards[0].text()).toContain('视频级命中')
    expect(resultCards[0].text()).toContain('分段级命中')
    expect(resultCards[0].text()).toContain('8 秒至 14.5 秒')
    expect(resultCards[0].text()).toContain('行人撑伞穿过街道')
    expect(resultCards[0].text()).toContain('语义召回')
    expect(resultCards[0].text()).toContain('关键词召回')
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

  it('两个工作模式入口明确且切换到脚本匹配时不发起素材检索', async () => {
    const search = vi.spyOn(knowledgeApi, 'search')
    const { wrapper, router } = await mountSearch()
    const tabs = wrapper.findAll('[role="tab"]')

    expect(tabs.map((tab) => tab.text())).toEqual(['素材检索', '脚本匹配'])
    await tabs[1].trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.query.mode).toBe('match')
    expect(wrapper.text()).toContain('脚本匹配的流式分镜拆解与候选素材将在后续工单接入')
    expect(search).not.toHaveBeenCalled()
  })

  it('检索表单没有明显的自动可访问性违规', async () => {
    const { wrapper } = await mountSearch()

    const report = await axe.run(wrapper.element, {
      rules: { 'color-contrast': { enabled: false } },
    })

    expect(report.violations.map((violation) => violation.id)).toEqual([])
  })
})
