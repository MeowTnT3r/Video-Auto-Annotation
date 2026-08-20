import { ref, type InjectionKey, type Ref } from 'vue'
import type { Router } from 'vue-router'

export interface RouteLoadFeedback {
  routeLoading: Ref<boolean>
  routeLoadError: Ref<Error | undefined>
  retryNavigation: () => void
  reloadApplication: () => void
  dispose: () => void
}

export const routeLoadFeedbackKey: InjectionKey<RouteLoadFeedback> = Symbol('route-load-feedback')

export function createRouteLoadFeedback(
  router: Router,
  reloadApplication: () => void = () => window.location.reload(),
): RouteLoadFeedback {
  const routeLoading = ref(false)
  const routeLoadError = ref<Error>()
  const pendingRoute = ref<string>()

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

  return {
    routeLoading,
    routeLoadError,
    retryNavigation: () => {
      if (!pendingRoute.value) return
      routeLoadError.value = undefined
      void router.replace(pendingRoute.value).catch(() => undefined)
    },
    reloadApplication,
    dispose: () => {
      removeBeforeGuard()
      removeAfterHook()
      removeErrorHandler()
    },
  }
}
