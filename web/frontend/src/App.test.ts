import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it, vi } from 'vitest'

import App from './App.vue'
import { healthApi } from '@/api'
import { createRouteLoadFeedback, routeLoadFeedbackKey } from '@/router/routeLoadFeedback'

const routeView = (title: string) =>
  defineComponent({
    template: `<section><p>${title}内容</p></section>`,
  })

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

describe('产品外壳导航', () => {
  it('首次打开深链时立即显示页面加载反馈', async () => {
    vi.spyOn(healthApi, 'check').mockResolvedValue({
      data: { status: 'ok', message: 'ready' },
    } as Awaited<ReturnType<typeof healthApi.check>>)
    const knowledgePage = deferred<ReturnType<typeof routeView>>()
    const history = createMemoryHistory()
    history.push('/search')
    const router = createRouter({
      history,
      routes: [
        { path: '/search', name: 'Search', component: () => knowledgePage.promise, meta: { title: '知识库' } },
      ],
    })
    const routeLoadFeedback = createRouteLoadFeedback(router)

    const wrapper = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [createPinia(), router],
        provide: { [routeLoadFeedbackKey as symbol]: routeLoadFeedback },
      },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="route-loading"]').text()).toContain('正在加载页面')

    knowledgePage.resolve(routeView('知识库'))
    await router.isReady()
    await flushPromises()
    expect(wrapper.text()).toContain('知识库内容')
  })

  it('用户可从任务页进入知识库且当前页面标题与导航同步更新', async () => {
    vi.spyOn(healthApi, 'check').mockResolvedValue({
      data: { status: 'ok', message: 'ready' },
    } as Awaited<ReturnType<typeof healthApi.check>>)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/tasks', name: 'Tasks', component: routeView('任务'), meta: { title: '任务' } },
        { path: '/annotations', name: 'Annotations', component: routeView('标注记录'), meta: { title: '标注记录' } },
        { path: '/search', name: 'Search', component: routeView('知识库'), meta: { title: '知识库' } },
        { path: '/chat', name: 'Chat', component: routeView('对话'), meta: { title: '对话' } },
        { path: '/tags', name: 'Tags', component: routeView('标签'), meta: { title: '标签' } },
        { path: '/settings', name: 'Settings', component: routeView('设置'), meta: { title: '设置' } },
      ],
    })
    await router.push('/tasks')
    await router.isReady()

    const wrapper = mount(App, {
      attachTo: document.body,
      global: { plugins: [createPinia(), router] },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('后端已连接')
    expect(wrapper.get('h1').text()).toBe('任务')

    const knowledgeBaseItem = wrapper
      .findAll('button')
      .find((item) => item.text().includes('知识库'))
    expect(knowledgeBaseItem).toBeDefined()

    await knowledgeBaseItem!.trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/search')
    expect(wrapper.get('h1').text()).toBe('知识库')
    expect(knowledgeBaseItem!.attributes('aria-current')).toBe('page')
  })

  it('延迟加载页面时给出反馈，并在多页面导航后保持导航状态', async () => {
    vi.spyOn(healthApi, 'check').mockResolvedValue({
      data: { status: 'ok', message: 'ready' },
    } as Awaited<ReturnType<typeof healthApi.check>>)
    const knowledgePage = deferred<ReturnType<typeof routeView>>()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/tasks', name: 'Tasks', component: routeView('任务'), meta: { title: '任务' } },
        { path: '/annotations', name: 'Annotations', component: routeView('标注记录'), meta: { title: '标注记录' } },
        { path: '/search', name: 'Search', component: () => knowledgePage.promise, meta: { title: '知识库' } },
        { path: '/chat', name: 'Chat', component: () => Promise.resolve(routeView('对话')), meta: { title: '对话' } },
        { path: '/tags', name: 'Tags', component: routeView('标签'), meta: { title: '标签' } },
        { path: '/settings', name: 'Settings', component: routeView('设置'), meta: { title: '设置' } },
      ],
    })
    await router.push('/tasks')
    await router.isReady()
    const wrapper = mount(App, {
      attachTo: document.body,
      global: { plugins: [createPinia(), router] },
    })

    const knowledgeBaseItem = wrapper.findAll('button').find((item) => item.text().includes('知识库'))!
    await knowledgeBaseItem.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="route-loading"]').text()).toContain('正在加载页面')

    knowledgePage.resolve(routeView('知识库'))
    await flushPromises()
    expect(wrapper.text()).toContain('知识库内容')

    const chatItem = wrapper.findAll('button').find((item) => item.text().includes('对话'))!
    await chatItem.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/chat')
    expect(chatItem.attributes('aria-current')).toBe('page')

    const tasksItem = wrapper.findAll('button').find((item) => item.text().includes('任务'))!
    await tasksItem.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/tasks')
    expect(tasksItem.attributes('aria-current')).toBe('page')
  })

  it('页面加载失败后用户可重试并继续导航', async () => {
    vi.spyOn(healthApi, 'check').mockResolvedValue({
      data: { status: 'ok', message: 'ready' },
    } as Awaited<ReturnType<typeof healthApi.check>>)
    let attempts = 0
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/tasks', name: 'Tasks', component: routeView('任务'), meta: { title: '任务' } },
        { path: '/annotations', name: 'Annotations', component: routeView('标注记录'), meta: { title: '标注记录' } },
        { path: '/search', name: 'Search', component: routeView('知识库'), meta: { title: '知识库' } },
        {
          path: '/chat',
          name: 'Chat',
          component: () => {
            attempts += 1
            return attempts === 1
              ? Promise.reject(new Error('chunk unavailable'))
              : Promise.resolve(routeView('对话'))
          },
          meta: { title: '对话' },
        },
        { path: '/tags', name: 'Tags', component: routeView('标签'), meta: { title: '标签' } },
        { path: '/settings', name: 'Settings', component: routeView('设置'), meta: { title: '设置' } },
      ],
    })
    await router.push('/tasks')
    await router.isReady()
    const wrapper = mount(App, {
      attachTo: document.body,
      global: { plugins: [createPinia(), router] },
    })

    const chatItem = wrapper.findAll('button').find((item) => item.text().includes('对话'))!
    await chatItem.trigger('click')
    await flushPromises()

    expect(wrapper.get('[role="alert"]').text()).toContain('页面加载失败')
    await wrapper.get('[data-testid="retry-route"]').trigger('click')
    await flushPromises()

    expect(attempts).toBe(2)
    expect(router.currentRoute.value.path).toBe('/chat')
    expect(wrapper.text()).toContain('对话内容')
  })

  it('页面持续加载失败时可重新加载应用获取新产物', async () => {
    vi.spyOn(healthApi, 'check').mockResolvedValue({
      data: { status: 'ok', message: 'ready' },
    } as Awaited<ReturnType<typeof healthApi.check>>)
    const reloadApplication = vi.fn()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/tasks', name: 'Tasks', component: routeView('任务'), meta: { title: '任务' } },
        { path: '/annotations', name: 'Annotations', component: routeView('标注记录'), meta: { title: '标注记录' } },
        { path: '/search', name: 'Search', component: routeView('知识库'), meta: { title: '知识库' } },
        { path: '/chat', name: 'Chat', component: () => Promise.reject(new Error('stale chunk')), meta: { title: '对话' } },
        { path: '/tags', name: 'Tags', component: routeView('标签'), meta: { title: '标签' } },
        { path: '/settings', name: 'Settings', component: routeView('设置'), meta: { title: '设置' } },
      ],
    })
    await router.push('/tasks')
    await router.isReady()
    const routeLoadFeedback = createRouteLoadFeedback(router, reloadApplication)
    const wrapper = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [createPinia(), router],
        provide: { [routeLoadFeedbackKey as symbol]: routeLoadFeedback },
      },
    })

    await wrapper.findAll('button').find((item) => item.text().includes('对话'))!.trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="retry-route"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('页面加载失败')

    await wrapper.get('[data-testid="reload-application"]').trigger('click')
    expect(reloadApplication).toHaveBeenCalledOnce()
  })
})
