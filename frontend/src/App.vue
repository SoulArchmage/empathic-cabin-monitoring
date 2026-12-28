<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'

import { playSpeak, stopSpeaking, unlockAudio } from './audio'
import { audioBlocked, audioPlaying, muted, monitor, speakSignal } from './state'
import { useMonitorSocket } from './composables/useMonitorSocket'
import type { ProviderStatus } from './types/contract'

const route = useRoute()
useMonitorSocket()

// 播报统一在根组件消费，保证全局只有一条语音输出，避免多组件重复发声
watch(speakSignal, (item) => playSpeak(item))
watch(muted, (value) => {
  if (value) stopSpeaking()
})

/**
 * 浏览器自动播放策略：页面没有用户手势时，WS 推送触发的 audio.play() 会被拒绝。
 * 首次点击/按键时解锁音频元素，并自动补播刚才被拦截的内容。
 */
function onFirstGesture(): void {
  unlockAudio()
}

function toggleAudio(): void {
  if (!muted.value && audioBlocked.value) {
    // unlockAudio 成功后会自己补播被拦截的那条，这里不再重复调用 retryPending
    unlockAudio()
    return
  }
  muted.value = !muted.value
}

const audioHint = computed(() => {
  if (muted.value) return '语音已静音'
  if (audioBlocked.value) return '点击启用语音'
  return audioPlaying.value ? '正在播报' : '语音已就绪'
})

const providerList = computed(() =>
  Object.entries(monitor.providers).map(([key, value]) => ({ key, ...value }))
)

/** 顶栏悬浮提示：把"配置就绪"和"最近一次真实调用"分开说清楚 */
function providerTitle(p: ProviderStatus): string {
  const base = `${p.name}（${p.mode}）`
  if (!p.ready) return `${base} 未就绪：缺少 Key 或配置`
  if (!p.last_at) return `${base} · 本次启动尚未调用`
  const at = new Date(p.last_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })
  const state = p.last_ok ? '最近调用成功' : '最近调用失败'
  return `${base} · ${state} ${at}${p.last_detail ? ` · ${p.last_detail}` : ''}`
}

const clock = ref(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
const timer = window.setInterval(() => {
  clock.value = new Date().toLocaleTimeString('zh-CN', { hour12: false })
}, 1000)
onMounted(() => {
  // 提前加载语音列表，避免首次播报时 voices 为空、回退到系统默认（可能是粤语）音色
  if ('speechSynthesis' in window) window.speechSynthesis.getVoices()
  window.addEventListener('pointerdown', onFirstGesture, { once: true, passive: true })
  window.addEventListener('keydown', onFirstGesture, { once: true })
})
onUnmounted(() => {
  window.clearInterval(timer)
  window.removeEventListener('pointerdown', onFirstGesture)
  window.removeEventListener('keydown', onFirstGesture)
})
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <div class="brand">
        <span class="logo">◉</span>
        <div>
          <div class="title">智能疏导仓 · 共情语音交互与状态监测系统</div>
          <div class="subtitle muted mono">
            会话 {{ monitor.sessionId || '—' }} · 模拟 {{ monitor.scenario }}
          </div>
        </div>
      </div>

      <nav class="nav">
        <RouterLink to="/" :class="{ active: route.name === 'dashboard' }">实时大屏</RouterLink>
        <RouterLink to="/history" :class="{ active: route.name === 'history' }">历史日志</RouterLink>
      </nav>

      <div class="status">
        <span class="badge" :class="monitor.connected ? 'is-real' : 'is-off'">
          <i class="dot" />{{ monitor.connected ? '通道已连接' : '连接中断' }}
        </span>
        <span class="badge mono">{{ monitor.serverFrameRate }} 窗口/s</span>
        <span class="badge mono">在线 {{ monitor.activeClients }}</span>
        <span
          v-for="p in providerList"
          :key="p.key"
          class="badge"
          :class="
            p.ready
              ? p.last_ok === false
                ? 'is-off'
                : p.mode === 'real'
                  ? 'is-real'
                  : 'is-mock'
              : 'is-off'
          "
          :title="providerTitle(p)"
        >
          {{ p.key.toUpperCase() }}·{{ p.name }}
        </span>
        <button
          class="btn"
          :class="{ 'is-active': muted, 'is-off': audioBlocked && !muted }"
          :title="
            audioBlocked && !muted
              ? '浏览器拦截了自动播放：点击此按钮或页面任意处启用语音'
              : '语音播报开关'
          "
          @click="toggleAudio"
        >
          {{ audioHint }}
        </button>
        <span class="badge mono">{{ clock }}</span>
      </div>
    </header>

    <main class="content">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.shell {
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow: hidden;
}

.topbar {
  display: flex;
  align-items: center;
  gap: 20px;
  flex-wrap: wrap;
  padding: 12px 20px;
  border-bottom: 1px solid var(--border);
  background: rgba(8, 13, 25, 0.72);
  backdrop-filter: blur(10px);
  position: sticky;
  top: 0;
  z-index: 10;
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
}

.logo {
  font-size: 22px;
  color: var(--accent);
  text-shadow: 0 0 14px rgba(76, 201, 240, 0.7);
}

.title {
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.subtitle {
  font-size: 12px;
  margin-top: 2px;
}

.nav {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

.nav a {
  padding: 6px 14px;
  border-radius: 9px;
  border: 1px solid transparent;
  color: var(--muted);
  font-size: 13px;
}

.nav a.active {
  color: var(--accent);
  border-color: rgba(76, 201, 240, 0.4);
  background: rgba(76, 201, 240, 0.1);
}

.status {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 20px 16px;
}
</style>
