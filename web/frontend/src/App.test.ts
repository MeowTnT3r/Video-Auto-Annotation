import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, type RouteRecordRaw, type Router } from 'vue-router'
import { describe, expect, it, vi } from 'vitest'

import App from './App.vue'
import { healthApi } from '@/api'
import {
  createRouteLoadFeedback,
  routeLoadFeedbackKey,
  type RouteLoadFeedback,
} from '@/router/routeLoadFeedback'

const routeView = (title: string) =>
  defineComponent({
    template: `<section><p>${title}内容</p></section>`,
  })

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

function mockHealthyBackend() {
  vi.spyOn(healthApi, 'check').mockResolvedValue({
    data: { status: 'ok', message: 'ready' },
  } as Awaited<ReturnType<typeof healthApi.check>>)
}

function appRoutes(overrides: Partial<Record<'Search' | 'Chat', RouteRecordRaw['component']>> = {}): RouteRecordRaw[] {
  return [
    { path: '/tasks', name: 'Tasks', component: routeView('任务'), meta: { title: '任务' } },
    { path: '/annotations', name: 'Annotations', component: routeView('标注记录'), meta: { title: '标注记录' } },
    { path: '/search', name: 'Search', component: overrides.Search ?? routeView('知识库'), meta: { title: '知识库' } },
    { path: '/chat', name: 'Chat', component: overrides.Chat ?? routeView('对话'), meta: { title: '对话' } },
    { path: '/tags', name: 'Tags', component: routeView('标签'), meta: { title: '标签' } },
    { path: '/settings', name: 'Settings', component: routeView('设置'), meta: { title: '设置' } },
  ]
}

async function readyRouter(overrides?: Parameters<typeof appRoutes>[0]) {
  const router = createRouter({ history: createMemoryHistory(), routes: appRoutes(overrides) })
  await router.push('/tasks')
  await router.isReady()
  return router
}

function mountApp(router: Router, routeLoadFeedback?: RouteLoadFeedback) {
  return mount(App, {
    attachTo: document.body,
    global: {
      plugins: [createPinia(), router],
      ...(routeLoadFeedback
        ? { provide: { [routeLoadFeedbackKey as symbol]: routeLoadFeedback } }
        : {}),
    },
  })
}

describe('产品外壳导航', () => {
  it('首次打开深链时立即显示页面加载反馈', async () => {
    mockHealthyBackend()
    const knowledgePage = deferred<ReturnType<typeof routeView>>()
    const history = createMemoryHistory()
    history.push('/search')
    const router = createRouter({
      history,
      routes: appRoutes({ Search: () => knowledgePage.promise }),
    })
    const routeLoadFeedback = createRouteLoadFeedback(router)
    const wrapper = mountApp(router, routeLoadFeedback)
    await flushPromises()

    expect(wrapper.get('[data-testid="route-loading"]').text()).toContain('正在加载页面')

    knowledgePage.resolve(routeView('知识库'))
    await router.isReady()
    await flushPromises()
    expect(wrapper.text()).toContain('知识库内容')
  })

  it('用户可从任务页进入知识库且当前页面标题与导航同步更新', async () => {
    mockHealthyBackend()
    const router = await readyRouter()
    const wrapper = mountApp(router)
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
    mockHealthyBackend()
    const knowledgePage = deferred<ReturnType<typeof routeView>>()
    const router = await readyRouter({
      Search: () => knowledgePage.promise,
      Chat: () => Promise.resolve(routeView('对话')),
    })
    const wrapper = mountApp(router)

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
    mockHealthyBackend()
    let attempts = 0
    const router = await readyRouter({
      Chat: () => {
        attempts += 1
        return attempts === 1
          ? Promise.reject(new Error('chunk unavailable'))
          : Promise.resolve(routeView('对话'))
      },
    })
    const wrapper = mountApp(router)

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
    mockHealthyBackend()
    const reloadApplication = vi.fn()
    const router = await readyRouter({ Chat: () => Promise.reject(new Error('stale chunk')) })
    const routeLoadFeedback = createRouteLoadFeedback(router, reloadApplication)
    const wrapper = mountApp(router, routeLoadFeedback)

    await wrapper.findAll('button').find((item) => item.text().includes('对话'))!.trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="retry-route"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('页面加载失败')

    await wrapper.get('[data-testid="reload-application"]').trigger('click')
    expect(reloadApplication).toHaveBeenCalledOnce()
  })
})
