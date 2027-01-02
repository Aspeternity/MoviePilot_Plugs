<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { isValidAbsoluteDir, listLocalDirectories, normalizePath } from './client'

const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, default: '选择目录' },
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
  initialPath: { type: String, default: '/' },
  selected: { type: Array, default: () => [] },
})
const emit = defineEmits(['close', 'select'])

const current = ref('/')
const items = ref([])
const filter = ref('')
const loading = ref(false)
const error = ref('')
let requestAbort = null

const breadcrumbs = computed(() => {
  const path = current.value || '/'
  if (path === '/') return [{ label: '/', path: '/' }]
  const isWin = /^[A-Za-z]:\//.test(path)
  const parts = path.split('/').filter(Boolean)
  const crumbs = isWin ? [] : [{ label: '/', path: '/' }]
  let acc = ''
  for (let i = 0; i < parts.length; i++) {
    acc = isWin && i === 0 ? parts[i] + '/' : (acc === '/' ? '/' + parts[i] : acc.replace(/\/+$/, '') + '/' + parts[i])
    crumbs.push({ label: parts[i], path: acc })
  }
  return crumbs
})

const parentPath = computed(() => {
  if (breadcrumbs.value.length <= 1) return ''
  return breadcrumbs.value[breadcrumbs.value.length - 2].path
})

const filtered = computed(() => {
  const q = filter.value.trim().toLowerCase()
  return q ? items.value.filter(i => i.name.toLowerCase().includes(q)) : items.value
})

const canChooseCurrent = computed(() => isValidAbsoluteDir(current.value) && !props.selected.includes(current.value))
const currentAlreadyAdded = computed(() => props.selected.includes(current.value))

async function load(target) {
  requestAbort?.abort()
  requestAbort = new AbortController()
  const path = normalizePath(target) || '/'
  current.value = path
  filter.value = ''
  error.value = ''
  loading.value = true
  try {
    items.value = await listLocalDirectories(props, path, requestAbort.signal)
  } catch (err) {
    if (requestAbort.signal.aborted) return
    items.value = []
    error.value = err?.message || '无法读取目录内容，请确认权限或直接输入路径。'
  } finally {
    if (!requestAbort?.signal.aborted) loading.value = false
  }
}

function choose(path) {
  const clean = normalizePath(path)
  if (!isValidAbsoluteDir(clean)) return
  emit('select', clean)
  emit('close')
}

function onKeydown(event) {
  if (event.key === 'Escape' && props.open) emit('close')
}

watch(() => props.open, active => {
  if (active) {
    window.addEventListener('keydown', onKeydown)
    load(props.initialPath || '/')
  } else {
    window.removeEventListener('keydown', onKeydown)
    requestAbort?.abort()
  }
}, { immediate: true })

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  requestAbort?.abort()
})
</script>

<template>
  <div v-if="open" class="sa-modal-mask" role="dialog" aria-modal="true" :aria-label="title" @click.self="emit('close')">
    <div class="sa-modal">
      <header class="sa-modal-head">
        <h3>{{ title }}</h3>
        <button type="button" class="sa-plain sa-close" aria-label="关闭目录选择" @click="emit('close')">
          <Icon name="close" :size="19" />
        </button>
      </header>

      <div class="sa-crumbs-bar">
        <div class="sa-crumbs" role="navigation" aria-label="当前路径">
          <template v-for="(crumb, idx) in breadcrumbs" :key="crumb.path">
            <span v-if="idx > 0" class="sa-crumb-sep">/</span>
            <button
              type="button"
              class="sa-crumb"
              :aria-current="idx === breadcrumbs.length - 1 ? 'location' : undefined"
              @click="load(crumb.path)"
            >{{ crumb.label }}</button>
          </template>
        </div>
        <div class="sa-crumbs-actions">
          <button type="button" class="sa-plain" :disabled="!parentPath || loading" title="上一级" @click="load(parentPath)">
            <Icon name="up" :size="15" />上一级
          </button>
          <button type="button" class="sa-plain" :disabled="loading" title="刷新" @click="load(current)">
            <Icon name="refresh" :size="15" />
          </button>
        </div>
      </div>

      <div class="sa-modal-search">
        <Icon name="search" :size="15" />
        <input v-model.trim="filter" type="search" aria-label="筛选当前层子目录" placeholder="筛选当前目录内的文件夹…" />
      </div>

      <div class="sa-dir-list">
        <div v-if="loading" class="sa-empty" role="status">正在读取容器内目录…</div>
        <div v-else-if="error" class="sa-modal-err">
          <p class="sa-warn" role="alert">{{ error }}</p>
          <div class="sa-modal-err-actions">
            <button type="button" @click="load(current)">重试</button>
            <button v-if="current !== '/'" type="button" @click="load('/')">返回根目录</button>
          </div>
        </div>
        <div v-else-if="!filtered.length" class="sa-empty">
          {{ items.length ? '没有匹配该关键字的子目录' : '此目录下没有子目录' }}
        </div>
        <div v-else v-for="dir in filtered" :key="dir.path" class="sa-dir-row">
          <button type="button" class="sa-dir-enter" @click="load(dir.path)">
            <Icon name="folder" :size="16" />
            <span class="sa-dir-name">{{ dir.name }}</span>
            <Icon name="right" :size="15" class="sa-dir-arrow" />
          </button>
          <span v-if="selected.includes(dir.path)" class="sa-dir-picked">已添加</span>
          <button v-else type="button" class="sa-dir-pick" @click="choose(dir.path)">添加</button>
        </div>
      </div>

      <footer class="sa-modal-foot">
        <div class="sa-modal-current">
          <code :title="current">{{ current }}</code>
          <small v-if="!isValidAbsoluteDir(current)">不能选择根目录，请进入具体子目录</small>
          <small v-else-if="currentAlreadyAdded">该目录已在列表中</small>
        </div>
        <div class="sa-modal-btns">
          <button type="button" @click="emit('close')">取消</button>
          <button type="button" class="sa-primary" :disabled="!canChooseCurrent" @click="choose(current)">添加此目录</button>
        </div>
      </footer>
    </div>
  </div>
</template>
