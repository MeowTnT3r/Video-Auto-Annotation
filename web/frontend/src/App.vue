<template>
  <n-config-provider :theme="darkTheme" :theme-overrides="themeOverrides" :locale="zhCN" :date-locale="dateZhCN">
    <n-notification-provider>
      <n-message-provider>
        <n-dialog-provider>
          <div class="app-shell" :class="{ 'nav-is-collapsed': navigationCollapsed }">
            <div ref="ambientField" class="ambient-field" aria-hidden="true" />
            <div class="ambient-grain" aria-hidden="true" />

            <aside class="desktop-navigation" aria-label="主导航">
              <div class="brand-lockup">
                <div class="brand-mark" aria-hidden="true">VA</div>
                <div v-show="!navigationCollapsed" class="brand-copy">
                  <strong>视频标注</strong>
                  <span>影像工作台</span>
                </div>
              </div>

              <nav class="navigation-list" aria-label="产品功能">
                <button
                  v-for="item in navigationItems"
                  :key="item.key"
                  type="button"
                  class="navigation-item"
                  :aria-current="activeKey === item.key ? 'page' : undefined"
                  :title="navigationCollapsed ? item.label : undefined"
                  @click="navigateTo(item.routeName)"
                >
                  <n-icon :component="item.icon" aria-hidden="true" />
                  <span v-show="!navigationCollapsed">{{ item.label }}</span>
                </button>
              </nav>

              <button
                type="button"
                class="collapse-control"
                :aria-label="navigationCollapsed ? '展开主导航' : '收起主导航'"
                :aria-expanded="!navigationCollapsed"
                @click="navigationCollapsed = !navigationCollapsed"
              >
                <n-icon :component="navigationCollapsed ? ChevronForwardOutline : ChevronBackOutline" />
                <span v-show="!navigationCollapsed">收起导航</span>
              </button>
            </aside>

            <section class="workspace">
              <header class="workspace-header">
                <button
                  type="button"
                  class="mobile-menu-control"
                  aria-label="打开主导航"
                  :aria-expanded="mobileNavigationOpen"
                  @click="mobileNavigationOpen = true"
                >
                  <n-icon :component="MenuOutline" />
                </button>

                <div class="page-context">
                  <span class="page-section">{{ currentSection }}</span>
                  <h1>{{ currentTitle }}</h1>
                </div>

                <div class="connection-status" :class="`is-${connectionState}`" role="status" aria-live="polite">
                  <n-icon :component="connectionIcon" aria-hidden="true" />
                  <span>{{ connectionLabel }}</span>
                </div>
              </header>

              <main id="main-content" class="workspace-content" tabindex="-1">
                <div
                  v-if="routeLoading"
                  class="route-load-feedback"
                  data-testid="route-loading"
                  role="status"
                  aria-live="polite"
                >
                  <n-spin size="small" aria-hidden="true" />
                  <span>正在加载页面…</span>
                </div>

                <n-alert
                  v-else-if="routeLoadError"
                  class="route-load-feedback"
                  type="error"
                  title="页面加载失败"
                  role="alert"
                >
                  <div class="route-load-error">
                    <span>请检查网络后重试，当前页面仍保持可用。</span>
                    <n-button data-testid="retry-route" size="small" @click="retryNavigation">重试</n-button>
                  </div>
                </n-alert>

                <router-view />
              </main>
            </section>
          </div>

          <n-drawer v-model:show="mobileNavigationOpen" placement="left" :width="304">
            <n-drawer-content title="视频标注" closable>
              <nav class="mobile-navigation-list" aria-label="移动端主导航">
                <button
                  v-for="item in navigationItems"
                  :key="item.key"
                  type="button"
                  class="navigation-item"
                  :aria-current="activeKey === item.key ? 'page' : undefined"
                  @click="navigateTo(item.routeName, true)"
                >
                  <n-icon :component="item.icon" aria-hidden="true" />
                  <span>{{ item.label }}</span>
                </button>
              </nav>
            </n-drawer-content>
          </n-drawer>
        </n-dialog-provider>
      </n-message-provider>
    </n-notification-provider>
  </n-config-provider>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NConfigProvider,
  NDialogProvider,
  NDrawer,
  NDrawerContent,
  NIcon,
  NMessageProvider,
  NNotificationProvider,
  NSpin,
  darkTheme,
  dateZhCN,
  zhCN,
} from 'naive-ui'
import type { Component } from 'vue'
import {
  ChatbubbleEllipsesOutline,
  CheckmarkCircleOutline,
  ChevronBackOutline,
  ChevronForwardOutline,
  CloudOfflineOutline,
  DocumentTextOutline,
  MenuOutline,
  PricetagsOutline,
  SearchOutline,
  SettingsOutline,
  SyncOutline,
  VideocamOutline,
} from '@vicons/ionicons5'

import { healthApi } from '@/api'
import { installThemeTokens, themeOverrides } from '@/theme'

installThemeTokens()

type ConnectionState = 'checking' | 'online' | 'offline'

interface NavigationItem {
  key: string
  label: string
  routeName: string
  icon: Component
}

const navigationItems: NavigationItem[] = [
  { key: 'tasks', label: '任务', routeName: 'Tasks', icon: VideocamOutline },
  { key: 'annotations', label: '标注记录', routeName: 'Annotations', icon: DocumentTextOutline },
  { key: 'search', label: '知识库', routeName: 'Search', icon: SearchOutline },
  { key: 'chat', label: '对话', routeName: 'Chat', icon: ChatbubbleEllipsesOutline },
  { key: 'tags', label: '标签', routeName: 'Tags', icon: PricetagsOutline },
  { key: 'settings', label: '设置', routeName: 'Settings', icon: SettingsOutline },
]

const router = useRouter()
const route = useRoute()
const navigationCollapsed = ref(true)
const mobileNavigationOpen = ref(false)
const connectionState = ref<ConnectionState>('checking')
const ambientField = shallowRef<HTMLElement>()
const routeLoading = ref(false)
const routeLoadError = ref<Error>()
const pendingRoute = ref<string>()
let healthTimer: ReturnType<typeof setInterval> | undefined
let pointerFrame: number | undefined
let removePointerListener: (() => void) | undefined

const removeBeforeGuard = router.beforeEach((to) => {
  pendingRoute.value = to.fullPath
  routeLoadError.value = undefined
  routeLoading.value = true
})
const removeAfterHook = router.afterEach((_to, _from, failure) => {
  routeLoading.value = false
  if (!failure) {
    routeLoadError.value = undefined
    pendingRoute.value = undefined
  }
})
const removeErrorHandler = router.onError((error, to) => {
  routeLoading.value = false
  routeLoadError.value = error
  pendingRoute.value = to.fullPath
})

const activeKey = computed(() => {
  const currentPath = route.path
  return navigationItems.find((item) => currentPath.startsWith(`/${item.key}`))?.key
})

const currentTitle = computed(() => String(route.meta.title ?? '页面未找到'))
const currentSection = computed(() => String(route.meta.section ?? '视频标注工作台'))
const connectionLabel = computed(() => ({
  checking: '正在检查后端',
  online: '后端已连接',
  offline: '后端未连接',
})[connectionState.value])
const connectionIcon = computed(() => ({
  checking: SyncOutline,
  online: CheckmarkCircleOutline,
  offline: CloudOfflineOutline,
})[connectionState.value])

async function checkBackend() {
  try {
    await healthApi.check()
    connectionState.value = 'online'
  } catch {
    connectionState.value = 'offline'
  }
}

function navigateTo(routeName: string, closeDrawer = false) {
  if (closeDrawer) mobileNavigationOpen.value = false
  void router.push({ name: routeName }).catch(() => undefined)
}

function retryNavigation() {
  if (!pendingRoute.value) return
  routeLoadError.value = undefined
  void router.replace(pendingRoute.value).catch(() => undefined)
}

function enableAmbientPointer() {
  const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)')
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
  if (!finePointer.matches || reducedMotion.matches || !ambientField.value) return

  const updatePosition = (event: PointerEvent) => {
    if (pointerFrame !== undefined) cancelAnimationFrame(pointerFrame)
    pointerFrame = requestAnimationFrame(() => {
      const x = ((event.clientX / window.innerWidth) - 0.5) * 28
      const y = ((event.clientY / window.innerHeight) - 0.5) * 28
      ambientField.value?.style.setProperty('--ambient-x', `${x.toFixed(2)}px`)
      ambientField.value?.style.setProperty('--ambient-y', `${y.toFixed(2)}px`)
    })
  }

  window.addEventListener('pointermove', updatePosition, { passive: true })
  removePointerListener = () => window.removeEventListener('pointermove', updatePosition)
}

onMounted(() => {
  void checkBackend()
  healthTimer = setInterval(checkBackend, 30_000)
  enableAmbientPointer()
})

onBeforeUnmount(() => {
  if (healthTimer !== undefined) clearInterval(healthTimer)
  if (pointerFrame !== undefined) cancelAnimationFrame(pointerFrame)
  removePointerListener?.()
  removeBeforeGuard()
  removeAfterHook()
  removeErrorHandler()
})
</script>

<style src="@/styles/tokens.css"></style>
<style src="@/styles/app-shell.css"></style>
