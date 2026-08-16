import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it, vi } from 'vitest'

import App from './App.vue'
import { healthApi } from '@/api'

const routeView = (title: string) =>
  defineComponent({
    template: `<section><p>${title}内容</p></section>`,
  })

describe('产品外壳导航', () => {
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
      global: { plugins: [createPinia(), router, naive] },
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
})
