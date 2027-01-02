<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import Icon from './Icon.vue'
import Instance from './Instance.vue'
import Panel from './Panel.vue'
import {
  bytes,
  copyText,
  countText,
  groupBadge,
  labels,
  pctText,
  protectedReason,
  request,
  shortHash,
  shortLabels,
  shortSite,
  splitGroupFiles,
  splitRelativePath,
  timestamp,
} from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
  show_switch: { type: Boolean, default: true },
})
defineOptions({ inheritAttrs: false })
const emit = defineEmits(['layout', 'close', 'switch'])
// MP 的远程组件通过 layout 指定宿主弹窗宽度，手机端仍由宿主全屏显示。
onMounted(() => emit('layout', { maxWidth: '46rem' }))
const controller = new AbortController()
const data = shallowRef(null)

// 两个完全独立的视图状态：Tab 0 健康巡检（4 项异常/关注） vs Tab 1 保种资产（单站保种/多站保种/保护文件）
const tab = ref(0)
const root = ref('')
const error = ref('')
const loading = ref(false)
const confirm = ref('')
const showAllClients = ref(false)

// Tab 0 · 健康巡检告警状态
const issueCategory = ref(null)
const issueViewMode = ref('torrents')
const issuePage = ref(1)
const issueFiles = shallowRef({ total: 0, rows: [] })

// Tab 1 · 保种资产台账状态
const assetCategory = ref('normal')
const assetViewMode = ref('torrents')
const assetSort = ref('name')
const assetSearch = ref('')
const activeAssetSearch = ref('')
const assetPage = ref(1)
const assetFiles = shallowRef({ total: 0, rows: [] })

const copiedKey = ref('')
let timer, copyTimer, issueSerial = 0, assetSerial = 0

const attentionKeys = ['missing', 'mismatch', 'review', 'watch']
const assetTabs = [
  { key: 'normal', label: '单站保种' },
  { key: 'shared', label: '多站保种' },
  { key: 'protected', label: '保护文件' },
]

const roots = computed(() => data.value?.report?.roots || {})
const rootEntries = computed(() => Object.entries(roots.value))
const totals = computed(() => {
  const counts = {}
  for (const [name, status] of rootEntries.value) {
    if ((root.value && root.value !== name) || status.error) continue
    for (const [key, value] of Object.entries(status.counts || {})) counts[key] = (counts[key] || 0) + value
  }
  return counts
})
const groupTotals = computed(() => {
  const counts = { total: 0, shared: 0, normal: 0, missing: 0, mismatch: 0 }
  for (const [name, status] of rootEntries.value) {
    if ((root.value && root.value !== name) || status.error) continue
    const g = status.groups || {}
    for (const key of Object.keys(counts)) counts[key] += g[key] || 0
  }
  return counts
})
const configured = computed(() => Boolean(data.value?.config?.roots?.trim()))
const visibleInstances = computed(() => (data.value?.instances || []).filter(i => !i.excluded))
const activeInstances = computed(() => visibleInstances.value.filter(i => !i.pending))
const excludedCount = computed(() => (data.value?.instances || []).filter(i => i.excluded).length)
const valid = computed(() => data.value && !data.value.stale && rootEntries.value.some(([, r]) => !r.error))
const blockedRoots = computed(() => rootEntries.value.filter(([, r]) => r.error))
const warnedRoots = computed(() => rootEntries.value.filter(([, r]) => !r.error && r.warning))
const fileCount = computed(() => Object.keys(shortLabels).reduce((n, k) => n + (totals.value[k] || 0), 0))
const issueCount = computed(() => (totals.value.missing || 0) + (totals.value.mismatch || 0))
const watchReviewCount = computed(() => (totals.value.review || 0) + (totals.value.watch || 0))
const attentionTotal = computed(() => issueCount.value + watchReviewCount.value)
const defaultIssueKey = computed(() => attentionKeys.find(k => (totals.value[k] || 0) > 0) || 'missing')
const activeIssueKey = computed(() => issueCategory.value ?? defaultIssueKey.value)
const issueSupportsTorrents = computed(() => activeIssueKey.value === 'missing' || activeIssueKey.value === 'mismatch')
const activeIssueView = computed(() => issueSupportsTorrents.value ? issueViewMode.value : 'files')
const issuePages = computed(() => Math.max(1, Math.ceil(issueFiles.value.total / 40)))

const assetSupportsTorrents = computed(() => Boolean(activeAssetSearch.value || assetCategory.value !== 'protected'))
const activeAssetView = computed(() => assetSupportsTorrents.value ? assetViewMode.value : 'files')
const assetPages = computed(() => Math.max(1, Math.ceil(assetFiles.value.total / 40)))

const assetSortOptions = computed(() => {
  const canSortSites = activeAssetView.value === 'torrents' && (Boolean(activeAssetSearch.value) || assetCategory.value === 'shared')
  const list = [{ value: 'name', label: '名称 A → Z' }]
  if (canSortSites) {
    list.push(
      { value: 'sites_asc', label: '站数最少优先' },
      { value: 'sites_desc', label: '站数最多优先' },
    )
  }
  list.push(
    { value: 'size_desc', label: '体积从大到小' },
    { value: 'size_asc', label: '体积从小到大' },
  )
  return list
})

const activeSortLabel = computed(() => {
  if (assetSort.value === 'name') return ''
  return assetSortOptions.value.find(o => o.value === assetSort.value)?.label || ''
})

const assetGroupFilesMap = computed(() => {
  const map = {}
  if (activeAssetView.value !== 'torrents') return map
  for (const g of assetFiles.value.rows || []) {
    map[g.root + ':' + g.gid] = splitGroupFiles(g.files?.length ? g.files : g.issues, g.root)
  }
  return map
})

const issueGroupFilesMap = computed(() => {
  const map = {}
  if (activeIssueView.value !== 'torrents') return map
  for (const g of issueFiles.value.rows || []) {
    map[g.root + ':' + g.gid] = splitGroupFiles(g.issues?.length ? g.issues : g.files, g.root)
  }
  return map
})

// 保种资产顶部三个卡片的数字口径严格跟随当前的「按种子 / 按文件」模式。
const assetCards = computed(() => {
  const bySeed = assetViewMode.value === 'torrents'
  return assetTabs.map(item => {
    if (item.key === 'protected') {
      const value = totals.value.protected || 0
      return {
        ...item,
        count: value,
        unit: '个文件',
        badge: bySeed ? '按文件' : pctText(value, fileCount.value),
      }
    }
    if (bySeed) {
      const value = groupTotals.value[item.key] || 0
      return {
        ...item,
        count: value,
        unit: '个资源',
        badge: pctText(value, groupTotals.value.total),
      }
    }
    const value = totals.value[item.key] || 0
    return {
      ...item,
      count: value,
      unit: '个文件',
      badge: pctText(value, fileCount.value),
    }
  })
})

const displayedClients = computed(() => {
  if (showAllClients.value || visibleInstances.value.length <= 4) return visibleInstances.value
  return visibleInstances.value.slice(0, 4)
})

const rootLabel = computed(() => {
  const configuredRoots = (data.value?.config?.roots || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean)
  if (!configuredRoots.length) return ''
  if (configuredRoots.length === 1) return configuredRoots[0]
  return `${configuredRoots.length} 个保种目录`
})

const hero = computed(() => {
  if (!data.value) return { tone: 'brand', icon: 'scan', title: '', sub: '' }
  if (data.value.running) {
    return {
      tone: 'running',
      icon: 'refresh',
      title: '正在巡检',
      sub: (data.value.stage || '准备中') + (data.value.report.at ? ' · 下方为上轮快照' : ''),
    }
  }
  if (!activeInstances.value.length && excludedCount.value) {
    return {
      tone: 'warn',
      icon: 'alert',
      title: '未启用巡检下载器',
      sub: '已排除全部下载器，请前往设置开启至少一台。',
    }
  }
  if (data.value.stale) {
    return {
      tone: 'brand',
      icon: 'scan',
      title: '等待巡检',
      sub: data.value.report.at ? '配置已变更，点击右侧按钮开始新一轮核对。' : '配置就绪，将只读核对下载任务与本地文件。',
    }
  }
  if (blockedRoots.value.length && !valid.value) {
    return {
      tone: 'warn',
      icon: 'alert',
      title: '巡检暂停判断',
      sub: `上次巡检 ${timestamp(data.value.report.at)} · ${blockedRoots.value.length} 个目录覆盖不完整`,
    }
  }
  if (issueCount.value > 0) {
    return {
      tone: 'danger',
      icon: 'alert',
      title: `发现 ${countText(issueCount.value)} 项文件异常`,
      sub: `上次巡检 ${timestamp(data.value.report.at)} · 涉及 ${countText(totals.value.affected || 0)} 个任务`,
    }
  }
  if (watchReviewCount.value > 0) {
    return {
      tone: 'warn',
      icon: 'alert',
      title: `有 ${countText(watchReviewCount.value)} 项无引用待关注`,
      sub: `上次巡检 ${timestamp(data.value.report.at)} · 缺失与大小异常均为 0`,
    }
  }
  return {
    tone: 'ok',
    icon: 'shieldCheck',
    title: blockedRoots.value.length ? '部分目录已核对' : '保种状态健康',
    sub: `上次巡检 ${timestamp(data.value.report.at)} · 未发现文件缺失、大小异常或无引用残留`,
  }
})

function driverBadge(kind) {
  return { qbittorrent: 'qB', transmission: 'TR' }[kind] || '··'
}

function hasClientError(item) {
  return !item.pending && item.status !== '已核对' && item.status !== '待扫描'
}

function groupSubtitle(group) {
  const parts = []
  if (group.clients?.length) parts.push(group.clients.join(' / '))
  if (group.sites?.length) {
    const shown = group.sites.slice(0, 3).map(shortSite)
    if (group.sites.length > 3) shown.push(`+${group.sites.length - 3}`)
    parts.push(shown.join(' · '))
  }
  parts.push(`${countText(group.file_count)} 个文件`)
  return parts.join(' · ')
}

function switchTab(nextTab) {
  tab.value = nextTab
  if (!valid.value) return
  if (nextTab === 0 && attentionTotal.value > 0) queryIssues(1)
  if (nextTab === 1) queryAssets(1)
}

function selectIssueCategory(key) {
  issueCategory.value = key
  queryIssues(1)
}

function setIssueView(mode) {
  if (issueViewMode.value === mode) return
  issueViewMode.value = mode
  queryIssues(1)
}

function ensureValidSort() {
  if (!assetSortOptions.value.some(o => o.value === assetSort.value)) assetSort.value = 'name'
}

function selectAssetCategory(key) {
  assetCategory.value = key
  assetSearch.value = ''
  activeAssetSearch.value = ''
  assetSort.value = 'name'
  queryAssets(1)
}

function setAssetView(mode) {
  if (assetViewMode.value === mode) return
  assetViewMode.value = mode
  ensureValidSort()
  queryAssets(1)
}

function runAssetSearch() {
  activeAssetSearch.value = assetSearch.value.trim()
  ensureValidSort()
  queryAssets(1)
}

function clearAssetSearch() {
  assetSearch.value = ''
  if (!activeAssetSearch.value) return
  activeAssetSearch.value = ''
  ensureValidSort()
  queryAssets(1)
}

function inspectGroupFiles(group) {
  tab.value = 1
  assetViewMode.value = 'files'
  assetSearch.value = group.title
  activeAssetSearch.value = group.title
  assetSort.value = 'name'
  queryAssets(1)
}

async function copyField(key, text) {
  const ok = await copyText(text)
  if (!ok) return
  copiedKey.value = key
  clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { if (copiedKey.value === key) copiedKey.value = '' }, 1600)
}

function stripDirPrefix(fullPath, dirPath, fallbackRoot) {
  const base = dirPath || fallbackRoot || ''
  if (base && fullPath.startsWith(base + '/')) return fullPath.slice(base.length + 1)
  if (fallbackRoot && fullPath.startsWith(fallbackRoot + '/')) return fullPath.slice(fallbackRoot.length + 1)
  return fullPath
}

async function queryIssues(page = 1) {
  const version = ++issueSerial
  issuePage.value = page
  issueFiles.value = { total: 0, rows: [] }
  if (!valid.value || attentionTotal.value === 0) return
  try {
    const response = await request(props, 'files', {
      root: root.value,
      number: page,
      category: activeIssueKey.value,
      view: activeIssueView.value,
    }, 'get', controller.signal)
    if (version !== issueSerial) return
    if (response.stale) { data.value = { ...data.value, stale: true }; return }
    issueFiles.value = response
  } catch {
    if (version === issueSerial) error.value = '无法加载巡检告警记录，请刷新。'
  }
}

async function queryAssets(page = 1) {
  const version = ++assetSerial
  assetPage.value = page
  assetFiles.value = { total: 0, rows: [] }
  if (!valid.value) return
  ensureValidSort()
  try {
    const response = await request(props, 'files', {
      root: root.value,
      number: page,
      search: activeAssetSearch.value,
      category: activeAssetSearch.value ? '' : assetCategory.value,
      view: activeAssetView.value,
      sort: assetSort.value === 'name' ? '' : assetSort.value,
    }, 'get', controller.signal)
    if (version !== assetSerial) return
    if (response.stale) { data.value = { ...data.value, stale: true }; tab.value = 0; return }
    assetFiles.value = response
  } catch {
    if (version === assetSerial) error.value = '无法加载保种资产记录，请刷新。'
  }
}

async function update(action, params = {}) {
  if (loading.value) return
  clearTimeout(timer)
  loading.value = true
  error.value = ''
  try {
    if (action === 'scan' && !configured.value) return
    if (action) {
      const result = await request(props, action, params, 'post', controller.signal)
      if (result.error) error.value = result.error
    }
    data.value = await request(props, 'status', {}, 'get', controller.signal)
    if (data.value.running) {
      timer = setTimeout(() => update(), 2500)
    } else {
      if (!Object.hasOwn(roots.value, root.value)) root.value = ''
      if (!valid.value) tab.value = 0
      if (action === 'scan') issueCategory.value = null
      if (valid.value) {
        if (attentionTotal.value > 0) await queryIssues(1)
        if (tab.value === 1) await queryAssets(1)
      }
    }
  } catch {
    error.value = '无法读取巡检状态，请检查管理员权限或刷新页面。'
  } finally {
    loading.value = false
  }
}

function retire(item) {
  if (confirm.value !== item.key) { confirm.value = item.key; return }
  confirm.value = ''
  update('retire', { key: item.key })
}

onMounted(() => update())
onUnmounted(() => { clearTimeout(timer); clearTimeout(copyTimer); controller.abort() })
</script>

<template>
  <Panel title="PT 保种巡检" @close="emit('close')">
    <template #tools>
      <button v-if="show_switch && configured" class="sa-plain sa-tool-btn" @click="emit('switch')">
        <Icon name="tune" :size="16" />设置
      </button>
    </template>

    <!-- 顶层彻底分离：健康巡检 vs 保种资产 -->
    <div v-if="data && configured && valid" class="sa-tabs-wrap">
      <nav aria-label="巡检视图" class="sa-tabs">
        <button type="button" :aria-pressed="tab === 0" @click="switchTab(0)">
          <Icon name="shieldCheck" :size="15" />健康巡检
          <span v-if="attentionTotal > 0" class="sa-tab-dot" :data-danger="issueCount > 0">{{ countText(attentionTotal) }}</span>
        </button>
        <button type="button" :aria-pressed="tab === 1" @click="switchTab(1)">
          <Icon name="folder" :size="15" />保种资产
        </button>
      </nav>
    </div>

    <div class="sa-body" :class="{ 'sa-body-tabbed': data && configured && valid }">
      <div v-if="error || data?.error" class="sa-warn" role="alert">
        {{ error || data.error }}
        <button v-if="!data" :disabled="loading" @click="update()">重试</button>
      </div>
      <div v-if="!data && !error" class="sa-empty" role="status">正在读取巡检状态…</div>

      <!-- 未配置 / 重置后的欢迎引导页 -->
      <div v-else-if="data && !configured" class="sa-stack">
        <div class="sa-card sa-onboard">
          <div class="sa-onboard-emblem"><Icon name="scan" :size="26" /></div>
          <h3>开始第一次保种巡检</h3>
          <p class="sa-onboard-desc">只读核对下载任务与磁盘文件，快速排查文件缺失、大小异常、辅种共享与无引用文件。</p>
          <div class="sa-onboard-steps" aria-hidden="true">
            <span><i>1</i>选择保种目录</span>
            <Icon name="right" :size="13" />
            <span><i>2</i>确认保种下载器</span>
            <Icon name="right" :size="13" />
            <span><i>3</i>一键只读核对</span>
          </div>
          <button v-if="show_switch" class="sa-primary sa-onboard-cta" @click="emit('switch')">
            前往设置<Icon name="arrow" :size="16" />
          </button>
        </div>

        <div class="sa-card sa-onboard-clients">
          <div class="sa-onboard-clients-left">
            <span class="sa-onboard-clients-title">
              {{ visibleInstances.length ? `已从 MoviePilot 发现 ${visibleInstances.length} 台下载器` : '尚未在 MoviePilot 中发现下载器' }}
            </span>
            <div v-if="visibleInstances.length" class="sa-onboard-pills">
              <span v-for="i in visibleInstances" :key="i.key" class="sa-client-mini">
                <i :data-driver="i.kind">{{ driverBadge(i.kind) }}</i>{{ i.name }}
              </span>
            </div>
          </div>
          <button class="sa-plain sa-icon-btn" :disabled="loading" title="刷新下载器" aria-label="刷新下载器" @click="update()">
            <Icon name="refresh" :size="15" />
          </button>
        </div>
      </div>

      <!-- Tab 0：健康巡检（固定顺序：1.状态操作 -> 2.巡检下载器[固定不动] -> 3.排查结果[动态在下方]） -->
      <div v-else-if="data && tab === 0" class="sa-stack">
        <!-- 卡片 1：顶部状态与巡检操作 -->
        <div class="sa-card sa-health-card">
          <div class="sa-overview-top">
            <div class="sa-overview-ico" :data-tone="hero.tone" :class="{ 'is-spin': data.running }">
              <Icon :name="hero.icon" :size="21" />
            </div>
            <div class="sa-overview-copy" role="status">
              <h3>{{ hero.title }}</h3>
              <p>{{ hero.sub }}</p>
            </div>
            <div class="sa-overview-actions">
              <button class="sa-plain sa-icon-btn" :disabled="loading" title="刷新状态" aria-label="刷新状态" @click="update()">
                <Icon name="refresh" :size="16" />
              </button>
              <button v-if="data.running" :disabled="loading" @click="update('cancel')">取消巡检</button>
              <button v-else class="sa-primary" :disabled="loading || !activeInstances.length" @click="update('scan')">
                <Icon name="scan" :size="15" />立即巡检
              </button>
            </div>
          </div>

          <div v-if="!data.stale && (blockedRoots.length || warnedRoots.length)" class="sa-overview-alerts">
            <div v-for="[path, status] in blockedRoots" :key="'err-' + path" class="sa-strip-alert">
              <Icon name="alert" :size="14" />
              <div>
                <strong>{{ path }}</strong>
                <span>暂停判断 · {{ status.error }}。上次成功 {{ timestamp(status.last) }}</span>
              </div>
            </div>
            <div v-for="[path, status] in warnedRoots" :key="'warn-' + path" class="sa-strip-alert">
              <Icon name="alert" :size="14" />
              <div>
                <strong>{{ path }}</strong>
                <span>{{ status.warning }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 卡片 2：巡检下载器（位置固定在上半区，不受下方异常清单展开影响） -->
        <div class="sa-card sa-clients-card">
          <div class="sa-clients-head">
            <div class="sa-clients-head-left">
              <strong>巡检下载器</strong>
              <span class="sa-count">{{ visibleInstances.length }} 台</span>
            </div>
            <span v-if="rootLabel" class="sa-scope-chip" :title="rootLabel">
              <Icon name="folder" :size="13" />{{ rootLabel }}
            </span>
          </div>

          <p v-if="!visibleInstances.length" class="sa-empty">
            {{ excludedCount ? '已排除全部下载器，请在设置中开启至少一台参与巡检。' : '尚未发现下载器，请检查 MoviePilot 的下载器设置。' }}
          </p>
          <div v-else class="sa-clients-list">
            <div v-for="i in displayedClients" :key="i.key" class="sa-client-row">
              <Instance :item="i">
                <template v-if="i.last" #meta>
                  <span>{{ countText(i.count) }} 个任务</span>
                  <span v-if="i.outside">· 范围外 {{ countText(i.outside) }} 文件</span>
                  <span>· {{ timestamp(i.last) }}</span>
                </template>
              </Instance>
              <div v-if="hasClientError(i) && i.sample" class="sa-sample-note">
                <span>映射参考</span>
                <code>{{ i.sample }}</code>
              </div>
              <div v-if="i.pending" class="sa-indent sa-retire-box">
                <p>实例已离开 MP。确认任务已迁移或该实例已停用后，再解除目录保护。</p>
                <div class="sa-retire-actions">
                  <button :disabled="data.running || loading" @click="retire(i)">
                    {{ confirm === i.key ? '再次确认退役' : '确认退役' }}
                  </button>
                  <button v-if="confirm === i.key" class="sa-plain" @click="confirm = ''">取消</button>
                </div>
              </div>
            </div>
          </div>

          <button
            v-if="visibleInstances.length > 4"
            type="button"
            class="sa-clients-more"
            @click="showAllClients = !showAllClients"
          >
            {{ showAllClients ? '收起多余下载器' : `展开全部 ${visibleInstances.length} 台下载器` }}
          </button>
        </div>

        <!-- 卡片 3：巡检结果（与巡检下载器同款卡片头 + 4 格大数字指标，健康与异常骨架统一） -->
        <div v-if="valid" class="sa-card sa-check-card">
          <div class="sa-clients-head">
            <div class="sa-clients-head-left">
              <strong>巡检结果</strong>
              <span class="sa-check-badge" :data-state="issueCount > 0 ? 'danger' : watchReviewCount > 0 ? 'warn' : 'ok'">
                <Icon :name="attentionTotal === 0 ? 'check' : 'alert'" :size="12" />
                {{ attentionTotal === 0 ? '全部通过' : `${countText(attentionTotal)} 项待关注` }}
              </span>
            </div>
            <button type="button" class="sa-plain sa-inline-link" @click="switchTab(1)">
              查看保种资产 →
            </button>
          </div>

          <template v-if="attentionTotal === 0">
            <div class="sa-health-grid">
              <div v-for="key in attentionKeys" :key="key" class="sa-health-cell">
                <div class="sa-health-cell-top">
                  <i class="sa-dot" data-kind="ok" />
                  <span>{{ labels[key] }}</span>
                  <small class="sa-health-ok-tag">正常</small>
                </div>
                <strong class="sa-health-num is-ok">0</strong>
              </div>
            </div>
            <div class="sa-clients-foot sa-clients-foot-row">
              <span>共核对 {{ countText(fileCount) }} 个受管文件 · {{ countText(groupTotals.total) }} 个资源</span>
              <span class="sa-foot-note">无缺失、大小异常或无引用残留</span>
            </div>
          </template>

          <template v-else>
            <div class="sa-health-grid is-interactive" role="group" aria-label="巡检异常分类">
              <button
                v-for="key in attentionKeys"
                :key="key"
                type="button"
                class="sa-health-cell is-btn"
                :data-kind="key"
                :data-nonzero="(totals[key] || 0) > 0"
                :aria-pressed="activeIssueKey === key"
                @click="selectIssueCategory(key)"
              >
                <div class="sa-health-cell-top">
                  <i class="sa-dot" :data-kind="(totals[key] || 0) > 0 ? key : 'ok'" />
                  <span>{{ labels[key] }}</span>
                </div>
                <strong class="sa-health-num" :data-kind="key" :data-nonzero="(totals[key] || 0) > 0">
                  {{ countText(totals[key] || 0) }}
                </strong>
              </button>
            </div>

            <div v-if="issueSupportsTorrents" class="sa-issue-subbar">
              <span>{{ labels[activeIssueKey] }}明细</span>
              <div class="sa-view-seg" role="group" aria-label="切换异常展示方式">
                <button type="button" :aria-pressed="activeIssueView === 'torrents'" @click="setIssueView('torrents')">按种子</button>
                <button type="button" :aria-pressed="activeIssueView === 'files'" @click="setIssueView('files')">按文件</button>
              </div>
            </div>

            <div v-if="activeIssueKey === 'watch' || activeIssueKey === 'review'" class="sa-detail-notice" :data-kind="activeIssueKey">
              <Icon name="alert" :size="13" />
              <span>仅统计已覆盖范围。无引用不代表可删除，请先核对其他下载器、媒体库与自留用途。</span>
            </div>

            <div class="sa-issue-body">
              <div v-if="!issueFiles.rows.length" class="sa-empty sa-empty-compact">当前分类下暂无项目</div>

              <div v-else-if="activeIssueView === 'torrents'" class="sa-file-scroll">
                <div class="sa-file-list">
                  <details v-for="group in issueFiles.rows" :key="group.root + ':' + group.gid" class="sa-file">
                    <summary class="sa-file-head" :title="group.title">
                      <Icon name="right" :size="13" class="sa-chevron" />
                      <span class="sa-tag" :data-kind="groupBadge(group).kind">{{ groupBadge(group).text }}</span>
                      <div class="sa-file-title">
                        <span class="sa-file-name">{{ group.title }}</span>
                        <small class="sa-file-dir">{{ groupSubtitle(group) }}</small>
                      </div>
                      <span class="sa-file-size">{{ bytes(group.total_size) }}</span>
                    </summary>

                    <div class="sa-file-detail">
                      <div v-if="issueGroupFilesMap[group.root + ':' + group.gid]?.dir" class="sa-path-bar">
                        <span class="sa-path-kind"><Icon name="folder" :size="12" />目录</span>
                        <code class="sa-path-val">{{ issueGroupFilesMap[group.root + ':' + group.gid].dir }}</code>
                        <button
                          type="button"
                          class="sa-copy-btn"
                          :data-copied="copiedKey === 'idir:' + group.root + ':' + group.gid"
                          @click="copyField('idir:' + group.root + ':' + group.gid, issueGroupFilesMap[group.root + ':' + group.gid].dir)"
                        >
                          <Icon :name="copiedKey === 'idir:' + group.root + ':' + group.gid ? 'check' : 'copy'" :size="11" />
                          {{ copiedKey === 'idir:' + group.root + ':' + group.gid ? '已复制' : '复制' }}
                        </button>
                      </div>

                      <div v-if="group.issues?.length" class="sa-detail-section">
                        <div class="sa-detail-label is-danger">
                          <span>异常文件<em class="sa-sec-count">{{ group.issues.length }}</em></span>
                        </div>
                        <div class="sa-issue-list">
                          <div v-for="f in group.issues" :key="f.path" class="sa-issue-row">
                            <span class="sa-tag" :data-kind="f.category">{{ shortLabels[f.category] }}</span>
                            <code :title="f.path">{{ stripDirPrefix(f.path, issueGroupFilesMap[group.root + ':' + group.gid]?.dir, group.root) }}</code>
                            <span class="sa-file-size">应有 {{ bytes(f.expected) }}</span>
                          </div>
                        </div>
                      </div>

                      <div class="sa-detail-section">
                        <div class="sa-detail-label">
                          <span>关联种子任务<em class="sa-sec-count">{{ group.task_count }}</em></span>
                        </div>
                        <div class="sa-kv-card">
                          <div class="sa-task-row" v-for="t in group.tasks" :key="t.client + ':' + t.hash">
                            <div class="sa-task-line">
                              <span class="sa-site-chip">{{ shortSite(t.site) }}</span>
                              <strong class="sa-task-client">{{ t.client }}</strong>
                              <span class="sa-task-meta">{{ countText(t.files) }} 文件 · {{ bytes(t.expected) }}</span>
                              <button
                                type="button"
                                class="sa-hash-btn"
                                :title="'点击复制完整哈希：' + t.hash"
                                :data-copied="copiedKey === 'ih:' + group.gid + ':' + t.hash"
                                @click="copyField('ih:' + group.gid + ':' + t.hash, t.hash)"
                              >
                                <code>{{ copiedKey === 'ih:' + group.gid + ':' + t.hash ? '已复制哈希' : shortHash(t.hash) }}</code>
                                <Icon :name="copiedKey === 'ih:' + group.gid + ':' + t.hash ? 'check' : 'copy'" :size="11" />
                              </button>
                            </div>
                            <div v-if="t.title && t.title !== group.title" class="sa-task-title">{{ t.title }}</div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </details>
                </div>
              </div>

              <div v-else class="sa-file-scroll">
                <div class="sa-file-list">
                  <details v-for="item in issueFiles.rows" :key="item.path" class="sa-file">
                    <summary class="sa-file-head" :title="item.path">
                      <Icon name="right" :size="13" class="sa-chevron" />
                      <span class="sa-tag" :data-kind="item.category">{{ shortLabels[item.category] }}</span>
                      <div class="sa-file-title">
                        <span class="sa-file-name">{{ splitRelativePath(item.path, item.root).name }}</span>
                        <small v-if="splitRelativePath(item.path, item.root).dir" class="sa-file-dir">
                          {{ splitRelativePath(item.path, item.root).dir }}
                        </small>
                      </div>
                      <span v-if="item.size != null" class="sa-file-size">{{ bytes(item.size) }}</span>
                    </summary>

                    <div class="sa-file-detail">
                      <div class="sa-path-bar">
                        <span class="sa-path-kind"><Icon name="folder" :size="12" />路径</span>
                        <code class="sa-path-val">{{ item.path }}</code>
                        <button
                          type="button"
                          class="sa-copy-btn"
                          :data-copied="copiedKey === 'ipath:' + item.path"
                          @click="copyField('ipath:' + item.path, item.path)"
                        >
                          <Icon :name="copiedKey === 'ipath:' + item.path ? 'check' : 'copy'" :size="11" />
                          {{ copiedKey === 'ipath:' + item.path ? '已复制' : '复制' }}
                        </button>
                      </div>
                      <div v-if="item.category === 'watch' || item.category === 'review'" class="sa-detail-flags">
                        <span class="sa-pill">自 {{ timestamp(item.since) }} 起未发现任务引用</span>
                      </div>
                      <div v-if="item.refs?.length" class="sa-detail-section">
                        <div class="sa-detail-label">
                          <span>关联种子任务<em class="sa-sec-count">{{ item.refs.length }}</em></span>
                        </div>
                        <div class="sa-kv-card">
                          <div class="sa-task-row" v-for="r in item.refs" :key="r.uid + r.hash">
                            <div class="sa-task-line">
                              <span class="sa-site-chip">{{ shortSite(r.site) }}</span>
                              <strong class="sa-task-client">{{ r.client }}</strong>
                              <span v-if="item.size == null || (r.required && r.expected !== item.size)" class="sa-task-warn">
                                应有 {{ bytes(r.expected) }}
                              </span>
                              <span v-else-if="!r.required" class="sa-task-muted">{{ r.selected ? '暂不核对' : '未选择' }}</span>
                              <button
                                type="button"
                                class="sa-hash-btn"
                                :title="'点击复制完整哈希：' + r.hash"
                                :data-copied="copiedKey === 'ifh:' + item.path + ':' + r.hash"
                                @click="copyField('ifh:' + item.path + ':' + r.hash, r.hash)"
                              >
                                <code>{{ copiedKey === 'ifh:' + item.path + ':' + r.hash ? '已复制哈希' : shortHash(r.hash) }}</code>
                                <Icon :name="copiedKey === 'ifh:' + item.path + ':' + r.hash ? 'check' : 'copy'" :size="11" />
                              </button>
                            </div>
                            <div v-if="r.title" class="sa-task-title">{{ r.title }}</div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </details>
                </div>
              </div>
            </div>

            <footer class="sa-explorer-foot">
              <span class="sa-page-info">
                共 {{ countText(issueFiles.total) }} {{ activeIssueView === 'torrents' ? '个异常资源' : '个文件' }}{{ issuePages > 1 ? ` · 第 ${issuePage} / ${issuePages} 页` : '' }}
              </span>
              <div v-if="issuePages > 1" class="sa-page-btns">
                <button :disabled="issuePage <= 1" @click="queryIssues(issuePage - 1)">上一页</button>
                <button :disabled="issuePage >= issuePages" @click="queryIssues(issuePage + 1)">下一页</button>
              </div>
              <span v-else class="sa-foot-note">共核对 {{ countText(fileCount) }} 文件 · {{ countText(groupTotals.total) }} 资源</span>
            </footer>
          </template>
        </div>
      </div>

      <!-- Tab 1：保种资产（单站保种 / 多站保种 / 保护文件，数字口径严格跟随按种子/按文件切换） -->
      <section v-else-if="data && valid && tab === 1" class="sa-card sa-explorer">
        <div class="sa-asset-nav" role="group" aria-label="保种资产分类">
          <button
            v-for="item in assetCards"
            :key="item.key"
            type="button"
            class="sa-asset-tab"
            :aria-pressed="!activeAssetSearch && assetCategory === item.key"
            @click="selectAssetCategory(item.key)"
          >
            <div class="sa-asset-tab-top">
              <i class="sa-dot" :data-kind="item.key" />
              <span>{{ item.label }}</span>
              <small>{{ item.badge }}</small>
            </div>
            <div class="sa-asset-num">
              <b>{{ countText(item.count) }}</b>
              <span>{{ item.unit }}</span>
            </div>
          </button>
        </div>

        <div class="sa-asset-toolbar">
          <form class="sa-detail-search" @submit.prevent="runAssetSearch">
            <Icon name="search" :size="15" />
            <input
              v-model="assetSearch"
              type="search"
              aria-label="反查保种资源、站点域名或哈希"
              maxlength="256"
              placeholder="反查片名、任务名、站点域名或哈希…"
              @input="!assetSearch.trim() && activeAssetSearch && clearAssetSearch()"
            />
            <button v-if="assetSearch || activeAssetSearch" type="button" class="sa-plain sa-search-clear" aria-label="清空搜索" @click="clearAssetSearch">
              <Icon name="close" :size="13" />
            </button>
          </form>

          <div class="sa-detail-controls">
            <select v-if="rootEntries.length > 1" v-model="root" aria-label="筛选目录" @change="queryAssets(1)">
              <option value="">全部目录</option>
              <option v-for="[path, status] in rootEntries" :key="path" :disabled="!!status.error" :value="path">{{ path }}</option>
            </select>
            <label class="sa-sort-box" title="排序方式">
              <Icon name="sort" :size="13" />
              <select v-model="assetSort" class="sa-sort-select" aria-label="排序方式" @change="queryAssets(1)">
                <option v-for="opt in assetSortOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
            </label>
            <div v-if="assetSupportsTorrents" class="sa-view-seg" role="group" aria-label="切换展示方式">
              <button type="button" :aria-pressed="activeAssetView === 'torrents'" @click="setAssetView('torrents')">按种子</button>
              <button type="button" :aria-pressed="activeAssetView === 'files'" @click="setAssetView('files')">按文件</button>
            </div>
            <span v-else class="sa-protected-tag">
              <Icon name="shield" :size="13" />元数据 / 缓存 / 链接
            </span>
          </div>
        </div>

        <div class="sa-explorer-body">
          <div v-if="!assetFiles.rows.length" class="sa-state-center">
            <span class="sa-empty-ico"><Icon :name="activeAssetSearch ? 'search' : 'folder'" :size="20" /></span>
            <strong>{{ activeAssetSearch ? '没有匹配的记录' : '当前分类下暂无项目' }}</strong>
            <p>{{ activeAssetSearch ? '请尝试更换片名、站点域名或哈希关键词。' : '当前受管目录在这一分类下没有记录。' }}</p>
          </div>

          <div v-else-if="activeAssetView === 'torrents'" class="sa-file-scroll">
            <div class="sa-file-list">
              <details v-for="group in assetFiles.rows" :key="group.root + ':' + group.gid" class="sa-file">
                <summary class="sa-file-head" :title="group.title">
                  <Icon name="right" :size="13" class="sa-chevron" />
                  <span class="sa-tag" :data-kind="groupBadge(group).kind">{{ groupBadge(group).text }}</span>
                  <div class="sa-file-title">
                    <span class="sa-file-name">{{ group.title }}</span>
                    <small class="sa-file-dir">{{ groupSubtitle(group) }}</small>
                  </div>
                  <span class="sa-file-size">{{ bytes(group.total_size) }}</span>
                </summary>

                <div class="sa-file-detail">
                  <div v-if="assetGroupFilesMap[group.root + ':' + group.gid]?.dir" class="sa-path-bar">
                    <span class="sa-path-kind"><Icon name="folder" :size="12" />目录</span>
                    <code class="sa-path-val">{{ assetGroupFilesMap[group.root + ':' + group.gid].dir }}</code>
                    <button
                      type="button"
                      class="sa-copy-btn"
                      :data-copied="copiedKey === 'gdir:' + group.root + ':' + group.gid"
                      @click="copyField('gdir:' + group.root + ':' + group.gid, assetGroupFilesMap[group.root + ':' + group.gid].dir)"
                    >
                      <Icon :name="copiedKey === 'gdir:' + group.root + ':' + group.gid ? 'check' : 'copy'" :size="11" />
                      {{ copiedKey === 'gdir:' + group.root + ':' + group.gid ? '已复制' : '复制' }}
                    </button>
                  </div>

                  <div v-if="group.issues?.length" class="sa-detail-section">
                    <div class="sa-detail-label is-danger">
                      <span>异常文件<em class="sa-sec-count">{{ group.issues.length }}</em></span>
                    </div>
                    <div class="sa-issue-list">
                      <div v-for="f in group.issues" :key="f.path" class="sa-issue-row">
                        <span class="sa-tag" :data-kind="f.category">{{ shortLabels[f.category] }}</span>
                        <code :title="f.path">{{ stripDirPrefix(f.path, assetGroupFilesMap[group.root + ':' + group.gid]?.dir, group.root) }}</code>
                        <span class="sa-file-size">应有 {{ bytes(f.expected) }}</span>
                      </div>
                    </div>
                  </div>

                  <div class="sa-detail-section">
                    <div class="sa-detail-label">
                      <span>关联种子任务<em class="sa-sec-count">{{ group.task_count }}</em></span>
                    </div>
                    <div class="sa-kv-card">
                      <div class="sa-task-row" v-for="t in group.tasks" :key="t.client + ':' + t.hash">
                        <div class="sa-task-line">
                          <span class="sa-site-chip">{{ shortSite(t.site) }}</span>
                          <strong class="sa-task-client">{{ t.client }}</strong>
                          <span class="sa-task-meta">{{ countText(t.files) }} 文件 · {{ bytes(t.expected) }}</span>
                          <button
                            type="button"
                            class="sa-hash-btn"
                            :title="'点击复制完整哈希：' + t.hash"
                            :data-copied="copiedKey === 'th:' + group.gid + ':' + t.hash"
                            @click="copyField('th:' + group.gid + ':' + t.hash, t.hash)"
                          >
                            <code>{{ copiedKey === 'th:' + group.gid + ':' + t.hash ? '已复制哈希' : shortHash(t.hash) }}</code>
                            <Icon :name="copiedKey === 'th:' + group.gid + ':' + t.hash ? 'check' : 'copy'" :size="11" />
                          </button>
                        </div>
                        <div v-if="t.title && t.title !== group.title" class="sa-task-title">{{ t.title }}</div>
                      </div>
                    </div>
                  </div>

                  <div v-if="assetGroupFilesMap[group.root + ':' + group.gid]?.items?.length" class="sa-detail-section">
                    <div class="sa-detail-label">
                      <span>包含文件<em class="sa-sec-count">{{ countText(group.file_count) }}</em></span>
                      <button
                        v-if="group.file_count > group.files.length"
                        type="button"
                        class="sa-plain sa-inline-link"
                        @click="inspectGroupFiles(group)"
                      >按文件查看全部 →</button>
                    </div>
                    <div class="sa-kv-card">
                      <div v-for="f in assetGroupFilesMap[group.root + ':' + group.gid].items" :key="f.path" class="sa-group-file-row">
                        <span class="sa-dot" :data-kind="f.category" />
                        <code class="sa-rel-file" :title="f.path">{{ f.relName }}</code>
                        <span class="sa-group-file-size">{{ bytes(f.size ?? f.expected) }}</span>
                      </div>
                    </div>
                  </div>
                </div>
              </details>
            </div>
          </div>

          <div v-else class="sa-file-scroll">
            <div class="sa-file-list">
              <details v-for="item in assetFiles.rows" :key="item.path" class="sa-file">
                <summary class="sa-file-head" :title="item.path">
                  <Icon name="right" :size="13" class="sa-chevron" />
                  <span class="sa-tag" :data-kind="item.category">{{ shortLabels[item.category] }}</span>
                  <div class="sa-file-title">
                    <span class="sa-file-name">{{ splitRelativePath(item.path, item.root).name }}</span>
                    <small v-if="splitRelativePath(item.path, item.root).dir" class="sa-file-dir">
                      {{ splitRelativePath(item.path, item.root).dir }}
                    </small>
                  </div>
                  <span v-if="item.size != null" class="sa-file-size">{{ bytes(item.size) }}</span>
                </summary>

                <div class="sa-file-detail">
                  <div class="sa-path-bar">
                    <span class="sa-path-kind"><Icon name="folder" :size="12" />路径</span>
                    <code class="sa-path-val">{{ item.path }}</code>
                    <button
                      type="button"
                      class="sa-copy-btn"
                      :data-copied="copiedKey === 'apath:' + item.path"
                      @click="copyField('apath:' + item.path, item.path)"
                    >
                      <Icon :name="copiedKey === 'apath:' + item.path ? 'check' : 'copy'" :size="11" />
                      {{ copiedKey === 'apath:' + item.path ? '已复制' : '复制' }}
                    </button>
                  </div>

                  <div v-if="item.category === 'protected' || item.symbolic || item.nlink > 1" class="sa-detail-flags">
                    <span v-if="item.category === 'protected'" class="sa-pill is-protected">
                      <Icon name="shield" :size="12" />保护原因：{{ protectedReason(item) }}
                    </span>
                    <span v-if="item.symbolic" class="sa-pill"><Icon name="link" :size="12" />关联软链接或目标</span>
                    <span v-if="item.nlink > 1" class="sa-pill">
                      <Icon name="link" :size="12" />硬链接 ×{{ item.nlink }}（已知其他路径 {{ item.aliases.length }} 条）
                    </span>
                  </div>
                  <div v-if="item.aliases?.length" class="sa-aliases">
                    <code v-for="alias in item.aliases" :key="alias">{{ alias }}</code>
                  </div>

                  <div v-if="item.refs?.length" class="sa-detail-section">
                    <div class="sa-detail-label">
                      <span>关联种子任务<em class="sa-sec-count">{{ item.refs.length }}</em></span>
                    </div>
                    <div class="sa-kv-card">
                      <div class="sa-task-row" v-for="r in item.refs" :key="r.uid + r.hash">
                        <div class="sa-task-line">
                          <span class="sa-site-chip">{{ shortSite(r.site) }}</span>
                          <strong class="sa-task-client">{{ r.client }}</strong>
                          <span v-if="item.size == null || (r.required && r.expected !== item.size)" class="sa-task-warn">
                            应有 {{ bytes(r.expected) }}
                          </span>
                          <span v-else-if="!r.required" class="sa-task-muted">{{ r.selected ? '暂不核对' : '未选择' }}</span>
                          <button
                            type="button"
                            class="sa-hash-btn"
                            :title="'点击复制完整哈希：' + r.hash"
                            :data-copied="copiedKey === 'afh:' + item.path + ':' + r.hash"
                            @click="copyField('afh:' + item.path + ':' + r.hash, r.hash)"
                          >
                            <code>{{ copiedKey === 'afh:' + item.path + ':' + r.hash ? '已复制哈希' : shortHash(r.hash) }}</code>
                            <Icon :name="copiedKey === 'afh:' + item.path + ':' + r.hash ? 'check' : 'copy'" :size="11" />
                          </button>
                        </div>
                        <div v-if="r.title" class="sa-task-title">{{ r.title }}</div>
                      </div>
                    </div>
                  </div>
                </div>
              </details>
            </div>
          </div>
        </div>

        <footer class="sa-explorer-foot">
          <span class="sa-page-info">
            {{ activeAssetSearch ? `搜索“${activeAssetSearch}”` : activeAssetView === 'torrents' ? '按种子合并辅种' : '按文件视图' }}{{ activeSortLabel ? ` · ${activeSortLabel}` : '' }}
            · 共 {{ countText(assetFiles.total) }} {{ activeAssetView === 'torrents' ? '个资源' : '个文件' }}{{ assetPages > 1 ? ` · 第 ${assetPage} / ${assetPages} 页` : '' }}
          </span>
          <div v-if="assetPages > 1" class="sa-page-btns">
            <button :disabled="assetPage <= 1" @click="queryAssets(assetPage - 1)">上一页</button>
            <button :disabled="assetPage >= assetPages" @click="queryAssets(assetPage + 1)">下一页</button>
          </div>
        </footer>
      </section>
    </div>
  </Panel>
</template>
