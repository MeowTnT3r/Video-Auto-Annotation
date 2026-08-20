import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import { createRouteLoadFeedback, routeLoadFeedbackKey } from './router/routeLoadFeedback'

const app = createApp(App)
const routeLoadFeedback = createRouteLoadFeedback(router)
app.provide(routeLoadFeedbackKey, routeLoadFeedback)
app.use(createPinia())
app.use(router)
app.mount('#app')
