<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import DirBrowser from './DirBrowser.vue'
import Icon from './Icon.vue'
import Panel from './Panel.vue'
import PathList from './PathList.vue'
import {
  normalizePath,
  parsePaths,
  pathsConflict,
  request,
  savePluginConfig,
  validateDirectorySets,
} from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
  initialConfig: { type: Object, default: () => ({}) },
})
defineOptions({ inheritAttrs: false })
const emit = defineEmits(['layout', 'close', 'save', 'switch'])

const config = reactive({
  enabled: false,
  notify: false,
  cron: '0 4 * * *',
  roots: '',
  libraries: '',
  marker: '',
  hours: 24,
  weak: false,
  scopes: {},
  excluded: [],
})
const rootsList = ref([])
const librariesList = ref([])
const excluded = ref([])
const scopedKeys = reactive({})

const tabs = [
  { label: '目录设置', icon: 'folder' },
  { label: '下载器范围', icon: 'server' },
  { label: '巡检计划', icon: 'time' },
]
const hourPresets = [12, 24, 48, 72]
const cronPresets = [
  { label: '每天 04:00', value: '0 4 * * *' },
  { label: '每天 03:00', value: '0 3 * * *' },
  { label: '每 12 小时', value: '0 */12 * * *' },
  { label: '每周日 04:00', value: '0 4 * * 6' },
]
const tab = ref(0)
const ready = ref(false)
const saving = ref(false)
const saved = ref(false)
const showAdvanced = ref(false)
const error = ref('')
const instances = ref([])
let savedTimer

const browser = reactive({
  open: false,
  target: 'root',
  title: '选择目录',
  initialPath: '/',
})

// MP 的远程组件通过 layout 指定宿主弹窗宽度，手机端仍由宿主全屏显示。
onMounted(() => emit('layout', { maxWidth: '46rem' }))
const controller = new AbortController()

const validation = computed(() => validateDirectorySets(rootsList.value, librariesList.value))
const activeInstancesCount = computed(() => instances.value.filter(i => !excluded.value.includes(i.key)).length)
const advancedSummary = computed(() => {
  const parts = []
  if (String(config.marker || '').trim()) parts.push(`标记 ${String(config.marker).trim()}`)
  if (config.weak) parts.push('标识不可靠保护')
  return parts.length ? parts.join(' · ') : '未启用'
})

function isExcluded(key) {
  return excluded.value.includes(key)
}

function setIncluded(key, included) {
  const next = new Set(excluded.value)
  if (included) next.delete(key)
  else next.add(key)
  excluded.value = [...next]
}

function previewInstance(item) {
  if (isExcluded(item.key)) return { ...item, excluded: true, status: '已排除' }
  if (item.excluded) return { ...item, excluded: false, status: '待扫描' }
  return item
}

function driverMeta(kind) {
  return { qbittorrent: ['qB', 'qBittorrent'], transmission: ['TR', 'Transmission'] }[kind] || ['··', kind]
}

function clientStateTone(item) {
  const view = previewInstance(item)
  if (view.excluded || view.status === '已排除') return 'muted'
  if (view.status === '已核对') return 'check'
  if (view.status === '待扫描') return 'time'
  return 'alert'
}

function setScopeMode(item, limited) {
  scopedKeys[item.key] = limited
  if (!limited) {
    config.scopes[item.key] = []
    return
  }
  const existing = (config.scopes[item.key] || []).filter(p => rootsList.value.includes(p))
  if (existing.length) {
    config.scopes[item.key] = existing
    return
  }
  // 切换为指定目录时，优先按该下载器的 MP 映射前缀预选相关目录。
  const locals = (item.mappings || [])
    .map(pair => normalizePath(String(pair?.[0] || '').replace(/^local:/, '')))
    .filter(Boolean)
  const matched = rootsList.value.filter(root => locals.some(local => pathsConflict(local, root)))
  config.scopes[item.key] = matched.length && matched.length < rootsList.value.length ? matched : []
}

function toggleScopeRoot(item, root, checked) {
  const scope = new Set((config.scopes[item.key] || []).filter(p => rootsList.value.includes(p)))
  if (checked) scope.add(root)
  else scope.delete(root)
  config.scopes[item.key] = [...scope]
}

function parentDirectory(path) {
  const clean = normalizePath(path)
  if (!clean || clean === '/' || /^[A-Za-z]:\/$/.test(clean)) return '/'
  const idx = clean.lastIndexOf('/')
  if (idx <= 0) return '/'
  const parent = clean.slice(0, idx)
  return /^[A-Za-z]:$/.test(parent) ? parent + '/' : parent
}

function openBrowser(target, seed = '') {
  browser.target = target
  browser.title = target === 'library' ? '添加媒体库保护目录' : '添加下载目录'
  if (seed) {
    browser.initialPath = seed
  } else {
    const currentList = target === 'library' ? librariesList.value : rootsList.value
    const anchor = currentList[currentList.length - 1] || ''
    browser.initialPath = anchor ? parentDirectory(anchor) : '/'
  }
  browser.open = true
}

function onBrowserSelect(path) {
  const clean = normalizePath(path)
  if (!clean) return
  if (browser.target === 'library') {
    if (!librariesList.value.includes(clean)) librariesList.value = [...librariesList.value, clean]
  } else if (!rootsList.value.includes(clean)) {
    rootsList.value = [...rootsList.value, clean]
  }
  error.value = ''
}

async function load() {
  error.value = ''
  try {
    const data = await request(props, 'status', {}, 'get', controller.signal)
    if (!data.config) throw new Error()
    Object.assign(config, data.config)
    config.scopes = { ...(data.config.scopes || {}) }
    rootsList.value = parsePaths(config.roots)
    librariesList.value = parsePaths(config.libraries)
    showAdvanced.value = Boolean(String(config.marker || '').trim() || config.weak)
    excluded.value = Array.isArray(config.excluded) ? [...new Set(config.excluded)] : []
    instances.value = data.instances.filter(i => !i.pending)
    for (const item of instances.value) {
      const scoped = (config.scopes[item.key] || []).filter(p => rootsList.value.includes(p))
      scopedKeys[item.key] = scoped.length > 0 && scoped.length < rootsList.value.length
      if (scopedKeys[item.key]) config.scopes[item.key] = scoped
    }
    ready.value = true
  } catch {
    if (!controller.signal.aborted) {
      error.value = '未能读取管理员配置，请检查登录状态和插件版本。'
    }
  }
}

async function save() {
  if (saving.value) return
  error.value = ''
  if (!rootsList.value.length) {
    tab.value = 0
    error.value = '请至少添加一个 MoviePilot 容器内可见的下载目录。'
    return
  }
  if (validation.value.summary) {
    tab.value = 0
    error.value = validation.value.summary
    return
  }
  const marker = String(config.marker || '').trim()
  if (marker && (marker === '.' || marker === '..' || marker.includes('/') || marker.includes('\\'))) {
    tab.value = 0
    showAdvanced.value = true
    error.value = '挂载标记应为单个文件名，不能包含路径分隔符。'
    return
  }
  const cleanedScopes = {}
  for (const item of instances.value) {
    if (isExcluded(item.key)) continue
    if (rootsList.value.length > 1 && scopedKeys[item.key]) {
      const chosen = (config.scopes[item.key] || []).filter(p => rootsList.value.includes(p))
      if (!chosen.length) {
        tab.value = 1
        error.value = `下载器「${item.name}」选择了仅指定目录，请至少勾选一个下载目录或切回全部目录。`
        return
      }
      if (chosen.length < rootsList.value.length) cleanedScopes[item.key] = chosen
    }
  }
  if (!Number.isInteger(config.hours) || config.hours < 1 || config.hours > 720) {
    tab.value = 2
    error.value = '观察期应为 1 到 720 之间的整数小时。'
    return
  }
  if (config.enabled && String(config.cron || '').trim().split(/\s+/).length !== 5) {
    tab.value = 2
    error.value = '请使用五段 Cron 表达式。'
    return
  }

  const payload = {
    ...JSON.parse(JSON.stringify(config)),
    roots: rootsList.value.join('\n'),
    libraries: librariesList.value.join('\n'),
    marker,
    scopes: cleanedScopes,
    excluded: [...excluded.value],
  }

  saving.value = true
  saved.value = false
  clearTimeout(savedTimer)
  try {
    const result = await savePluginConfig(props, payload, controller.signal)
    if (controller.signal.aborted) return
    if (result.direct) {
      Object.assign(config, payload)
      saved.value = true
      savedTimer = setTimeout(() => { saved.value = false }, 2600)
    } else {
      emit('save', payload)
    }
  } catch (err) {
    if (!controller.signal.aborted) {
      error.value = err?.message || '保存配置失败，请重试。'
    }
  } finally {
    saving.value = false
  }
}

onMounted(load)
onUnmounted(() => { clearTimeout(savedTimer); controller.abort() })
</script>

<template>
  <Panel title="巡检设置" @close="emit('close')">
    <div v-if="!ready && !error" class="sa-empty" role="status">正在读取下载器配置…</div>
    <form v-if="ready" novalidate @submit.prevent="save">
      <div class="sa-tabs-wrap">
        <nav aria-label="巡检设置" class="sa-tabs">
          <button
            v-for="(item, n) in tabs"
            :key="item.label"
            type="button"
            :aria-pressed="tab === n"
            @click="tab = n; error = ''"
          >
            <Icon :name="item.icon" :size="15" />{{ item.label }}
          </button>
        </nav>
      </div>

      <div class="sa-body sa-form">
        <section v-show="tab === 0" class="sa-stack">
          <PathList
            v-model="rootsList"
            kind="root"
            label="下载目录"
            required
            placeholder="输入路径回车添加，或从右侧浏览选择…"
            hint="MoviePilot 容器内可读的保种源目录，避开媒体库和临时目录。"
            :errors="validation.rootErrors"
            @browse="seed => openBrowser('root', seed)"
          />

          <PathList
            v-model="librariesList"
            kind="library"
            label="媒体库保护目录"
            placeholder="输入路径回车添加，或从右侧浏览选择…"
            hint="用于识别同卷硬链接与软链接，不可与下载目录重复或嵌套。"
            :errors="validation.libErrors"
            @browse="seed => openBrowser('library', seed)"
          />

          <div class="sa-card sa-adv-card">
            <button
              type="button"
              class="sa-adv-head"
              :aria-expanded="showAdvanced"
              @click="showAdvanced = !showAdvanced"
            >
              <span class="sa-adv-ico"><Icon name="shield" :size="15" /></span>
              <div class="sa-adv-title">
                <strong>高级挂载保护</strong>
                <small>网络挂载盘或不稳定存储可选配置</small>
              </div>
              <span class="sa-adv-state" :data-active="advancedSummary !== '未启用'">{{ advancedSummary }}</span>
              <Icon name="down" :size="15" class="sa-adv-arrow" />
            </button>

            <div v-show="showAdvanced" class="sa-adv-body">
              <label class="sa-field">挂载标记文件名
                <input v-model.trim="config.marker" placeholder="例如 .volume-ok" />
              </label>
              <p class="sa-field-hint">填写后，每个下载目录都须已有这个文件。插件不会自动创建标记。</p>

              <div class="sa-setting-row">
                <div class="sa-setting-copy">
                  <strong>文件标识不可靠保护</strong>
                  <p>无法确认挂载卷 inode 稳定时，保护全部无引用文件。</p>
                </div>
                <button
                  type="button"
                  role="switch"
                  class="sa-switch"
                  :aria-checked="config.weak"
                  aria-label="文件标识不可靠时，保护全部无引用文件"
                  @click="config.weak = !config.weak"
                >
                  <span class="sa-switch-thumb" />
                </button>
              </div>
            </div>
          </div>
        </section>

        <section v-show="tab === 1" class="sa-stack">
          <p v-if="instances.length && !activeInstancesCount" class="sa-warn" role="status">
            当前所有下载器均已排除。请至少开启一台参与巡检的下载器，否则目录将处于未覆盖状态。
          </p>
          <div v-if="!instances.length" class="sa-card sa-empty">尚未发现下载器，请检查 MoviePilot 的下载器设置。</div>
          <div v-else class="sa-card sa-clients-card">
            <div class="sa-clients-head">
              <div class="sa-clients-head-left">
                <strong>下载器</strong>
                <span class="sa-count">
                  {{ activeInstancesCount === instances.length ? `${instances.length} 台参与` : `${activeInstancesCount} / ${instances.length} 参与` }}
                </span>
              </div>
              <span v-if="rootsList.length === 1" class="sa-scope-chip" :title="rootsList[0]">
                <Icon name="folder" :size="13" />{{ rootsList[0] }}
              </span>
              <span v-else-if="rootsList.length > 1" class="sa-clients-hint">可按实例限定目录</span>
            </div>

            <div class="sa-clients-list">
              <div
                v-for="item in instances"
                :key="item.key"
                class="sa-client-row"
                :class="{ 'is-excluded': isExcluded(item.key) }"
              >
                <div class="sa-client-main">
                  <span class="sa-driver" :data-driver="item.kind" :title="driverMeta(item.kind)[1]">
                    {{ driverMeta(item.kind)[0] }}
                  </span>
                  <div class="sa-client-info">
                    <div class="sa-client-title">
                      <strong>{{ item.name }}</strong>
                      <span class="sa-mini-state" :data-state="clientStateTone(item)">
                        {{ previewInstance(item).status }}
                      </span>
                    </div>
                    <p v-if="isExcluded(item.key)" class="sa-client-sub">
                      已排除 · 不拉取任务，也不参与目录覆盖
                    </p>
                    <template v-else>
                      <div v-if="item.mappings.length" class="sa-map-list">
                        <span v-for="pair in item.mappings" :key="pair.join('|')" class="sa-map-pill">
                          <code>{{ pair[1] }}</code>
                          <Icon name="arrow" :size="11" />
                          <code>{{ pair[0] }}</code>
                        </span>
                      </div>
                      <p v-else class="sa-client-sub">沿用容器相同路径</p>
                    </template>
                  </div>
                  <button
                    type="button"
                    role="switch"
                    class="sa-switch"
                    :aria-checked="!isExcluded(item.key)"
                    :aria-label="'让 ' + item.name + ' 参与巡检'"
                    @click="setIncluded(item.key, isExcluded(item.key))"
                  >
                    <span class="sa-switch-thumb" />
                  </button>
                </div>

                <div v-if="!isExcluded(item.key) && rootsList.length > 1" class="sa-client-scope">
                  <div class="sa-seg" role="group" :aria-label="item.name + ' 覆盖范围'">
                    <button type="button" :aria-pressed="!scopedKeys[item.key]" @click="setScopeMode(item, false)">全部目录</button>
                    <button type="button" :aria-pressed="!!scopedKeys[item.key]" @click="setScopeMode(item, true)">仅指定目录</button>
                  </div>
                  <div v-if="scopedKeys[item.key]" class="sa-scope-checks">
                    <label v-for="root in rootsList" :key="root" class="sa-check">
                      <input
                        type="checkbox"
                        :checked="(config.scopes[item.key] || []).includes(root)"
                        @change="toggleScopeRoot(item, root, $event.target.checked)"
                      /><span class="sa-path-text">{{ root }}</span>
                    </label>
                  </div>
                </div>
              </div>
            </div>

            <div class="sa-clients-foot">
              关闭不保种的下载器后将不再出现在首页；路径映射沿用 MP 下载器设置，新增实例默认参与巡检。
            </div>
          </div>
        </section>

        <section v-show="tab === 2" class="sa-stack">
          <div class="sa-card sa-plan-card">
            <div class="sa-plan-row">
              <span class="sa-plan-ico" data-tone="brand"><Icon name="time" :size="16" /></span>
              <div class="sa-setting-copy">
                <strong>长期无种标记时长</strong>
                <p>无主文件超过此时长后标为「长期无种」，未满时长标为「新发现」防误删提醒，均可随时手动移入回收站。</p>
              </div>
              <div class="sa-unit-box">
                <input
                  type="number"
                  required
                  min="1"
                  max="720"
                  aria-label="无引用观察期（小时）"
                  v-model.number="config.hours"
                />
                <span>小时</span>
              </div>
            </div>
            <div class="sa-preset-bar">
              <span class="sa-preset-label">常用时长</span>
              <button
                v-for="h in hourPresets"
                :key="h"
                type="button"
                class="sa-preset"
                :aria-pressed="config.hours === h"
                @click="config.hours = h"
              >{{ h }} 小时</button>
            </div>
          </div>

          <div class="sa-card sa-plan-card">
            <div class="sa-plan-row">
              <span class="sa-plan-ico" data-tone="brand"><Icon name="calendar" :size="16" /></span>
              <div class="sa-setting-copy">
                <strong>定时自动巡检</strong>
                <p>建议避开整理、搬运和 IYUU 辅种高峰，默认北京时间凌晨 4 点。</p>
              </div>
              <button
                type="button"
                role="switch"
                class="sa-switch"
                :aria-checked="config.enabled"
                aria-label="启用定时巡检"
                @click="config.enabled = !config.enabled"
              >
                <span class="sa-switch-thumb" />
              </button>
            </div>

            <div v-if="config.enabled" class="sa-cron-panel">
              <div class="sa-preset-bar sa-preset-bar-flush">
                <span class="sa-preset-label">快捷时间</span>
                <button
                  v-for="preset in cronPresets"
                  :key="preset.value"
                  type="button"
                  class="sa-preset"
                  :aria-pressed="String(config.cron || '').trim() === preset.value"
                  @click="config.cron = preset.value"
                >{{ preset.label }}</button>
              </div>
              <div class="sa-cron-input-row">
                <span class="sa-cron-tag">Cron</span>
                <input
                  required
                  aria-label="Cron 表达式"
                  v-model.trim="config.cron"
                  placeholder="0 4 * * *"
                />
                <small>北京时间 · 周一为 0</small>
              </div>
            </div>

            <div class="sa-plan-row sa-plan-divider">
              <span class="sa-plan-ico" data-tone="info"><Icon name="bell" :size="16" /></span>
              <div class="sa-setting-copy">
                <strong>汇总变化时发送 MP 通知</strong>
                <p>通知仅包含各类统计汇总，不包含文件名与路径细节。</p>
              </div>
              <button
                type="button"
                role="switch"
                class="sa-switch"
                :aria-checked="config.notify"
                aria-label="汇总有变化时发送 MP 通知"
                @click="config.notify = !config.notify"
              >
                <span class="sa-switch-thumb" />
              </button>
            </div>
          </div>
        </section>

        <p v-if="error" class="sa-warn" role="alert">{{ error }}</p>
      </div>

      <footer class="sa-footer">
        <button type="button" class="sa-plain" :disabled="saving" @click="emit('switch')">
          <Icon name="back" :size="16" />返回巡检
        </button>
        <div class="sa-footer-right">
          <span v-if="saved" class="sa-saved" role="status"><Icon name="check" :size="14" />已保存</span>
          <button class="sa-primary" type="submit" :disabled="saving">
            {{ saving ? '保存中…' : '保存配置' }}
          </button>
        </div>
      </footer>
    </form>
    <div v-else-if="error" class="sa-warn" role="alert">{{ error }} <button @click="load">重试</button></div>

    <template #overlay>
      <DirBrowser
        :open="browser.open"
        :title="browser.title"
        :api="props.api"
        :plugin-id="props.pluginId"
        :initial-path="browser.initialPath"
        :selected="browser.target === 'library' ? librariesList : rootsList"
        @close="browser.open = false"
        @select="onBrowserSelect"
      />
    </template>
  </Panel>
</template>
