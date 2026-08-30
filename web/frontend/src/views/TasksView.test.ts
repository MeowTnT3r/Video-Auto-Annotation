import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import naive from 'naive-ui'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { tasksApi } from '@/api'
import { accessibilityViolationIds } from '@/test/accessibility'
import type { Task, TaskStatus } from '@/types'
import TasksView from '@/views/TasksView.vue'

function task(id: number, status: TaskStatus): Task {
  const totals = {
    pending: [0, 0, 0],
    processing: [2, 2, 0],
    completed: [4, 4, 0],
    partial: [4, 3, 1],
    failed: [3, 0, 3],
    cancelled: [4, 1, 0],
  }[status]
  return {
    id,
    name: `${status}-任务`,
    status,
    created_at: '2026-08-17T08:00:00Z',
    started_at: status === 'pending' ? null : '2026-08-17T08:01:00Z',
    completed_at: ['processing', 'pending'].includes(status) ? null : '2026-08-17T08:05:00Z',
    total_videos: totals[0],
    processed_videos: totals[1] + totals[2],
    successful_videos: totals[1],
    failed_videos: totals[2],
    current_video: status === 'processing' ? 'camera-02.mp4' : null,
    max_workers: 2,
    progress: totals[0] ? Math.round(((totals[1] + totals[2]) / totals[0]) * 100) : 0,
  }
}

async function mountTasks(tasks: Task[]) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tasks', name: 'Tasks', component: TasksView },
      { path: '/tasks/:id', name: 'TaskDetail', component: { template: '<p>任务详情</p>' } },
    ],
  })
  await router.push('/tasks')
  await router.isReady()
  const wrapper = mount(TasksView, {
    attachTo: document.body,
    global: { plugins: [createPinia(), router, naive] },
  })
  await flushPromises()
  return { wrapper, router }
}

describe('任务列表与创建流程', () => {
  beforeEach(() => {
    vi.spyOn(tasksApi, 'list').mockResolvedValue({
      data: { tasks: [], total: 0 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
  })

  it('六种生命周期状态清楚可读且只展示当前可执行的操作', async () => {
    const tasks = (['pending', 'processing', 'completed', 'partial', 'failed', 'cancelled'] as const)
      .map((status, index) => task(index + 1, status))
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks, total: tasks.length },
    } as Awaited<ReturnType<typeof tasksApi.list>>)

    const { wrapper } = await mountTasks(tasks)

    const expected = [
      ['pending-任务', '等待处理', '开始任务'],
      ['processing-任务', '处理中', '取消任务'],
      ['completed-任务', '处理完成'],
      ['partial-任务', '部分完成', '重试失败视频'],
      ['failed-任务', '处理失败', '重试失败视频'],
      ['cancelled-任务', '已取消'],
    ]
    const rows = wrapper.findAll('[data-testid="task-row"]')
    expect(rows).toHaveLength(6)
    expected.forEach((texts, index) => texts.forEach((text) => expect(rows[index].text()).toContain(text)))
    expect(rows[0].text()).not.toContain('取消任务')
    expect(rows[1].text()).not.toContain('开始任务')
    expect(rows[2].text()).not.toContain('重试失败视频')
    expect(rows[3].text()).not.toContain('开始任务')
    expect(rows[4].text()).not.toContain('取消任务')
  })

  it('本地路径模式在字段旁阻止无效输入并用规范化数据创建任务', async () => {
    const created = { ...task(12, 'pending'), name: '夜间巡检素材' }
    const create = vi.spyOn(tasksApi, 'create').mockResolvedValue({
      data: created,
    } as unknown as Awaited<ReturnType<typeof tasksApi.create>>)
    const { wrapper } = await mountTasks([])

    await wrapper.get('[data-testid="open-create-task"]').trigger('click')
    expect(wrapper.text()).toContain('本地路径由后端读取')
    expect(wrapper.text()).toContain('每行填写一个视频文件路径')

    await wrapper.get('[data-testid="submit-create-task"]').trigger('click')
    expect(wrapper.get('[data-testid="task-name-error"]').text()).toContain('请输入任务名称')
    expect(wrapper.get('[data-testid="local-paths-error"]').text()).toContain('至少填写一个视频文件路径')
    expect(create).not.toHaveBeenCalled()

    await wrapper.get('input[name="task-name"]').setValue('  夜间巡检素材  ')
    await wrapper.get('textarea[name="video-paths"]').setValue(' D:\\videos\\a.mp4\n\nD:\\videos\\b.mov ')
    await wrapper.get('input[name="max-workers"]').setValue('4')
    await wrapper.get('[data-testid="submit-create-task"]').trigger('click')
    await flushPromises()

    expect(create).toHaveBeenCalledWith({
      name: '夜间巡检素材',
      video_paths: ['D:\\videos\\a.mp4', 'D:\\videos\\b.mov'],
      max_workers: 4,
    })
    expect(wrapper.text()).toContain('任务已创建：夜间巡检素材')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.findAll('[data-testid="task-row"]')).toHaveLength(1)
  })

  it('上传模式校验文件后以 FormData 创建任务', async () => {
    const created = { ...task(13, 'pending'), name: '上传素材' }
    const create = vi.spyOn(tasksApi, 'createWithUpload').mockResolvedValue({
      data: created,
    } as unknown as Awaited<ReturnType<typeof tasksApi.createWithUpload>>)
    const { wrapper } = await mountTasks([])

    await wrapper.get('[data-testid="open-create-task"]').trigger('click')
    await wrapper.get('input[name="input-mode"][value="upload"]').setValue()
    expect(wrapper.text()).toContain('文件会复制到后端管理的上传目录')

    await wrapper.get('input[name="task-name"]').setValue('上传素材')
    await wrapper.get('[data-testid="submit-create-task"]').trigger('click')
    expect(wrapper.get('[data-testid="upload-files-error"]').text()).toContain('请选择至少一个视频文件')

    const fileInput = wrapper.get('input[name="video-files"]')
    Object.defineProperty(fileInput.element, 'files', {
      configurable: true,
      value: [new File(['notes'], 'notes.txt', { type: 'text/plain' })],
    })
    await fileInput.trigger('change')
    expect(wrapper.get('[data-testid="upload-files-error"]').text()).toContain('notes.txt 不是支持的视频文件')
    expect(create).not.toHaveBeenCalled()

    const video = new File(['video'], 'camera-01.mp4', { type: 'video/mp4' })
    Object.defineProperty(fileInput.element, 'files', { configurable: true, value: [video] })
    await fileInput.trigger('change')
    await wrapper.get('input[name="max-workers"]').setValue('3')
    await wrapper.get('[data-testid="submit-create-task"]').trigger('click')
    await flushPromises()

    expect(create).toHaveBeenCalledTimes(1)
    const formData = vi.mocked(create).mock.calls[0][0]
    expect(formData.get('name')).toBe('上传素材')
    expect(formData.get('max_workers')).toBe('3')
    expect((formData.get('files') as File).name).toBe('camera-01.mp4')
    expect(wrapper.text()).toContain('任务已创建：上传素材')
  })

  it('服务端路径校验失败映射回路径字段并保留用户输入', async () => {
    vi.spyOn(tasksApi, 'create').mockRejectedValue({
      isAxiosError: true,
      response: {
        data: {
          detail: {
            code: 'outside_allowed_roots',
            message: 'Video file is outside the allowed input roots: D:\\private\\clip.mp4',
          },
        },
      },
    })
    const { wrapper } = await mountTasks([])

    await wrapper.get('[data-testid="open-create-task"]').trigger('click')
    await wrapper.get('input[name="task-name"]').setValue('待修正路径')
    await wrapper.get('textarea[name="video-paths"]').setValue('D:\\private\\clip.mp4')
    await wrapper.get('[data-testid="submit-create-task"]').trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="local-paths-error"]').text()).toContain('outside the allowed input roots')
    expect((wrapper.get('textarea[name="video-paths"]').element as HTMLTextAreaElement).value).toBe('D:\\private\\clip.mp4')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
  })

  it('生命周期操作期间阻止重复提交并在当前任务行反馈结果', async () => {
    let resolveStart!: (value: Awaited<ReturnType<typeof tasksApi.start>>) => void
    const pending = new Promise<Awaited<ReturnType<typeof tasksApi.start>>>((resolve) => { resolveStart = resolve })
    const start = vi.spyOn(tasksApi, 'start').mockReturnValue(pending)
    const pendingTask = task(21, 'pending')
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [pendingTask], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    const { wrapper } = await mountTasks([pendingTask])

    const startButton = wrapper.get('[data-testid="task-row"] button:nth-of-type(2)')
    await startButton.trigger('click')
    await startButton.trigger('click')

    expect(start).toHaveBeenCalledTimes(1)
    expect(wrapper.get('[data-testid="task-row"]').text()).toContain('正在启动')

    resolveStart({ data: { message: 'started', success: true } } as unknown as Awaited<ReturnType<typeof tasksApi.start>>)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-row"]').text()).toContain('任务已开始')
    expect(wrapper.get('[data-testid="task-row"]').text()).toContain('取消任务')
  })

  it('服务端拒绝操作时保留任务与可恢复入口并显示权威原因', async () => {
    const failedTask = task(22, 'failed')
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [failedTask], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    vi.spyOn(tasksApi, 'retry').mockRejectedValue({
      isAxiosError: true,
      response: { data: { detail: '该任务没有可重试的失败视频' } },
    })
    const { wrapper } = await mountTasks([failedTask])

    const retry = wrapper.findAll('button').find((button) => button.text().includes('重试失败视频'))!
    await retry.trigger('click')
    await flushPromises()

    expect(wrapper.get('[data-testid="task-row"]').text()).toContain('该任务没有可重试的失败视频')
    expect(wrapper.get('[data-testid="task-row"]').text()).toContain('重试失败视频')
    expect(wrapper.findAll('[data-testid="task-row"]')).toHaveLength(1)
  })

  it('重试成功后立即把当前行更新为处理中并移除重复重试入口', async () => {
    const failedTask = task(25, 'failed')
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [failedTask], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    vi.spyOn(tasksApi, 'retry').mockResolvedValue({
      data: { message: 'retry started', success: true },
    } as unknown as Awaited<ReturnType<typeof tasksApi.retry>>)
    const { wrapper } = await mountTasks([failedTask])

    await wrapper.findAll('button').find((button) => button.text().includes('重试失败视频'))!.trigger('click')
    await flushPromises()

    const row = wrapper.get('[data-testid="task-row"]')
    expect(row.text()).toContain('处理中')
    expect(row.text()).not.toContain('重试失败视频')
  })

  it('删除确认说明任务对象与关联数据后果并在成功后移除任务', async () => {
    const completed = { ...task(23, 'completed'), name: '已归档素材' }
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [completed], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    const remove = vi.spyOn(tasksApi, 'delete').mockResolvedValue({
      data: { message: 'deleted', success: true },
    } as unknown as Awaited<ReturnType<typeof tasksApi.delete>>)
    const { wrapper } = await mountTasks([completed])

    await wrapper.get('button[aria-label="删除任务 已归档素材"]').trigger('click')
    const dialog = wrapper.get('[role="alertdialog"]')
    expect(dialog.text()).toContain('确认删除任务“已归档素材”')
    expect(dialog.text()).toContain('关联标注记录、关键帧和知识库内容也会被移除')

    await wrapper.get('[data-testid="confirm-delete-task"]').trigger('click')
    await flushPromises()

    expect(remove).toHaveBeenCalledWith(23)
    expect(wrapper.findAll('[data-testid="task-row"]')).toHaveLength(0)
    expect(wrapper.text()).toContain('任务已删除：已归档素材')
  })

  it('任务使用语义行且内容、状态和操作保持在同一任务分组内', async () => {
    const compactTask = task(24, 'processing')
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [compactTask], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    const { wrapper } = await mountTasks([compactTask])

    expect(wrapper.find('table').exists()).toBe(false)
    const row = wrapper.get('[aria-labelledby="task-name-24"]')
    expect(row.get('#task-name-24').text()).toBe('processing-任务')
    expect(row.text()).toContain('处理中')
    expect(row.get('[aria-label="processing-任务 的任务操作"]').text()).toContain('取消任务')
    expect(row.text()).toContain('正在处理 camera-02.mp4')
    expect(row.text()).toContain('2 / 2')
    wrapper.unmount()
  })

  it('取消请求发送后列表保持真实处理中状态并进入等待停止，不乐观置为已取消', async () => {
    let resolveCancel!: (value: Awaited<ReturnType<typeof tasksApi.cancel>>) => void
    const pending = new Promise<Awaited<ReturnType<typeof tasksApi.cancel>>>((resolve) => { resolveCancel = resolve })
    const cancel = vi.spyOn(tasksApi, 'cancel').mockReturnValue(pending)
    const processingTask = task(31, 'processing')
    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [processingTask], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    const { wrapper } = await mountTasks([processingTask])

    const cancelButton = wrapper.findAll('button').find((button) => button.text().includes('取消任务'))!
    await cancelButton.trigger('click')
    await cancelButton.trigger('click')
    expect(cancel).toHaveBeenCalledTimes(1)

    resolveCancel({ data: { message: 'cancellation requested', success: true } } as unknown as Awaited<ReturnType<typeof tasksApi.cancel>>)
    await flushPromises()

    const row = wrapper.get('[data-testid="task-row"]')
    expect(row.text()).toContain('处理中')
    expect(row.text()).not.toContain('已取消')
    expect(row.text()).toContain('等待任务停止…')
    expect(row.text()).toContain('取消请求已发送')
    const waitingButton = wrapper.findAll('button').find((button) => button.text().includes('等待任务停止'))!
    expect(waitingButton.attributes('disabled')).toBeDefined()

    vi.mocked(tasksApi.list).mockResolvedValue({
      data: { tasks: [task(31, 'cancelled')], total: 1 },
    } as unknown as Awaited<ReturnType<typeof tasksApi.list>>)
    await wrapper.findAll('button').find((button) => button.text().includes('刷新列表'))!.trigger('click')
    await flushPromises()

    const refreshedRow = wrapper.get('[data-testid="task-row"]')
    expect(refreshedRow.text()).toContain('已取消')
    expect(refreshedRow.text()).not.toContain('等待任务停止')
  })

  it('任务页没有明显的自动可访问性违规', async () => {
    const { wrapper } = await mountTasks([])
    expect(await accessibilityViolationIds(wrapper.element)).toEqual([])
  })
})
