import { DOMWrapper, flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { defineComponent } from 'vue'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { tagsApi } from '@/api'
import { useTagStore } from '@/stores/tag'
import { accessibilityViolationIds } from '@/test/accessibility'
import type { Tag } from '@/types'
import TagsView from '@/views/TagsView.vue'

const systemTag: Tag = {
  id: 1,
  name: '异常视频',
  value: 'abnormal_video',
  description: '视频文件异常',
  is_system: true,
  is_active: true,
  created_at: '2026-08-10T08:00:00Z',
  updated_at: '2026-08-16T08:00:00Z',
}

const activeTag: Tag = {
  id: 2,
  name: '夜间车流',
  value: 'night_traffic',
  description: '夜间道路上的车辆活动',
  is_system: false,
  is_active: true,
  created_at: '2026-08-11T08:00:00Z',
  updated_at: '2026-08-16T09:00:00Z',
}

const inactiveTag: Tag = {
  id: 3,
  name: '旧版活动',
  value: 'legacy_activity',
  description: null,
  is_system: false,
  is_active: false,
  created_at: '2026-08-12T08:00:00Z',
  updated_at: '2026-08-16T10:00:00Z',
}

async function mountTags(waitForLoad = true) {
  const pinia = createPinia()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tags', name: 'Tags', component: TagsView },
      { path: '/tasks', name: 'Tasks', component: { template: '<main>任务页</main>' } },
    ],
  })
  await router.push('/tags')
  await router.isReady()

  const host = defineComponent({
    components: { RouterView },
    template: '<n-message-provider><router-view /></n-message-provider>',
  })
  const wrapper = mount(host, {
    attachTo: document.body,
    global: { plugins: [pinia, router, naive] },
  })
  if (waitForLoad) await flushPromises()
  return { wrapper, body: new DOMWrapper(document.body), pinia, router }
}

describe('标签维护路由流程', () => {
  beforeEach(() => {
    vi.spyOn(tagsApi, 'list').mockResolvedValue({
      data: { tags: [systemTag, activeTag, inactiveTag], total: 3 },
    } as Awaited<ReturnType<typeof tagsApi.list>>)
  })

  it('加载期间显示与标签行同构的占位内容', async () => {
    vi.mocked(tagsApi.list).mockReturnValue(new Promise(() => {}))

    const { wrapper } = await mountTags(false)
    await wrapper.vm.$nextTick()

    expect(wrapper.get('[aria-label="正在加载标签"]').findAll('[aria-hidden="true"]')).toHaveLength(3)
  })

  it('没有标签时说明下一步并提供同一创建入口', async () => {
    vi.mocked(tagsApi.list).mockResolvedValue({
      data: { tags: [], total: 0 },
    } as unknown as Awaited<ReturnType<typeof tagsApi.list>>)

    const { wrapper } = await mountTags()

    expect(wrapper.text()).toContain('还没有标签')
    expect(wrapper.text()).toContain('创建后可在任务中使用')
    expect(wrapper.get('button[aria-label="创建第一个标签"]').text()).toContain('创建标签')
  })

  it('用户可区分启用、停用和受保护的系统标签', async () => {
    const { wrapper } = await mountTags()

    expect(wrapper.get('[aria-label="异常视频标签信息"]').text()).toContain('系统标签')
    expect(wrapper.get('[aria-label="异常视频标签信息"]').text()).toContain('启用中')
    expect(wrapper.get('[aria-label="夜间车流标签信息"]').text()).toContain('启用中')
    expect(wrapper.get('[aria-label="旧版活动标签信息"]').text()).toContain('已停用')
    expect(wrapper.find('button[aria-label="停用系统标签 异常视频"]').exists()).toBe(false)
    expect(wrapper.find('button[aria-label="删除系统标签 异常视频"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('系统标签不能停用或删除')
  })

  it('默认只请求启用标签并可切换查看停用标签', async () => {
    vi.mocked(tagsApi.list)
      .mockResolvedValueOnce({
        data: { tags: [systemTag, activeTag], total: 2 },
      } as Awaited<ReturnType<typeof tagsApi.list>>)
      .mockResolvedValueOnce({
        data: { tags: [systemTag, activeTag, inactiveTag], total: 3 },
      } as Awaited<ReturnType<typeof tagsApi.list>>)
    const { wrapper } = await mountTags()

    expect(tagsApi.list).toHaveBeenCalledWith(true)
    expect(wrapper.find('[aria-label="旧版活动标签信息"]').exists()).toBe(false)

    await wrapper.get('[role="switch"][aria-label="显示停用标签"]').trigger('click')
    await flushPromises()

    expect(tagsApi.list).toHaveBeenLastCalledWith(false)
    expect(wrapper.get('[aria-label="旧版活动标签信息"]').text()).toContain('已停用')
  })

  it('加载失败保留在页面上下文中并可重试恢复标签列表', async () => {
    vi.mocked(tagsApi.list)
      .mockRejectedValueOnce(new Error('network unavailable'))
      .mockResolvedValueOnce({
        data: { tags: [activeTag], total: 1 },
      } as Awaited<ReturnType<typeof tagsApi.list>>)

    const { wrapper } = await mountTags()

    expect(wrapper.get('[role="alert"]').text()).toContain('标签加载失败，请检查后端连接后重试。')
    await wrapper.get('button[aria-label="重新加载标签"]').trigger('click')
    await flushPromises()

    expect(tagsApi.list).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[aria-label="夜间车流标签信息"]').text()).toContain('夜间车流')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it('用户通过带帮助文本的表单创建标签且完成后焦点回到入口', async () => {
    const createdTag: Tag = {
      ...activeTag,
      id: 4,
      name: '雨天道路',
      value: 'rainy_road',
      description: '雨天道路与车辆活动',
    }
    const create = vi.spyOn(tagsApi, 'create').mockResolvedValue({
      data: createdTag,
    } as Awaited<ReturnType<typeof tagsApi.create>>)
    const { wrapper, body } = await mountTags()
    const createEntry = wrapper.get('button[aria-label="创建标签"]')

    ;(createEntry.element as HTMLElement).focus()
    await createEntry.trigger('click')

    expect(body.get('[role="dialog"]').text()).toContain('标签取值创建后不可修改')
    await body.get('input[name="tag-name"]').setValue('雨天道路')
    await body.get('input[name="tag-value"]').setValue('rainy_road')
    await body.get('textarea[name="tag-description"]').setValue('雨天道路与车辆活动')
    await body.get('button[data-testid="submit-tag"]').trigger('click')
    await flushPromises()

    expect(create).toHaveBeenCalledWith({
      name: '雨天道路',
      value: 'rainy_road',
      description: '雨天道路与车辆活动',
    })
    expect(wrapper.get('[aria-label="雨天道路标签信息"]').text()).toContain('rainy_road')
    expect(document.activeElement).toBe(createEntry.element)
  })

  it('用户编辑标签时保留不可变取值并以服务端响应更新当前行', async () => {
    const update = vi.spyOn(tagsApi, 'update').mockResolvedValue({
      data: {
        ...activeTag,
        name: '夜间道路',
        description: '夜间道路场景',
      },
    } as Awaited<ReturnType<typeof tagsApi.update>>)
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="编辑标签 夜间车流"]').trigger('click')

    const dialog = body.get('[role="dialog"]')
    expect(dialog.text()).toContain('night_traffic')
    expect(dialog.find('input[name="tag-value"]').exists()).toBe(false)
    await dialog.get('input[name="tag-name"]').setValue('夜间道路')
    await dialog.get('textarea[name="tag-description"]').setValue('夜间道路场景')
    await dialog.get('button[data-testid="submit-tag"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(2, {
      name: '夜间道路',
      description: '夜间道路场景',
    })
    expect(wrapper.get('[aria-label="夜间道路标签信息"]').text()).toContain('夜间道路场景')
  })

  it('用户清空已有描述时显式提交清空值并以服务端响应替换当前行', async () => {
    const update = vi.spyOn(tagsApi, 'update').mockResolvedValue({
      data: {
        ...activeTag,
        description: null,
      },
    } as Awaited<ReturnType<typeof tagsApi.update>>)
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="编辑标签 夜间车流"]').trigger('click')
    const dialog = body.get('[role="dialog"]')
    const description = dialog.get('textarea[name="tag-description"]')
    expect((description.element as HTMLTextAreaElement).value).toBe('夜间道路上的车辆活动')

    await description.setValue('')
    await dialog.get('button[data-testid="submit-tag"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(2, {
      name: '夜间车流',
      description: null,
    })
    const row = wrapper.get('[aria-label="夜间车流标签信息"]')
    expect(row.text()).toContain('未填写描述')
    expect(row.text()).not.toContain('夜间道路上的车辆活动')
  })

  it('用户没有修改描述时更新请求不会覆盖已有描述', async () => {
    const update = vi.spyOn(tagsApi, 'update').mockResolvedValue({
      data: {
        ...activeTag,
        name: '夜间道路',
      },
    } as Awaited<ReturnType<typeof tagsApi.update>>)
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="编辑标签 夜间车流"]').trigger('click')
    const dialog = body.get('[role="dialog"]')
    await dialog.get('input[name="tag-name"]').setValue('夜间道路')
    await dialog.get('button[data-testid="submit-tag"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(2, { name: '夜间道路' })
    expect(wrapper.get('[aria-label="夜间道路标签信息"]').text()).toContain('夜间道路上的车辆活动')
  })

  it('服务端拒绝创建时在表单内解释原因、保留输入且阻止重复提交', async () => {
    let rejectCreate!: (reason?: unknown) => void
    const pending = new Promise<Awaited<ReturnType<typeof tagsApi.create>>>((_, reject) => {
      rejectCreate = reject
    })
    const create = vi.spyOn(tagsApi, 'create').mockReturnValue(pending)
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="创建标签"]').trigger('click')
    const dialog = body.get('[role="dialog"]')
    await dialog.get('input[name="tag-name"]').setValue('夜间车流')
    await dialog.get('input[name="tag-value"]').setValue('night_traffic')
    const submit = dialog.get('button[data-testid="submit-tag"]')
    await submit.trigger('click')
    await submit.trigger('click')

    expect(create).toHaveBeenCalledTimes(1)
    expect(submit.attributes('disabled')).toBeDefined()

    rejectCreate({ response: { data: { detail: 'Tag with name or value already exists' } } })
    await flushPromises()

    expect(dialog.get('[role="alert"]').text()).toContain('标签名称或取值已存在，请修改后重试。')
    expect((dialog.get('input[name="tag-name"]').element as HTMLInputElement).value).toBe('夜间车流')
    expect(dialog.get('button[data-testid="submit-tag"]').attributes('disabled')).toBeUndefined()
  })

  it('服务端字段校验失败时把原因放在对应输入附近', async () => {
    vi.spyOn(tagsApi, 'create').mockRejectedValue({
      response: {
        data: {
          detail: [
            {
              loc: ['body', 'name'],
              msg: 'String should have at most 100 characters',
              type: 'string_too_long',
            },
          ],
        },
      },
    })
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="创建标签"]').trigger('click')
    const dialog = body.get('[role="dialog"]')
    await dialog.get('input[name="tag-name"]').setValue('夜间车流')
    await dialog.get('input[name="tag-value"]').setValue('night_traffic')
    await dialog.get('button[data-testid="submit-tag"]').trigger('click')
    await flushPromises()

    const fieldError = dialog.get('[data-testid="tag-name-server-error"]')
    expect(fieldError.text()).toContain('标签名称')
    expect(dialog.get('input[name="tag-name"]').attributes('aria-describedby')).toContain(fieldError.attributes('id'))
  })

  it('离开路由后迟到的列表响应不会覆盖标签状态', async () => {
    let resolveList!: (value: Awaited<ReturnType<typeof tagsApi.list>>) => void
    vi.mocked(tagsApi.list).mockReturnValue(new Promise((resolve) => {
      resolveList = resolve
    }))
    const { pinia, router } = await mountTags(false)
    const tagStore = useTagStore(pinia)

    await router.push('/tasks')
    resolveList({
      data: { tags: [activeTag], total: 1 },
    } as Awaited<ReturnType<typeof tagsApi.list>>)
    await flushPromises()

    expect(tagStore.tags).toEqual([])
    expect(tagStore.loading).toBe(false)
  })

  it('启停操作完成后以服务端返回的权威状态更新所属标签', async () => {
    const update = vi.spyOn(tagsApi, 'update').mockResolvedValue({
      data: { ...activeTag, is_active: false },
    } as Awaited<ReturnType<typeof tagsApi.update>>)
    const { wrapper } = await mountTags()

    await wrapper.get('button[aria-label="停用标签 夜间车流"]').trigger('click')
    await flushPromises()

    expect(update).toHaveBeenCalledWith(2, { is_active: false })
    const row = wrapper.get('[aria-label="夜间车流标签信息"]')
    expect(row.text()).toContain('已停用')
    expect(row.get('[role="status"]').text()).toContain('标签已停用')
  })

  it('启停失败时保留原状态并在所属标签内解释失败', async () => {
    vi.spyOn(tagsApi, 'update').mockRejectedValue(new Error('network unavailable'))
    const { wrapper } = await mountTags()

    await wrapper.get('button[aria-label="停用标签 夜间车流"]').trigger('click')
    await flushPromises()

    const row = wrapper.get('[aria-label="夜间车流标签信息"]')
    expect(row.text()).toContain('启用中')
    expect(row.get('[role="alert"]').text()).toContain('标签状态更新失败，原状态已保留。')
    expect(row.get('button[aria-label="停用标签 夜间车流"]').attributes('disabled')).toBeUndefined()
  })

  it('启停失败时展示 FastAPI 结构化 detail 的权威原因', async () => {
    vi.spyOn(tagsApi, 'update').mockRejectedValue({
      response: {
        data: {
          detail: {
            message: '系统标签由内置规则保护，不能停用。',
            code: 'system_tag_protected',
          },
        },
      },
    })
    const { wrapper } = await mountTags()

    await wrapper.get('button[aria-label="停用标签 夜间车流"]').trigger('click')
    await flushPromises()

    const row = wrapper.get('[aria-label="夜间车流标签信息"]')
    expect(row.get('[role="alert"]').text()).toContain('系统标签由内置规则保护，不能停用。')
  })

  it('删除前说明标签对象和实际影响，确认后移除标签并回收焦点', async () => {
    const remove = vi.spyOn(tagsApi, 'delete').mockResolvedValue({
      data: { success: true, message: 'deleted' },
    } as Awaited<ReturnType<typeof tagsApi.delete>>)
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="删除标签 夜间车流"]').trigger('click')

    const dialog = body.get('[role="dialog"]')
    expect(dialog.text()).toContain('删除标签「夜间车流」')
    expect(dialog.text()).toContain('既有标注记录中的标签取值不会自动移除')
    await dialog.get('button[data-testid="confirm-delete-tag"]').trigger('click')
    await flushPromises()

    expect(remove).toHaveBeenCalledWith(2)
    expect(wrapper.find('[aria-label="夜间车流标签信息"]').exists()).toBe(false)
    expect(wrapper.get('[role="status"]').text()).toContain('标签「夜间车流」已删除')
    expect(document.activeElement).toBe(wrapper.get('#tag-list-heading').element)
  })

  it('删除失败时保留标签与确认上下文并允许重试', async () => {
    vi.spyOn(tagsApi, 'delete').mockRejectedValue(new Error('network unavailable'))
    const { wrapper, body } = await mountTags()

    await wrapper.get('button[aria-label="删除标签 夜间车流"]').trigger('click')
    const dialog = body.get('[role="dialog"]')
    await dialog.get('button[data-testid="confirm-delete-tag"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[aria-label="夜间车流标签信息"]').text()).toContain('夜间车流')
    expect(dialog.get('[role="alert"]').text()).toContain('删除标签失败，请稍后重试。')
    expect(dialog.get('button[data-testid="confirm-delete-tag"]').attributes('disabled')).toBeUndefined()
  })

  it('标签页没有明显的自动可访问性违规', async () => {
    const { wrapper } = await mountTags()
    expect(await accessibilityViolationIds(wrapper.element)).toEqual([])
  })
})
