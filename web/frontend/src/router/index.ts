import { createRouter, createWebHistory } from 'vue-router'

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior(to) {
    return to.hash ? { el: to.hash, top: 24 } : { top: 0 }
  },
  routes: [
    {
      path: '/',
      redirect: '/tasks',
    },
    {
      path: '/tasks',
      name: 'Tasks',
      component: () => import('@/views/TasksView.vue'),
      meta: { title: '任务', section: '处理流程' },
    },
    {
      path: '/tasks/:id',
      name: 'TaskDetail',
      component: () => import('@/views/TaskDetailView.vue'),
      props: true,
      meta: { title: '任务详情', section: '处理流程' },
    },
    {
      path: '/annotations',
      name: 'Annotations',
      component: () => import('@/views/AnnotationsView.vue'),
      meta: { title: '标注记录', section: '内容复核' },
    },
    {
      path: '/annotations/:id',
      name: 'AnnotationDetail',
      component: () => import('@/views/AnnotationDetailView.vue'),
      props: true,
      meta: { title: '标注记录详情', section: '内容复核' },
    },
    {
      path: '/search',
      name: 'Search',
      component: () => import('@/views/SearchView.vue'),
      meta: { title: '知识库', section: '素材发现' },
    },
    {
      path: '/chat',
      name: 'Chat',
      component: () => import('@/views/FoundationPlaceholderView.vue'),
      meta: { title: '对话', section: 'Agent 工作区', capability: 'chat' },
    },
    {
      path: '/tags',
      name: 'Tags',
      component: () => import('@/views/TagsView.vue'),
      meta: { title: '标签', section: '内容组织' },
    },
    {
      path: '/settings',
      name: 'Settings',
      component: () => import('@/views/SettingsView.vue'),
      meta: { title: '设置', section: '系统配置' },
    },
    {
      path: '/:pathMatch(.*)*',
      name: 'NotFound',
      component: () => import('@/views/NotFoundView.vue'),
      meta: { title: '页面未找到', section: '视频标注工作台' },
    },
  ],
})

export default router
