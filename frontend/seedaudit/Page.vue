<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import AuditLogModal from './AuditLogModal.vue'
import Icon from './Icon.vue'
import Instance from './Instance.vue'
import Panel from './Panel.vue'
import QuarantineModal from './QuarantineModal.vue'
import {
  HIGH_RISK_MISSING_BYTES,
  bytes,
  completenessText,
  completenessValue,
  copyText,
  countText,
  durationText,
  errorMessage,
  groupBadge,
  isHighRiskRecheck,
  labels,
  missingSummary,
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

// 顶层两大清晰视图：Tab 0 保种体检（残缺种子 / 无主文件 / 异常种子） vs Tab 1 保种资产（单站 / 多站 / 保护）
const tab = ref(0)
const root = ref('')
const error = ref('')
const loading = ref(false)
const confirm = ref('')
const showAllClients = ref(false)
const showLogs = ref(false)
const showQuarantine = ref(false)
const actionBusy = ref(false)
const pendingConfirm = shallowRef(null)
const includeExclusiveFiles = ref(false)

const selectedGroups = ref(new Set())
const selectedOrphans = ref(new Set())
const selectedAnomalies = ref(new Set())
const expandedIssues = ref(new Set())
const recheckedKeys = ref(new Set())
const actionNotice = shallowRef(null)

// Tab 0 · 保种体检状态（三类口径固定统一：残缺种子按种子、无主文件按资源目录、异常种子按异常项）
const issueCategory = ref(null)
const orphanFilter = ref('orphan')
const abnormalFilter = ref('abnormal')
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

const checkupKeys = ['broken', 'orphan', 'abnormal']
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
  const counts = {
    total: 0, shared: 0, normal: 0, missing: 0, mismatch: 0, broken: 0,
    review: 0, watch: 0, orphan: 0,
    abnormal: 0, duplicate: 0, dead: 0,
  }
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
const fileCount = computed(() => ['missing', 'mismatch', 'review', 'watch', 'normal', 'shared', 'protected']
  .reduce((n, k) => n + (totals.value[k] || 0), 0))

const brokenFileCount = computed(() => (totals.value.missing || 0) + (totals.value.mismatch || 0))
const orphanFileCount = computed(() => (totals.value.review || 0) + (totals.value.watch || 0))
const brokenCount = computed(() => groupTotals.value.broken || (brokenFileCount.value > 0 ? brokenFileCount.value : 0))
const orphanCount = computed(() => groupTotals.value.orphan || (orphanFileCount.value > 0 ? orphanFileCount.value : 0))
const abnormalCount = computed(() => groupTotals.value.abnormal || 0)
const checkupTotal = computed(() => brokenCount.value + orphanCount.value + abnormalCount.value)
const hasDangerIssue = computed(() => brokenFileCount.value > 0 || (groupTotals.value.dead || 0) > 0)

const defaultIssueKey = computed(() => {
  if (brokenCount.value > 0) return 'broken'
  if (orphanCount.value > 0) return 'orphan'
  if (abnormalCount.value > 0) return 'abnormal'
  return 'broken'
})
const activeIssueKey = computed(() => issueCategory.value ?? defaultIssueKey.value)
const issuePages = computed(() => Math.max(1, Math.ceil(issueFiles.value.total / 40)))
const canMutate = computed(() => Boolean(valid.value && !data.value?.running && !loading.value && !actionBusy.value))

const checkupCards = computed(() => {
  const abnormalSubParts = []
  if (groupTotals.value.dead) abnormalSubParts.push(`死种 ${countText(groupTotals.value.dead)}`)
  if (groupTotals.value.duplicate) abnormalSubParts.push(`重复 ${countText(groupTotals.value.duplicate)}`)
  return [
    {
      key: 'broken',
      label: '残缺种子',
      count: brokenCount.value,
      unit: '个种子',
      sub: brokenFileCount.value > 0 && brokenFileCount.value !== brokenCount.value
        ? `${countText(brokenFileCount.value)} 文件` : '',
      nonzero: brokenCount.value > 0 || brokenFileCount.value > 0,
      danger: brokenFileCount.value > 0,
    },
    {
      key: 'orphan',
      label: '无主文件',
      count: orphanCount.value,
      unit: '个资源',
      sub: orphanFileCount.value > 0 && orphanFileCount.value !== orphanCount.value
        ? `${countText(orphanFileCount.value)} 文件` : '',
      nonzero: orphanCount.value > 0 || orphanFileCount.value > 0,
      danger: false,
    },
    {
      key: 'abnormal',
      label: '异常种子',
      count: abnormalCount.value,
      unit: '项',
      sub: abnormalSubParts.join(' · '),
      nonzero: abnormalCount.value > 0,
      danger: (groupTotals.value.dead || 0) > 0,
    },
  ]
})

// 残缺种子勾选统计
const selectableBrokenGroups = computed(() => {
  if (activeIssueKey.value !== 'broken') return []
  return (issueFiles.value.rows || []).filter(g => g.tasks?.some(t => t.uid))
})
const selectedGroupRows = computed(() => selectableBrokenGroups.value.filter(g => selectedGroups.value.has(groupKey(g))))
const selectedTaskList = computed(() => dedupeTasks(selectedGroupRows.value.flatMap(g => activeGroupTasks(g))))
const selectedMissingBytes = computed(() => selectedGroupRows.value.reduce((sum, g) => sum + Number(g.missing_size || 0), 0))
const selectedHasHighRisk = computed(() =>
  selectedGroupRows.value.some(g => isHighRiskRecheck(g)) || selectedMissingBytes.value >= HIGH_RISK_MISSING_BYTES)
const selectedBrokenExclusive = computed(() => ({
  files: selectedGroupRows.value.reduce((s, g) => s + Number(g.exclusive_present_count || 0), 0),
  bytes: selectedGroupRows.value.reduce((s, g) => s + Number(g.exclusive_present_size || 0), 0),
  hardlinks: selectedGroupRows.value.reduce((s, g) => s + Number(g.hardlinked_count || 0), 0),
}))
const highCompleteCount = computed(() => selectableBrokenGroups.value.filter(g => completenessValue(g) >= 95).length)
const lowCompleteCount = computed(() => selectableBrokenGroups.value.filter(g => completenessValue(g) < 95).length)

// 无主文件勾选统计
const orphanRows = computed(() => activeIssueKey.value === 'orphan' ? (issueFiles.value.rows || []) : [])
const selectedOrphanRows = computed(() => orphanRows.value.filter(r => selectedOrphans.value.has(orphanRowKey(r))))
const selectedOrphanStats = computed(() => ({
  files: selectedOrphanRows.value.reduce((s, r) => s + Number(r.file_count || 0), 0),
  bytes: selectedOrphanRows.value.reduce((s, r) => s + Number(r.total_size || 0), 0),
  companions: selectedOrphanRows.value.reduce((s, r) => s + Number(r.companion_count || 0), 0),
  hasFresh: selectedOrphanRows.value.some(r => r.age_state !== 'ready'),
}))
const wholeDirOrphanCount = computed(() =>
  activeIssueKey.value === 'orphan' ? orphanRows.value.filter(r => r.whole_dir).length : 0)
const hasBothOrphanAges = computed(() => (totals.value.review || 0) > 0 && (totals.value.watch || 0) > 0)

// 异常种子勾选统计
const selectableAnomalies = computed(() => {
  if (activeIssueKey.value !== 'abnormal') return []
  return (issueFiles.value.rows || []).filter(item =>
    (item.kind === 'dead' || item.kind === 'duplicate') && anomalyActionTargets(item).length > 0)
})
const selectedAnomalyRows = computed(() => selectableAnomalies.value.filter(a => selectedAnomalies.value.has(anomalyKey(a))))
const selectedAnomalyTargets = computed(() => dedupeTasks(selectedAnomalyRows.value.flatMap(a => anomalyActionTargets(a))))
const selectedAnomalyExclusive = computed(() => {
  const deadSole = selectedAnomalyRows.value.filter(a => a.kind === 'dead' && a.is_sole_seed)
  return {
    files: deadSole.reduce((s, a) => s + Number(a.exclusive_present_count || 0), 0),
    bytes: deadSole.reduce((s, a) => s + Number(a.exclusive_present_size || 0), 0),
    hardlinks: deadSole.reduce((s, a) => s + Number(a.hardlinked_count || 0), 0),
  }
})
const deadSelectableCount = computed(() => selectableAnomalies.value.filter(a => a.kind === 'dead').length)
const dupSelectableCount = computed(() => selectableAnomalies.value.filter(a => a.kind === 'duplicate').length)
const abnormalSubtypesCount = computed(() =>
  Number((groupTotals.value.dead || 0) > 0) + Number((groupTotals.value.duplicate || 0) > 0))

// 保种资产台账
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
  if (activeIssueKey.value !== 'broken') return map
  for (const g of issueFiles.value.rows || []) {
    map[g.root + ':' + g.gid] = splitGroupFiles(g.issues?.length ? g.issues : g.files, g.root)
  }
  return map
})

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
      sub: data.value.report.at ? '配置已变更，点击右侧按钮开始新一轮体检。' : '配置就绪，点击右侧按钮开始体检下载任务与本地文件。',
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
  if (checkupTotal.value > 0) {
    const nonZero = [
      brokenCount.value > 0 ? `残缺种子 ${countText(brokenCount.value)}` : '',
      orphanCount.value > 0 ? `无主文件 ${countText(orphanCount.value)}` : '',
      abnormalCount.value > 0 ? `异常种子 ${countText(abnormalCount.value)}` : '',
    ].filter(Boolean)
    const title = nonZero.length === 1
      ? (brokenCount.value > 0
          ? `发现 ${countText(brokenCount.value)} 个残缺种子`
          : orphanCount.value > 0
            ? `发现 ${countText(orphanCount.value)} 项无主文件`
            : `发现 ${countText(abnormalCount.value)} 个异常种子`)
      : `发现 ${countText(checkupTotal.value)} 项待处理问题`
    return {
      tone: hasDangerIssue.value ? 'danger' : 'warn',
      icon: 'alert',
      title,
      sub: `上次巡检 ${timestamp(data.value.report.at)} · ${nonZero.join(' · ')}`,
    }
  }
  return {
    tone: 'ok',
    icon: 'shieldCheck',
    title: blockedRoots.value.length ? '部分目录已核对' : '保种状态健康',
    sub: `上次巡检 ${timestamp(data.value.report.at)} · 未发现残缺种子、无主文件或异常种子`,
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
  const miss = missingSummary(group)
  if (miss) parts.push(miss)
  if (group.clients?.length) parts.push(group.clients.join(' / '))
  if (group.sites?.length) {
    const shown = group.sites.slice(0, 3).map(shortSite)
    if (group.sites.length > 3) shown.push(`+${group.sites.length - 3}`)
    parts.push(shown.join(' · '))
  }
  parts.push(`${countText(group.file_count)} 个文件`)
  return parts.join(' · ')
}

function orphanSubtitle(item) {
  const parts = [`${countText(item.file_count)} 个文件`]
  if (item.kind === 'dir') {
    parts.push(item.whole_dir ? '整目录无种' : `同目录有 ${countText(item.active_in_dir)} 个保种文件`)
  } else {
    parts.push('根目录单文件')
  }
  if (item.companion_count > 0) parts.push(`含 ${countText(item.companion_count)} 个伴生文件`)
  if (item.hardlink_in_dir > 0) parts.push(`含 ${countText(item.hardlink_in_dir)} 个硬链接(保留)`)
  return parts.join(' · ')
}

function anomalySubtitle(item) {
  if (item.kind === 'duplicate') {
    return `${shortSite(item.site)} · 同哈希在 ${item.task_count} 台下载器重复挂种`
  }
  const t = item.task || {}
  return `${t.client || ''} · ${shortSite(item.site)} · ${item.message || ''}`
}

function taskStatsText(t) {
  const parts = []
  if (t?.seeding_time > 0) parts.push(`做种 ${durationText(t.seeding_time)}`)
  else if (t?.added_at > 0) parts.push('做种 < 1 小时')
  if (t?.uploaded > 0) parts.push(`上传 ${bytes(t.uploaded)}`)
  if (t?.ratio > 0) parts.push(`分享率 ${t.ratio}`)
  if (!parts.length && t?.files) parts.push(`${countText(t.files)} 文件`)
  return parts.join(' · ')
}

function clearIssueInteractive() {
  pendingConfirm.value = null
  includeExclusiveFiles.value = false
  selectedGroups.value = new Set()
  selectedOrphans.value = new Set()
  selectedAnomalies.value = new Set()
  expandedIssues.value = new Set()
}

function switchTab(nextTab) {
  tab.value = nextTab
  pendingConfirm.value = null
  if (!valid.value) return
  if (nextTab === 0 && checkupTotal.value > 0) queryIssues(1)
  if (nextTab === 1) queryAssets(1)
}

function selectIssueCategory(key) {
  issueCategory.value = key
  orphanFilter.value = 'orphan'
  abnormalFilter.value = 'abnormal'
  clearIssueInteractive()
  queryIssues(1)
}

function setOrphanFilter(next) {
  if (orphanFilter.value === next) return
  orphanFilter.value = next
  clearIssueInteractive()
  queryIssues(1)
}

function setAbnormalFilter(next) {
  if (abnormalFilter.value === next) return
  abnormalFilter.value = next
  clearIssueInteractive()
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

function groupKey(group) {
  return `${group?.root || ''}:${group?.gid || ''}`
}

function orphanRowKey(item) {
  return item?.oid ? `${item.root}:${item.oid}` : String(item?.path || '')
}

function anomalyKey(item) {
  return `${item?.root || ''}:${item?.aid || ''}`
}

function taskKey(item) {
  return `${item?.uid || ''}:${String(item?.hash || '').toLowerCase()}`
}

function isTaskRechecked(item) {
  return recheckedKeys.value.has(taskKey(item))
}

function activeGroupTasks(group) {
  return (group?.tasks || []).filter(t => t?.uid && t?.hash)
}

function anomalyActionTargets(item) {
  if (!item) return []
  if (item.kind === 'dead') {
    return item.task?.uid && item.task?.hash ? [item.task] : []
  }
  if (item.kind === 'duplicate') {
    return (item.remove_targets || []).filter(t => t?.uid && t?.hash)
  }
  return []
}

function isAffectedRef(item, refItem) {
  return Boolean(refItem?.uid && refItem?.hash && refItem.required && (item.size == null || refItem.expected !== item.size))
}

function affectedRefs(item) {
  return (item?.refs || []).filter(r => isAffectedRef(item, r))
}

function fileMissingBytes(item, refItem) {
  const expected = Number(refItem?.expected || 0)
  return item?.size == null ? expected : Math.max(0, expected - Number(item.size || 0))
}

function isFileRefHighRisk(item, refItem) {
  return fileMissingBytes(item, refItem) >= HIGH_RISK_MISSING_BYTES
}

function dedupeTasks(list) {
  const seen = new Set()
  const targets = []
  for (const t of list || []) {
    if (!t?.uid || !t?.hash) continue
    const key = taskKey(t)
    if (seen.has(key)) continue
    seen.add(key)
    targets.push({
      uid: t.uid,
      hash: t.hash,
      client: t.client || '',
      title: t.title || '',
      site: t.site || '',
    })
  }
  return targets
}

function toggleIssueExpand(key) {
  const next = new Set(expandedIssues.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedIssues.value = next
}

function toggleGroupSelect(group) {
  const key = groupKey(group)
  const next = new Set(selectedGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedGroups.value = next
  pendingConfirm.value = null
}

function selectBrokenBy(predicate) {
  selectedGroups.value = new Set(selectableBrokenGroups.value.filter(predicate).map(groupKey))
  pendingConfirm.value = null
}

function clearBrokenSelection() {
  selectedGroups.value = new Set()
  pendingConfirm.value = null
}

function toggleOrphanSelect(item) {
  const key = orphanRowKey(item)
  const next = new Set(selectedOrphans.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedOrphans.value = next
  pendingConfirm.value = null
}

function selectOrphansBy(predicate) {
  selectedOrphans.value = new Set(orphanRows.value.filter(predicate).map(orphanRowKey))
  pendingConfirm.value = null
}

function clearOrphanSelection() {
  selectedOrphans.value = new Set()
  pendingConfirm.value = null
}

function toggleAnomalySelect(item) {
  const key = anomalyKey(item)
  const next = new Set(selectedAnomalies.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedAnomalies.value = next
  pendingConfirm.value = null
}

function selectAnomaliesBy(predicate) {
  selectedAnomalies.value = new Set(selectableAnomalies.value.filter(predicate).map(anomalyKey))
  pendingConfirm.value = null
}

function clearAnomalySelection() {
  selectedAnomalies.value = new Set()
  pendingConfirm.value = null
}

function selectedCleanPayload() {
  return { orphan_ids: selectedOrphanRows.value.map(r => ({ root: r.root, oid: r.oid })), include_companions: true, root: root.value }
}

async function submitTaskAction(endpoint, targets, quarantineExclusive = false) {
  if (!canMutate.value || !targets.length) return
  actionBusy.value = true
  pendingConfirm.value = null
  const carryFiles = Boolean(quarantineExclusive)
  includeExclusiveFiles.value = false
  actionNotice.value = null
  const isRemove = endpoint === 'remove_tasks'
  const prevExpandedKeys = new Set(expandedIssues.value)
  const prevExpandedBrokenTitles = new Set(
    activeIssueKey.value === 'broken'
      ? (issueFiles.value.rows || []).filter(g => prevExpandedKeys.has(groupKey(g))).map(g => `${g.root}:${g.title}`)
      : [],
  )
  try {
    const body = isRemove
      ? { targets, quarantine_exclusive: carryFiles, root: root.value }
      : { targets, root: root.value }
    const res = await request(props, endpoint, {}, 'post', controller.signal, body)
    if (endpoint === 'recheck') {
      const next = new Set(recheckedKeys.value)
      for (const entry of res.results || []) {
        if (entry.ok) next.add(taskKey(entry))
      }
      recheckedKeys.value = next
      if (data.value) {
        data.value = {
          ...data.value,
          audit_count: (data.value.audit_count || 0) + (res.requested || 0),
        }
      }
    } else if (isRemove) {
      data.value = await request(props, 'status', {}, 'get', controller.signal)
      if (valid.value && checkupTotal.value > 0) {
        await queryIssues(issuePage.value, { keepKeys: prevExpandedKeys, keepTitles: prevExpandedBrokenTitles })
      } else {
        clearIssueInteractive()
        issueFiles.value = { total: 0, rows: [] }
      }
      if (tab.value === 1 && valid.value) await queryAssets(assetPage.value)
    }
    if (res.failed === 0) {
      const extra = res.quarantined_count > 0
        ? `，并顺带将 ${countText(res.quarantined_count)} 个独占文件（${bytes(res.quarantined_bytes || 0)}）移入回收站`
        : ''
      actionNotice.value = {
        tone: 'ok',
        showQuarantine: res.quarantined_count > 0,
        text: isRemove
          ? `已从下载器移除 ${countText(res.succeeded)} 个种子${extra}，体检列表与统计已即时更新。`
          : `已向下载器发起 ${countText(res.succeeded)} 个种子的校验修复，校验完成后请点「立即巡检」核验。`,
      }
    } else if (res.succeeded > 0) {
      actionNotice.value = {
        tone: 'warn',
        showQuarantine: res.quarantined_count > 0,
        text: isRemove
          ? `已移除 ${countText(res.succeeded)} 个种子，另有 ${countText(res.failed)} 个失败，可查看操作记录。`
          : `已发起 ${countText(res.succeeded)} 个种子校验，另有 ${countText(res.failed)} 个失败，可查看操作记录。`,
      }
    } else {
      actionNotice.value = {
        tone: 'danger',
        text: res.results?.[0]?.message || (isRemove ? '移除种子未成功，请查看操作记录。' : '校验修复未成功，请查看操作记录。'),
      }
    }
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      actionNotice.value = {
        tone: 'danger',
        text: errorMessage(err, isRemove ? '无法移除种子，请检查下载器状态。' : '无法发起校验，请检查下载器状态。'),
      }
    }
  } finally {
    actionBusy.value = false
  }
}

function requestRecheck(confirmId, list, highRisk = false, missingBytes = 0) {
  const targets = dedupeTasks(list)
  if (!targets.length || !canMutate.value) return
  if (highRisk && pendingConfirm.value?.id !== confirmId) {
    const sizeText = missingBytes > 0 ? `缺失约 ${bytes(missingBytes)}` : '缺失比例较大'
    pendingConfirm.value = {
      id: confirmId,
      kind: 'recheck',
      note: `${sizeText}，运行中的种子校验后可能自动重新下载，确认继续校验？`,
    }
    return
  }
  submitTaskAction('recheck', targets, false)
}

function requestRemove(confirmId, list, exclusive = null) {
  const targets = dedupeTasks(list)
  if (!targets.length || !canMutate.value) return
  if (pendingConfirm.value?.id !== confirmId) {
    includeExclusiveFiles.value = false
    const exFiles = Number(exclusive?.files || 0)
    const exBytes = Number(exclusive?.bytes || 0)
    const exHard = Number(exclusive?.hardlinks || 0)
    pendingConfirm.value = {
      id: confirmId,
      kind: 'remove',
      note: `将从下载器移除 ${countText(targets.length)} 个种子任务（默认保留本地文件），确认移除？`,
      exclusiveLabel: exFiles > 0
        ? `同时将仅此任务独占的 ${countText(exFiles)} 个残余文件（${bytes(exBytes)}）移入回收站（可还原${exHard > 0 ? `，另 ${exHard} 个硬链接自动保留` : ''}）`
        : '',
    }
    return
  }
  submitTaskAction('remove_tasks', targets, includeExclusiveFiles.value)
}

async function submitClean(payload) {
  if (!canMutate.value) return
  actionBusy.value = true
  pendingConfirm.value = null
  actionNotice.value = null
  const prevExpandedKeys = new Set(expandedIssues.value)
  try {
    const res = await request(props, 'clean', {}, 'post', controller.signal, { mode: 'quarantine', ...payload })
    data.value = await request(props, 'status', {}, 'get', controller.signal)
    if (valid.value && checkupTotal.value > 0) {
      await queryIssues(issuePage.value, { keepKeys: prevExpandedKeys })
    } else {
      clearIssueInteractive()
      issueFiles.value = { total: 0, rows: [] }
    }
    if (res.failed === 0) {
      actionNotice.value = {
        tone: 'ok',
        showQuarantine: true,
        text: `已将 ${countText(res.succeeded)} 个无主文件（${bytes(res.freed_bytes || 0)}）移入回收站并清理空目录，随时可一键还原或清空。`,
      }
    } else if (res.succeeded > 0) {
      actionNotice.value = {
        tone: 'warn',
        showQuarantine: true,
        text: `已移入回收站 ${countText(res.succeeded)} 个文件，另有 ${countText(res.failed)} 个保护跳过（${res.results.find(r => !r.ok)?.message || '请查看操作记录'}）。`,
      }
    } else {
      actionNotice.value = {
        tone: 'danger',
        text: res.results?.[0]?.message || '移入回收站未执行，请查看操作记录。',
      }
    }
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      actionNotice.value = {
        tone: 'danger',
        text: errorMessage(err, '移入回收站失败，请检查挂载与权限。'),
      }
    }
  } finally {
    actionBusy.value = false
  }
}

function requestRecycle(confirmId, payload, fileNum, byteNum, hasFresh = false, companionNum = 0) {
  if (!canMutate.value) return
  if (pendingConfirm.value?.id !== confirmId) {
    const extra = []
    if (companionNum > 0) extra.push(`连带同目录 ${countText(companionNum)} 个伴生元数据/缓存`)
    if (hasFresh) extra.push('含新发现文件，请确认当前未在辅种')
    const suffix = extra.length ? `（${extra.join('；')}）` : ''
    pendingConfirm.value = {
      id: confirmId,
      kind: 'quarantine',
      note: `实时复核后将把 ${countText(fileNum)} 个文件（${bytes(byteNum)}）移入回收站并清掉空目录${suffix}，随时可还原，确认？`,
    }
    return
  }
  submitClean(payload)
}

async function onQuarantineChanged() {
  try {
    data.value = await request(props, 'status', {}, 'get', controller.signal)
  } catch {}
}

function stripDirPrefix(fullPath, dirPath, fallbackRoot) {
  const base = dirPath || fallbackRoot || ''
  if (base && fullPath.startsWith(base + '/')) return fullPath.slice(base.length + 1)
  if (fallbackRoot && fullPath.startsWith(fallbackRoot + '/')) return fullPath.slice(fallbackRoot.length + 1)
  return fullPath
}

function queryCategoryForIssues() {
  if (activeIssueKey.value === 'orphan') return orphanFilter.value
  if (activeIssueKey.value === 'abnormal') return abnormalFilter.value
  return 'broken'
}

async function queryIssues(page = 1, opts = {}) {
  const version = ++issueSerial
  const targetPage = Math.max(1, page)
  issuePage.value = targetPage
  clearIssueInteractive()
  issueFiles.value = { total: 0, rows: [] }
  if (!valid.value || checkupTotal.value === 0) return
  try {
    const response = await request(props, 'files', {
      root: root.value,
      number: targetPage,
      category: queryCategoryForIssues(),
      view: 'torrents',
    }, 'get', controller.signal)
    if (version !== issueSerial) return
    if (response.stale) { data.value = { ...data.value, stale: true }; return }
    if (targetPage > 1 && response.total > 0 && !(response.rows || []).length) {
      await queryIssues(targetPage - 1, opts)
      return
    }
    issueFiles.value = response
    if (opts.keepKeys?.size || opts.keepTitles?.size) {
      const nextExpanded = new Set()
      for (const row of response.rows || []) {
        if (activeIssueKey.value === 'broken') {
          const k = groupKey(row)
          if (opts.keepKeys?.has(k) || opts.keepTitles?.has(`${row.root}:${row.title}`)) nextExpanded.add(k)
        } else if (activeIssueKey.value === 'orphan') {
          const k = orphanRowKey(row)
          if (opts.keepKeys?.has(k)) nextExpanded.add(k)
        } else if (activeIssueKey.value === 'abnormal') {
          const k = anomalyKey(row)
          if (opts.keepKeys?.has(k)) nextExpanded.add(k)
        }
      }
      expandedIssues.value = nextExpanded
    }
  } catch {
    if (version === issueSerial) error.value = '无法加载体检明细，请刷新。'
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
    if (action === 'scan') {
      clearIssueInteractive()
      recheckedKeys.value = new Set()
      actionNotice.value = null
    }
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
      if (action === 'scan') {
        issueCategory.value = null
        orphanFilter.value = 'orphan'
        abnormalFilter.value = 'abnormal'
      }
      if (valid.value) {
        if (checkupTotal.value > 0) await queryIssues(1)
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
      <button v-if="data && configured" type="button" class="sa-plain sa-tool-btn" @click="showQuarantine = true">
        <Icon name="archive" :size="15" />回收站
        <span v-if="data.quarantine_count > 0" class="sa-tool-badge">{{ countText(data.quarantine_count) }}</span>
      </button>
      <button v-if="data && configured" type="button" class="sa-plain sa-tool-btn" @click="showLogs = true">
        <Icon name="history" :size="15" />记录
        <span v-if="data.audit_count > 0" class="sa-tool-badge">{{ countText(data.audit_count) }}</span>
      </button>
      <button v-if="show_switch && configured" class="sa-plain sa-tool-btn" @click="emit('switch')">
        <Icon name="tune" :size="16" />设置
      </button>
    </template>
    <template #overlay>
      <AuditLogModal v-if="showLogs" :api="props.api" :plugin-id="props.pluginId" @close="showLogs = false" />
      <QuarantineModal
        v-if="showQuarantine"
        :api="props.api"
        :plugin-id="props.pluginId"
        @close="showQuarantine = false"
        @changed="onQuarantineChanged"
      />
    </template>

    <!-- 顶层两大视图：保种体检 vs 保种资产 -->
    <div v-if="data && configured && valid" class="sa-tabs-wrap">
      <nav aria-label="巡检视图" class="sa-tabs">
        <button type="button" :aria-pressed="tab === 0" @click="switchTab(0)">
          <Icon name="shieldCheck" :size="15" />保种体检
          <span v-if="checkupTotal > 0" class="sa-tab-dot" :data-danger="hasDangerIssue">{{ countText(checkupTotal) }}</span>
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
      <div v-if="actionNotice" class="sa-notice-bar" :data-tone="actionNotice.tone" role="status">
        <Icon :name="actionNotice.tone === 'ok' ? 'check' : 'alert'" :size="15" />
        <span class="sa-notice-text">{{ actionNotice.text }}</span>
        <button v-if="actionNotice.showQuarantine" type="button" class="sa-plain sa-inline-link" @click="showQuarantine = true">打开回收站</button>
        <button type="button" class="sa-plain sa-inline-link" @click="showLogs = true">查看记录</button>
        <button type="button" class="sa-plain sa-notice-close" aria-label="关闭提示" @click="actionNotice = null">
          <Icon name="close" :size="14" />
        </button>
      </div>
      <div v-if="!data && !error" class="sa-empty" role="status">正在读取巡检状态…</div>

      <!-- 未配置 / 重置后的欢迎引导页 -->
      <div v-else-if="data && !configured" class="sa-stack">
        <div class="sa-card sa-onboard">
          <div class="sa-onboard-emblem"><Icon name="scan" :size="26" /></div>
          <h3>开始第一次保种体检</h3>
          <p class="sa-onboard-desc">核对下载任务与本地文件，一键排查残缺种子、无主残留文件、重复挂种与失效死种，并支持回收站安全清理。</p>
          <div class="sa-onboard-steps" aria-hidden="true">
            <span><i>1</i>选择保种目录</span>
            <Icon name="right" :size="13" />
            <span><i>2</i>确认保种下载器</span>
            <Icon name="right" :size="13" />
            <span><i>3</i>开始体检治理</span>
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

      <!-- Tab 0：保种体检 -->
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

        <!-- 卡片 2：巡检下载器（位置固定在上半区） -->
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

        <!-- 卡片 3：体检结果（3 格等宽：残缺种子 / 无主文件 / 异常种子） -->
        <div v-if="valid" class="sa-card sa-check-card">
          <div class="sa-clients-head">
            <div class="sa-clients-head-left">
              <strong>体检结果</strong>
              <span class="sa-check-badge" :data-state="hasDangerIssue ? 'danger' : checkupTotal > 0 ? 'warn' : 'ok'">
                <Icon :name="checkupTotal === 0 ? 'check' : 'alert'" :size="12" />
                {{ checkupTotal === 0 ? '全部正常' : `${countText(checkupTotal)} 项待处理` }}
              </span>
            </div>
            <button type="button" class="sa-plain sa-inline-link" @click="switchTab(1)">
              查看保种资产 →
            </button>
          </div>

          <template v-if="checkupTotal === 0">
            <div class="sa-health-grid">
              <div v-for="key in checkupKeys" :key="key" class="sa-health-cell">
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
              <span class="sa-foot-note">无残缺种子、无主残留或异常种子</span>
            </div>
          </template>

          <template v-else>
            <div class="sa-health-grid is-interactive" role="group" aria-label="体检问题分类">
              <button
                v-for="card in checkupCards"
                :key="card.key"
                type="button"
                class="sa-health-cell is-btn"
                :data-kind="card.key"
                :data-nonzero="card.nonzero"
                :aria-pressed="activeIssueKey === card.key"
                @click="selectIssueCategory(card.key)"
              >
                <div class="sa-health-cell-top">
                  <i class="sa-dot" :data-kind="card.nonzero ? (card.danger ? 'broken' : card.key) : 'ok'" />
                  <span>{{ card.label }}</span>
                  <small v-if="card.sub" class="sa-health-sub">{{ card.sub }}</small>
                </div>
                <div class="sa-health-val">
                  <strong
                    class="sa-health-num"
                    :data-kind="card.key"
                    :data-nonzero="card.nonzero"
                    :data-danger="card.danger"
                  >{{ countText(card.count) }}</strong>
                  <span class="sa-health-unit">{{ card.unit }}</span>
                </div>
              </button>
            </div>

            <!-- 分类明细工具栏 -->
            <div class="sa-issue-subbar">
              <div class="sa-issue-subbar-left">
                <span>{{ labels[activeIssueKey] }}</span>

                <!-- 残缺种子快捷选 -->
                <div v-if="activeIssueKey === 'broken' && selectableBrokenGroups.length" class="sa-quick-picks">
                  <button v-if="highCompleteCount" type="button" class="sa-pick-btn" @click="selectBrokenBy(g => completenessValue(g) >= 95)">
                    选 ≥95% ({{ highCompleteCount }})
                  </button>
                  <button v-if="lowCompleteCount" type="button" class="sa-pick-btn" @click="selectBrokenBy(g => completenessValue(g) < 95)">
                    选 &lt;95% ({{ lowCompleteCount }})
                  </button>
                  <button type="button" class="sa-pick-btn" @click="selectBrokenBy(() => true)">全选本页</button>
                </div>

                <!-- 无主文件筛选与快捷选 -->
                <template v-else-if="activeIssueKey === 'orphan'">
                  <div v-if="hasBothOrphanAges" class="sa-subfilter" role="group" aria-label="按发现时间筛选">
                    <button type="button" :aria-pressed="orphanFilter === 'orphan'" @click="setOrphanFilter('orphan')">全部</button>
                    <button type="button" :aria-pressed="orphanFilter === 'review'" @click="setOrphanFilter('review')">长期无种</button>
                    <button type="button" :aria-pressed="orphanFilter === 'watch'" @click="setOrphanFilter('watch')">新发现</button>
                  </div>
                  <div v-if="orphanRows.length" class="sa-quick-picks">
                    <button v-if="wholeDirOrphanCount" type="button" class="sa-pick-btn" @click="selectOrphansBy(r => r.whole_dir)">
                      选整目录 ({{ wholeDirOrphanCount }})
                    </button>
                    <button type="button" class="sa-pick-btn" @click="selectOrphansBy(() => true)">全选本页</button>
                  </div>
                </template>

                <!-- 异常种子筛选与快捷选 -->
                <template v-else-if="activeIssueKey === 'abnormal'">
                  <div v-if="abnormalSubtypesCount > 1" class="sa-subfilter" role="group" aria-label="按异常类型筛选">
                    <button type="button" :aria-pressed="abnormalFilter === 'abnormal'" @click="setAbnormalFilter('abnormal')">全部</button>
                    <button v-if="groupTotals.dead" type="button" :aria-pressed="abnormalFilter === 'dead'" @click="setAbnormalFilter('dead')">失效死种</button>
                    <button v-if="groupTotals.duplicate" type="button" :aria-pressed="abnormalFilter === 'duplicate'" @click="setAbnormalFilter('duplicate')">重复挂种</button>
                  </div>
                  <div v-if="selectableAnomalies.length" class="sa-quick-picks">
                    <button v-if="deadSelectableCount" type="button" class="sa-pick-btn" @click="selectAnomaliesBy(a => a.kind === 'dead')">
                      选全部死种 ({{ deadSelectableCount }})
                    </button>
                    <button v-if="dupSelectableCount" type="button" class="sa-pick-btn" @click="selectAnomaliesBy(a => a.kind === 'duplicate')">
                      选全部重复 ({{ dupSelectableCount }})
                    </button>
                  </div>
                </template>
              </div>
            </div>

            <!-- 批量操作栏 1：残缺种子 -->
            <div v-if="activeIssueKey === 'broken' && selectedGroupRows.length" class="sa-batch-bar">
              <div class="sa-batch-main">
                <span class="sa-batch-summary">
                  已选 <strong>{{ selectedGroupRows.length }}</strong> 项（{{ selectedTaskList.length }} 个任务 · 缺 {{ bytes(selectedMissingBytes) }}）
                </span>
                <button type="button" class="sa-plain sa-act-cancel" @click="clearBrokenSelection">清空</button>
                <div class="sa-batch-actions">
                  <button
                    type="button"
                    class="sa-act-btn"
                    :disabled="!canMutate || !selectedTaskList.length"
                    @click="requestRecheck('batch-recheck', selectedTaskList, selectedHasHighRisk, selectedMissingBytes)"
                  >
                    <Icon name="refresh" :size="12" />{{ actionBusy ? '处理中…' : '校验已选' }}
                  </button>
                  <button
                    type="button"
                    class="sa-act-btn is-danger"
                    :disabled="!canMutate || !selectedTaskList.length"
                    @click="requestRemove('batch-remove', selectedTaskList, selectedBrokenExclusive)"
                  >
                    <Icon name="trash" :size="12" />移除已选种子
                  </button>
                </div>
              </div>
              <div v-if="pendingConfirm?.id === 'batch-recheck' || pendingConfirm?.id === 'batch-remove'" class="sa-confirm-strip" :data-kind="pendingConfirm.kind">
                <Icon name="alert" :size="13" />
                <span>{{ pendingConfirm.note }}</span>
                <div class="sa-confirm-btns">
                  <button
                    type="button"
                    class="sa-act-btn"
                    :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                    :data-confirm="pendingConfirm.kind === 'recheck'"
                    :disabled="!canMutate"
                    @click="pendingConfirm.kind === 'remove' ? requestRemove('batch-remove', selectedTaskList, selectedBrokenExclusive) : requestRecheck('batch-recheck', selectedTaskList, selectedHasHighRisk, selectedMissingBytes)"
                  >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                  <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                </div>
                <label v-if="pendingConfirm.kind === 'remove' && pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                  <input type="checkbox" v-model="includeExclusiveFiles" />
                  <span>{{ pendingConfirm.exclusiveLabel }}</span>
                </label>
              </div>
            </div>

            <!-- 批量操作栏 2：无主文件 -->
            <div v-if="activeIssueKey === 'orphan' && selectedOrphanRows.length" class="sa-batch-bar">
              <div class="sa-batch-main">
                <span class="sa-batch-summary">
                  已选 <strong>{{ selectedOrphanRows.length }}</strong> 项（{{ countText(selectedOrphanStats.files) }} 个文件 · {{ bytes(selectedOrphanStats.bytes) }}）
                </span>
                <button type="button" class="sa-plain sa-act-cancel" @click="clearOrphanSelection">清空</button>
                <div class="sa-batch-actions">
                  <button
                    type="button"
                    class="sa-act-btn"
                    :disabled="!canMutate"
                    @click="requestRecycle('batch-recycle', selectedCleanPayload(), selectedOrphanStats.files, selectedOrphanStats.bytes, selectedOrphanStats.hasFresh, selectedOrphanStats.companions)"
                  >
                    <Icon name="archive" :size="12" />{{ actionBusy ? '处理中…' : '移入回收站' }}
                  </button>
                </div>
              </div>
              <div v-if="pendingConfirm?.id === 'batch-recycle'" class="sa-confirm-strip" data-kind="quarantine">
                <Icon name="alert" :size="13" />
                <span>{{ pendingConfirm.note }}</span>
                <div class="sa-confirm-btns">
                  <button
                    type="button"
                    class="sa-act-btn"
                    :disabled="!canMutate"
                    @click="requestRecycle('batch-recycle', selectedCleanPayload(), selectedOrphanStats.files, selectedOrphanStats.bytes, selectedOrphanStats.hasFresh, selectedOrphanStats.companions)"
                  >确认移入回收站</button>
                  <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                </div>
              </div>
            </div>

            <!-- 批量操作栏 3：异常种子 -->
            <div v-if="activeIssueKey === 'abnormal' && selectedAnomalyRows.length" class="sa-batch-bar">
              <div class="sa-batch-main">
                <span class="sa-batch-summary">
                  已选 <strong>{{ selectedAnomalyRows.length }}</strong> 项（将移除 {{ selectedAnomalyTargets.length }} 个冗余/失效任务）
                </span>
                <button type="button" class="sa-plain sa-act-cancel" @click="clearAnomalySelection">清空</button>
                <div class="sa-batch-actions">
                  <button
                    type="button"
                    class="sa-act-btn is-danger"
                    :disabled="!canMutate || !selectedAnomalyTargets.length"
                    @click="requestRemove('batch-anom-remove', selectedAnomalyTargets, selectedAnomalyExclusive)"
                  >
                    <Icon name="trash" :size="12" />{{ actionBusy ? '处理中…' : '移除已选种子' }}
                  </button>
                </div>
              </div>
              <div v-if="pendingConfirm?.id === 'batch-anom-remove'" class="sa-confirm-strip" data-kind="remove">
                <Icon name="alert" :size="13" />
                <span>{{ pendingConfirm.note }}</span>
                <div class="sa-confirm-btns">
                  <button
                    type="button"
                    class="sa-act-btn is-danger"
                    :disabled="!canMutate"
                    @click="requestRemove('batch-anom-remove', selectedAnomalyTargets, selectedAnomalyExclusive)"
                  >确认移除</button>
                  <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                </div>
                <label v-if="pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                  <input type="checkbox" v-model="includeExclusiveFiles" />
                  <span>{{ pendingConfirm.exclusiveLabel }}</span>
                </label>
              </div>
            </div>

            <!-- 主列表容器 -->
            <div class="sa-issue-body">
              <div v-if="!issueFiles.rows.length" class="sa-empty sa-empty-compact">当前分类下暂无待处理项目</div>

              <!-- 视图 A：残缺种子（固定按种子） -->
              <div v-else-if="activeIssueKey === 'broken'" class="sa-file-scroll">
                <div class="sa-file-list">
                  <div
                    v-for="group in issueFiles.rows"
                    :key="groupKey(group)"
                    class="sa-file sa-file-selectable"
                    :data-selected="selectedGroups.has(groupKey(group))"
                    :data-open="expandedIssues.has(groupKey(group))"
                  >
                    <div class="sa-file-head-bar">
                      <label class="sa-check-cell" title="勾选该种子">
                        <input
                          type="checkbox"
                          class="sa-row-check"
                          :checked="selectedGroups.has(groupKey(group))"
                          :disabled="!group.tasks?.some(t => t.uid)"
                          @change="toggleGroupSelect(group)"
                        />
                      </label>
                      <button
                        type="button"
                        class="sa-file-head sa-file-toggle"
                        :title="group.title"
                        :aria-expanded="expandedIssues.has(groupKey(group))"
                        @click="toggleIssueExpand(groupKey(group))"
                      >
                        <Icon name="right" :size="13" class="sa-chevron" />
                        <span class="sa-tag" :data-kind="groupBadge(group).kind">{{ groupBadge(group).text }}</span>
                        <div class="sa-file-title">
                          <span class="sa-file-name">{{ group.title }}</span>
                          <small class="sa-file-dir">{{ groupSubtitle(group) }}</small>
                        </div>
                        <span class="sa-pct-pill" :data-risk="isHighRiskRecheck(group)">
                          完整 {{ completenessText(group) }}
                        </span>
                        <span class="sa-file-size">{{ bytes(group.total_size) }}</span>
                      </button>
                    </div>

                    <div v-if="expandedIssues.has(groupKey(group))" class="sa-file-detail">
                      <div v-if="issueGroupFilesMap[groupKey(group)]?.dir" class="sa-path-bar">
                        <span class="sa-path-kind"><Icon name="folder" :size="12" />目录</span>
                        <code class="sa-path-val">{{ issueGroupFilesMap[groupKey(group)].dir }}</code>
                        <button
                          type="button"
                          class="sa-copy-btn"
                          :data-copied="copiedKey === 'idir:' + groupKey(group)"
                          @click="copyField('idir:' + groupKey(group), issueGroupFilesMap[groupKey(group)].dir)"
                        >
                          <Icon :name="copiedKey === 'idir:' + groupKey(group) ? 'check' : 'copy'" :size="11" />
                          {{ copiedKey === 'idir:' + groupKey(group) ? '已复制' : '复制' }}
                        </button>
                      </div>

                      <div v-if="group.issues?.length" class="sa-detail-section">
                        <div class="sa-detail-label is-danger">
                          <span>异常文件<em class="sa-sec-count">{{ group.issues.length }}</em></span>
                          <span class="sa-issue-miss-note">缺失约 {{ bytes(group.missing_size || 0) }} · 完整度 {{ completenessText(group) }}</span>
                        </div>
                        <div class="sa-issue-list">
                          <div v-for="f in group.issues" :key="f.path" class="sa-issue-row">
                            <span class="sa-tag" :data-kind="f.category">{{ shortLabels[f.category] }}</span>
                            <code :title="f.path">{{ stripDirPrefix(f.path, issueGroupFilesMap[groupKey(group)]?.dir, group.root) }}</code>
                            <span class="sa-file-size">应有 {{ bytes(f.expected) }}</span>
                          </div>
                        </div>
                      </div>

                      <div class="sa-detail-section">
                        <div class="sa-detail-label">
                          <span>关联种子任务<em class="sa-sec-count">{{ group.task_count }}</em></span>
                          <div class="sa-task-btns">
                            <button
                              type="button"
                              class="sa-copy-btn"
                              :data-copied="copiedKey === 'iname:' + groupKey(group)"
                              title="复制种子名称（可直接粘贴到下载器搜索框）"
                              @click="copyField('iname:' + groupKey(group), group.title)"
                            >
                              <Icon :name="copiedKey === 'iname:' + groupKey(group) ? 'check' : 'copy'" :size="11" />
                              {{ copiedKey === 'iname:' + groupKey(group) ? '已复制名称' : '复制名称' }}
                            </button>
                            <template v-if="activeGroupTasks(group).length > 1">
                              <button
                                type="button"
                                class="sa-act-btn"
                                :disabled="!canMutate"
                                @click="requestRecheck('igrp-recheck:' + groupKey(group), activeGroupTasks(group), isHighRiskRecheck(group), group.missing_size)"
                              >
                                <Icon name="refresh" :size="11" />校验全部
                              </button>
                              <button
                                type="button"
                                class="sa-act-btn is-danger"
                                :disabled="!canMutate"
                                @click="requestRemove('igrp-remove:' + groupKey(group), activeGroupTasks(group), { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count })"
                              >
                                <Icon name="trash" :size="11" />移除全部
                              </button>
                            </template>
                          </div>
                        </div>

                        <div
                          v-if="pendingConfirm?.id === 'igrp-recheck:' + groupKey(group) || pendingConfirm?.id === 'igrp-remove:' + groupKey(group)"
                          class="sa-confirm-strip is-card"
                          :data-kind="pendingConfirm.kind"
                        >
                          <Icon name="alert" :size="13" />
                          <span>{{ pendingConfirm.note }}</span>
                          <div class="sa-confirm-btns">
                            <button
                              type="button"
                              class="sa-act-btn"
                              :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                              :data-confirm="pendingConfirm.kind === 'recheck'"
                              :disabled="!canMutate"
                              @click="pendingConfirm.kind === 'remove'
                                ? requestRemove('igrp-remove:' + groupKey(group), activeGroupTasks(group), { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count })
                                : requestRecheck('igrp-recheck:' + groupKey(group), activeGroupTasks(group), isHighRiskRecheck(group), group.missing_size)"
                            >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                            <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                          </div>
                          <label v-if="pendingConfirm.kind === 'remove' && pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                            <input type="checkbox" v-model="includeExclusiveFiles" />
                            <span>{{ pendingConfirm.exclusiveLabel }}</span>
                          </label>
                        </div>

                        <div class="sa-kv-card">
                          <div class="sa-task-row" v-for="t in group.tasks" :key="t.client + ':' + t.hash">
                            <div class="sa-task-line">
                              <span class="sa-site-chip">{{ shortSite(t.site) }}</span>
                              <strong class="sa-task-client">{{ t.client }}</strong>
                              <span class="sa-task-meta">{{ countText(t.files) }} 文件 · {{ bytes(t.expected) }}</span>
                              <div class="sa-task-btns">
                                <template v-if="t.uid">
                                  <button
                                    type="button"
                                    class="sa-act-btn"
                                    :data-done="isTaskRechecked(t)"
                                    :disabled="!canMutate"
                                    @click="requestRecheck('itask-recheck:' + groupKey(group) + ':' + taskKey(t), [t], isHighRiskRecheck(group), group.missing_size)"
                                  >
                                    <Icon :name="isTaskRechecked(t) ? 'check' : 'refresh'" :size="11" />
                                    {{ isTaskRechecked(t) ? '已发起' : '校验' }}
                                  </button>
                                  <button
                                    type="button"
                                    class="sa-act-btn is-danger"
                                    :disabled="!canMutate"
                                    @click="requestRemove('itask-remove:' + groupKey(group) + ':' + taskKey(t), [t], activeGroupTasks(group).length === 1 ? { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count } : null)"
                                  >
                                    <Icon name="trash" :size="11" />移除
                                  </button>
                                </template>
                                <button
                                  type="button"
                                  class="sa-hash-btn"
                                  :title="'点击复制哈希（在下载器搜索请点「复制名称」，完整哈希：' + t.hash + '）'"
                                  :data-copied="copiedKey === 'ih:' + group.gid + ':' + t.hash"
                                  @click="copyField('ih:' + group.gid + ':' + t.hash, t.hash)"
                                >
                                  <code>{{ copiedKey === 'ih:' + group.gid + ':' + t.hash ? '已复制哈希' : shortHash(t.hash) }}</code>
                                  <Icon :name="copiedKey === 'ih:' + group.gid + ':' + t.hash ? 'check' : 'copy'" :size="11" />
                                </button>
                              </div>
                            </div>
                            <div
                              v-if="pendingConfirm?.id === 'itask-recheck:' + groupKey(group) + ':' + taskKey(t) || pendingConfirm?.id === 'itask-remove:' + groupKey(group) + ':' + taskKey(t)"
                              class="sa-confirm-strip is-inline"
                              :data-kind="pendingConfirm.kind"
                            >
                              <Icon name="alert" :size="12" />
                              <span>{{ pendingConfirm.note }}</span>
                              <div class="sa-confirm-btns">
                                <button
                                  type="button"
                                  class="sa-act-btn"
                                  :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                                  :data-confirm="pendingConfirm.kind === 'recheck'"
                                  :disabled="!canMutate"
                                  @click="pendingConfirm.kind === 'remove'
                                    ? requestRemove('itask-remove:' + groupKey(group) + ':' + taskKey(t), [t], activeGroupTasks(group).length === 1 ? { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count } : null)
                                    : requestRecheck('itask-recheck:' + groupKey(group) + ':' + taskKey(t), [t], isHighRiskRecheck(group), group.missing_size)"
                                >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                                <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                              </div>
                              <label v-if="pendingConfirm.kind === 'remove' && pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                                <input type="checkbox" v-model="includeExclusiveFiles" />
                                <span>{{ pendingConfirm.exclusiveLabel }}</span>
                              </label>
                            </div>
                            <div v-if="t.title && t.title !== group.title" class="sa-task-title">{{ t.title }}</div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- 视图 B：无主文件（固定按资源目录，多文件展开行支持单文件移入回收站） -->
              <div v-else-if="activeIssueKey === 'orphan'" class="sa-file-scroll">
                <div class="sa-file-list">
                  <div
                    v-for="item in issueFiles.rows"
                    :key="orphanRowKey(item)"
                    class="sa-file sa-file-selectable"
                    :data-selected="selectedOrphans.has(orphanRowKey(item))"
                    :data-open="expandedIssues.has(orphanRowKey(item))"
                  >
                    <div class="sa-file-head-bar">
                      <label class="sa-check-cell" title="勾选该无主资源">
                        <input
                          type="checkbox"
                          class="sa-row-check"
                          :checked="selectedOrphans.has(orphanRowKey(item))"
                          @change="toggleOrphanSelect(item)"
                        />
                      </label>
                      <button
                        type="button"
                        class="sa-file-head sa-file-toggle"
                        :title="item.dir_path"
                        :aria-expanded="expandedIssues.has(orphanRowKey(item))"
                        @click="toggleIssueExpand(orphanRowKey(item))"
                      >
                        <Icon name="right" :size="13" class="sa-chevron" />
                        <span class="sa-tag" data-kind="orphan">{{ item.kind === 'dir' ? '目录' : '文件' }}</span>
                        <div class="sa-file-title">
                          <span class="sa-file-name">{{ item.title }}</span>
                          <small class="sa-file-dir">{{ orphanSubtitle(item) }}</small>
                        </div>
                        <span class="sa-age-pill" :data-ready="item.age_state === 'ready'">
                          {{ item.age_state === 'ready' ? '长期无种' : '新发现' }}
                        </span>
                        <span class="sa-orphan-pill" :data-whole="item.whole_dir" :data-kind="item.kind">
                          {{ item.kind === 'file' ? '单文件' : item.whole_dir ? '整目录无种' : '混有保种' }}
                        </span>
                        <span class="sa-file-size">{{ bytes(item.total_size) }}</span>
                      </button>
                    </div>

                    <div v-if="expandedIssues.has(orphanRowKey(item))" class="sa-file-detail">
                      <div class="sa-path-bar">
                        <span class="sa-path-kind"><Icon name="folder" :size="12" />{{ item.kind === 'dir' ? '目录' : '路径' }}</span>
                        <code class="sa-path-val">{{ item.kind === 'dir' ? item.dir_path : (item.files?.[0]?.path || item.dir_path) }}</code>
                        <button
                          type="button"
                          class="sa-copy-btn"
                          :data-copied="copiedKey === 'odir:' + orphanRowKey(item)"
                          @click="copyField('odir:' + orphanRowKey(item), item.kind === 'dir' ? item.dir_path : (item.files?.[0]?.path || item.dir_path))"
                        >
                          <Icon :name="copiedKey === 'odir:' + orphanRowKey(item) ? 'check' : 'copy'" :size="11" />
                          {{ copiedKey === 'odir:' + orphanRowKey(item) ? '已复制' : '复制' }}
                        </button>
                      </div>

                      <div class="sa-detail-actions">
                        <div class="sa-detail-flags">
                          <span v-if="item.age_state !== 'ready'" class="sa-pill">新发现（自 {{ timestamp(item.oldest_since) }}）· 请确认未在辅种</span>
                          <span v-else class="sa-pill">长期无种（自 {{ timestamp(item.oldest_since) }}）</span>
                          <span v-if="item.active_in_dir > 0" class="sa-pill">
                            同目录仍有 {{ countText(item.active_in_dir) }} 个保种文件（仅移走下方无主文件）
                          </span>
                          <span v-if="item.companion_count > 0" class="sa-pill">
                            整目录含 {{ countText(item.companion_count) }} 个伴生元数据/缓存（一并移入回收站）
                          </span>
                          <span v-if="item.hardlink_in_dir > 0" class="sa-pill is-protected">
                            含 {{ countText(item.hardlink_in_dir) }} 个硬链接（绝对保留不动）
                          </span>
                        </div>
                        <div class="sa-task-btns">
                          <button
                            type="button"
                            class="sa-act-btn"
                            :disabled="!canMutate"
                            @click="requestRecycle('ogrp:' + orphanRowKey(item), { orphan_ids: [{ root: item.root, oid: item.oid }], include_companions: true, root: root }, item.file_count, item.total_size, item.age_state !== 'ready', item.companion_count)"
                          >
                            <Icon name="archive" :size="11" />移入回收站
                          </button>
                        </div>
                      </div>

                      <div
                        v-if="pendingConfirm?.id === 'ogrp:' + orphanRowKey(item)"
                        class="sa-confirm-strip is-card"
                        data-kind="quarantine"
                      >
                        <Icon name="alert" :size="13" />
                        <span>{{ pendingConfirm.note }}</span>
                        <div class="sa-confirm-btns">
                          <button
                            type="button"
                            class="sa-act-btn"
                            :disabled="!canMutate"
                            @click="requestRecycle('ogrp:' + orphanRowKey(item), { orphan_ids: [{ root: item.root, oid: item.oid }], include_companions: true, root: root }, item.file_count, item.total_size, item.age_state !== 'ready', item.companion_count)"
                          >确认移入回收站</button>
                          <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                        </div>
                      </div>

                      <div v-if="item.files?.length" class="sa-detail-section">
                        <div class="sa-detail-label">
                          <span>无主文件<em class="sa-sec-count">{{ countText(item.file_count) }}</em></span>
                          <span v-if="item.file_count > item.files.length" class="sa-foot-note">仅预览前 {{ item.files.length }} 个，整目录清理覆盖全部</span>
                        </div>
                        <div class="sa-kv-card">
                          <div v-for="f in item.files" :key="f.path" class="sa-orphan-file-item">
                            <div class="sa-group-file-row">
                              <span class="sa-dot" :data-kind="f.category || 'orphan'" />
                              <code class="sa-rel-file" :title="f.path">{{ stripDirPrefix(f.path, item.dir_path, item.root) }}</code>
                              <span class="sa-group-file-size">{{ bytes(f.size) }}</span>
                              <button
                                v-if="item.file_count > 1"
                                type="button"
                                class="sa-mini-recycle"
                                :disabled="!canMutate"
                                title="仅将此文件移入回收站（可还原）"
                                @click="requestRecycle('ofile:' + f.path, { paths: [f.path], include_companions: false, root: root }, 1, f.size || 0, (f.category || item.category) === 'watch', 0)"
                              >
                                <Icon name="archive" :size="11" />回收
                              </button>
                            </div>
                            <div
                              v-if="pendingConfirm?.id === 'ofile:' + f.path"
                              class="sa-confirm-strip is-inline sa-orphan-file-confirm"
                              data-kind="quarantine"
                            >
                              <Icon name="alert" :size="12" />
                              <span>{{ pendingConfirm.note }}</span>
                              <div class="sa-confirm-btns">
                                <button
                                  type="button"
                                  class="sa-act-btn"
                                  :disabled="!canMutate"
                                  @click="requestRecycle('ofile:' + f.path, { paths: [f.path], include_companions: false, root: root }, 1, f.size || 0, (f.category || item.category) === 'watch', 0)"
                                >确认移入回收站</button>
                                <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                              </div>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- 视图 C：异常种子（仅失效死种 / 跨端重复挂种） -->
              <div v-else-if="activeIssueKey === 'abnormal'" class="sa-file-scroll">
                <div class="sa-file-list">
                  <div
                    v-for="item in issueFiles.rows"
                    :key="anomalyKey(item)"
                    class="sa-file sa-file-selectable"
                    :data-selected="selectedAnomalies.has(anomalyKey(item))"
                    :data-open="expandedIssues.has(anomalyKey(item))"
                  >
                    <div class="sa-file-head-bar">
                      <label class="sa-check-cell" :title="anomalyActionTargets(item).length ? '勾选该异常种子' : '已处理'">
                        <input
                          type="checkbox"
                          class="sa-row-check"
                          :checked="selectedAnomalies.has(anomalyKey(item))"
                          :disabled="!anomalyActionTargets(item).length"
                          @change="toggleAnomalySelect(item)"
                        />
                      </label>
                      <button
                        type="button"
                        class="sa-file-head sa-file-toggle"
                        :title="item.title"
                        :aria-expanded="expandedIssues.has(anomalyKey(item))"
                        @click="toggleIssueExpand(anomalyKey(item))"
                      >
                        <Icon name="right" :size="13" class="sa-chevron" />
                        <span class="sa-tag" :data-kind="item.kind">
                          {{ item.kind === 'dead' ? '失效死种' : '重复挂种' }}
                        </span>
                        <div class="sa-file-title">
                          <span class="sa-file-name">{{ item.title }}</span>
                          <small class="sa-file-dir">{{ anomalySubtitle(item) }}</small>
                        </div>
                        <span class="sa-file-size">{{ bytes(item.total_size) }}</span>
                      </button>
                    </div>

                    <div v-if="expandedIssues.has(anomalyKey(item))" class="sa-file-detail">
                      <!-- 重复挂种详情 -->
                      <template v-if="item.kind === 'duplicate'">
                        <div class="sa-detail-actions">
                          <div class="sa-detail-flags">
                            <span class="sa-pill">{{ item.message }}（仅移除冗余任务，保留共享文件）</span>
                          </div>
                          <div class="sa-task-btns">
                            <button
                              type="button"
                              class="sa-copy-btn"
                              :data-copied="copiedKey === 'aname:' + anomalyKey(item)"
                              title="复制种子名称（可直接粘贴到下载器搜索框）"
                              @click="copyField('aname:' + anomalyKey(item), item.title)"
                            >
                              <Icon :name="copiedKey === 'aname:' + anomalyKey(item) ? 'check' : 'copy'" :size="11" />
                              {{ copiedKey === 'aname:' + anomalyKey(item) ? '已复制名称' : '复制名称' }}
                            </button>
                            <button
                              v-if="anomalyActionTargets(item).length"
                              type="button"
                              class="sa-act-btn is-danger"
                              :disabled="!canMutate"
                              @click="requestRemove('dup-auto:' + anomalyKey(item), anomalyActionTargets(item))"
                            >
                              <Icon name="trash" :size="11" />一键去重（删 {{ anomalyActionTargets(item).length }} 冗余）
                            </button>
                          </div>
                        </div>

                        <div
                          v-if="pendingConfirm?.id === 'dup-auto:' + anomalyKey(item)"
                          class="sa-confirm-strip is-card"
                          data-kind="remove"
                        >
                          <Icon name="alert" :size="13" />
                          <span>{{ pendingConfirm.note }}</span>
                          <div class="sa-confirm-btns">
                            <button
                              type="button"
                              class="sa-act-btn is-danger"
                              :disabled="!canMutate"
                              @click="requestRemove('dup-auto:' + anomalyKey(item), anomalyActionTargets(item))"
                            >确认去重</button>
                            <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                          </div>
                        </div>

                        <div class="sa-kv-card">
                          <div class="sa-task-row" v-for="t in item.tasks" :key="t.uid + ':' + t.hash">
                            <div class="sa-task-line">
                              <span v-if="t.recommended_keep" class="sa-keep-badge">建议保留</span>
                              <span v-else class="sa-dup-badge">冗余</span>
                              <strong class="sa-task-client">{{ t.client }}</strong>
                              <span v-if="taskStatsText(t)" class="sa-task-meta">{{ taskStatsText(t) }}</span>
                              <div class="sa-task-btns">
                                <button
                                  v-if="t.uid"
                                  type="button"
                                  class="sa-act-btn is-danger"
                                  :disabled="!canMutate"
                                  @click="requestRemove('dup-one:' + anomalyKey(item) + ':' + taskKey(t), [t])"
                                >
                                  <Icon name="trash" :size="11" />移除
                                </button>
                                <button
                                  type="button"
                                  class="sa-hash-btn"
                                  :title="'点击复制完整哈希：' + t.hash"
                                  :data-copied="copiedKey === 'dh:' + item.aid + ':' + t.hash"
                                  @click="copyField('dh:' + item.aid + ':' + t.hash, t.hash)"
                                >
                                  <code>{{ copiedKey === 'dh:' + item.aid + ':' + t.hash ? '已复制哈希' : shortHash(t.hash) }}</code>
                                  <Icon :name="copiedKey === 'dh:' + item.aid + ':' + t.hash ? 'check' : 'copy'" :size="11" />
                                </button>
                              </div>
                            </div>
                            <div
                              v-if="pendingConfirm?.id === 'dup-one:' + anomalyKey(item) + ':' + taskKey(t)"
                              class="sa-confirm-strip is-inline"
                              data-kind="remove"
                            >
                              <Icon name="alert" :size="12" />
                              <span>{{ pendingConfirm.note }}</span>
                              <div class="sa-confirm-btns">
                                <button
                                  type="button"
                                  class="sa-act-btn is-danger"
                                  :disabled="!canMutate"
                                  @click="requestRemove('dup-one:' + anomalyKey(item) + ':' + taskKey(t), [t])"
                                >确认移除</button>
                                <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                              </div>
                            </div>
                          </div>
                        </div>
                      </template>

                      <!-- 失效死种详情 -->
                      <template v-else>
                        <div class="sa-detail-actions">
                          <div class="sa-detail-flags">
                            <span class="sa-pill">{{ item.message }}</span>
                            <span v-if="item.other_active_tasks > 0" class="sa-pill">
                              另有 {{ countText(item.other_active_tasks) }} 个正常保种任务共用文件（仅移此种子）
                            </span>
                            <span v-else-if="item.is_sole_seed" class="sa-pill">
                              唯一做种任务（移除时可顺带将独占文件移入回收站）
                            </span>
                          </div>
                          <div class="sa-task-btns">
                            <button
                              type="button"
                              class="sa-copy-btn"
                              :data-copied="copiedKey === 'aname:' + anomalyKey(item)"
                              title="复制种子名称（可直接粘贴到下载器搜索框）"
                              @click="copyField('aname:' + anomalyKey(item), item.title)"
                            >
                              <Icon :name="copiedKey === 'aname:' + anomalyKey(item) ? 'check' : 'copy'" :size="11" />
                              {{ copiedKey === 'aname:' + anomalyKey(item) ? '已复制名称' : '复制名称' }}
                            </button>
                            <button
                              v-if="item.task"
                              type="button"
                              class="sa-act-btn is-danger"
                              :disabled="!canMutate"
                              @click="requestRemove('dead-one:' + anomalyKey(item), [item.task], item.is_sole_seed ? { files: item.exclusive_present_count, bytes: item.exclusive_present_size, hardlinks: item.hardlinked_count } : null)"
                            >
                              <Icon name="trash" :size="11" />移除死种
                            </button>
                          </div>
                        </div>

                        <div
                          v-if="pendingConfirm?.id === 'dead-one:' + anomalyKey(item)"
                          class="sa-confirm-strip is-card"
                          data-kind="remove"
                        >
                          <Icon name="alert" :size="13" />
                          <span>{{ pendingConfirm.note }}</span>
                          <div class="sa-confirm-btns">
                            <button
                              type="button"
                              class="sa-act-btn is-danger"
                              :disabled="!canMutate"
                              @click="requestRemove('dead-one:' + anomalyKey(item), [item.task], item.is_sole_seed ? { files: item.exclusive_present_count, bytes: item.exclusive_present_size, hardlinks: item.hardlinked_count } : null)"
                            >确认移除</button>
                            <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                          </div>
                          <label v-if="pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                            <input type="checkbox" v-model="includeExclusiveFiles" />
                            <span>{{ pendingConfirm.exclusiveLabel }}</span>
                          </label>
                        </div>

                        <div v-if="item.task" class="sa-kv-card">
                          <div class="sa-task-row">
                            <div class="sa-task-line">
                              <span class="sa-site-chip">{{ shortSite(item.task.site) }}</span>
                              <strong class="sa-task-client">{{ item.task.client }}</strong>
                              <span v-if="taskStatsText(item.task)" class="sa-task-meta">{{ taskStatsText(item.task) }}</span>
                              <div class="sa-task-btns">
                                <button
                                  type="button"
                                  class="sa-hash-btn"
                                  :title="'点击复制完整哈希：' + item.task.hash"
                                  :data-copied="copiedKey === 'ah:' + item.aid"
                                  @click="copyField('ah:' + item.aid, item.task.hash)"
                                >
                                  <code>{{ copiedKey === 'ah:' + item.aid ? '已复制哈希' : shortHash(item.task.hash) }}</code>
                                  <Icon :name="copiedKey === 'ah:' + item.aid ? 'check' : 'copy'" :size="11" />
                                </button>
                              </div>
                            </div>
                          </div>
                        </div>
                      </template>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <footer class="sa-explorer-foot">
              <span class="sa-page-info">
                共 {{ countText(issueFiles.total) }}
                {{ activeIssueKey === 'broken' ? '个残缺种子' : activeIssueKey === 'orphan' ? '项无主资源' : '项异常种子' }}{{ issuePages > 1 ? ` · 第 ${issuePage} / ${issuePages} 页` : '' }}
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

      <!-- Tab 1：保种资产（单站保种 / 多站保种 / 保护文件） -->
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
              <details v-for="group in assetFiles.rows" :key="groupKey(group)" class="sa-file">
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
                  <div v-if="assetGroupFilesMap[groupKey(group)]?.dir" class="sa-path-bar">
                    <span class="sa-path-kind"><Icon name="folder" :size="12" />目录</span>
                    <code class="sa-path-val">{{ assetGroupFilesMap[groupKey(group)].dir }}</code>
                    <button
                      type="button"
                      class="sa-copy-btn"
                      :data-copied="copiedKey === 'gdir:' + groupKey(group)"
                      @click="copyField('gdir:' + groupKey(group), assetGroupFilesMap[groupKey(group)].dir)"
                    >
                      <Icon :name="copiedKey === 'gdir:' + groupKey(group) ? 'check' : 'copy'" :size="11" />
                      {{ copiedKey === 'gdir:' + groupKey(group) ? '已复制' : '复制' }}
                    </button>
                  </div>

                  <div v-if="group.issues?.length" class="sa-detail-section">
                    <div class="sa-detail-label is-danger">
                      <span>异常文件<em class="sa-sec-count">{{ group.issues.length }}</em></span>
                    </div>
                    <div class="sa-issue-list">
                      <div v-for="f in group.issues" :key="f.path" class="sa-issue-row">
                        <span class="sa-tag" :data-kind="f.category">{{ shortLabels[f.category] }}</span>
                        <code :title="f.path">{{ stripDirPrefix(f.path, assetGroupFilesMap[groupKey(group)]?.dir, group.root) }}</code>
                        <span class="sa-file-size">应有 {{ bytes(f.expected) }}</span>
                      </div>
                    </div>
                  </div>

                  <div class="sa-detail-section">
                    <div class="sa-detail-label">
                      <span>关联种子任务<em class="sa-sec-count">{{ group.task_count }}</em></span>
                      <div class="sa-task-btns">
                        <button
                          type="button"
                          class="sa-copy-btn"
                          :data-copied="copiedKey === 'gname:' + groupKey(group)"
                          title="复制种子名称（可直接粘贴到下载器搜索框）"
                          @click="copyField('gname:' + groupKey(group), group.title)"
                        >
                          <Icon :name="copiedKey === 'gname:' + groupKey(group) ? 'check' : 'copy'" :size="11" />
                          {{ copiedKey === 'gname:' + groupKey(group) ? '已复制名称' : '复制名称' }}
                        </button>
                        <template v-if="(group.missing > 0 || group.mismatch > 0) && activeGroupTasks(group).length > 1">
                          <button
                            type="button"
                            class="sa-act-btn"
                            :disabled="!canMutate"
                            @click="requestRecheck('agrp-recheck:' + groupKey(group), activeGroupTasks(group), isHighRiskRecheck(group), group.missing_size)"
                          >
                            <Icon name="refresh" :size="11" />校验全部
                          </button>
                          <button
                            type="button"
                            class="sa-act-btn is-danger"
                            :disabled="!canMutate"
                            @click="requestRemove('agrp-remove:' + groupKey(group), activeGroupTasks(group), { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count })"
                          >
                            <Icon name="trash" :size="11" />移除全部
                          </button>
                        </template>
                      </div>
                    </div>
                    <div
                      v-if="pendingConfirm?.id === 'agrp-recheck:' + groupKey(group) || pendingConfirm?.id === 'agrp-remove:' + groupKey(group)"
                      class="sa-confirm-strip is-card"
                      :data-kind="pendingConfirm.kind"
                    >
                      <Icon name="alert" :size="13" />
                      <span>{{ pendingConfirm.note }}</span>
                      <div class="sa-confirm-btns">
                        <button
                          type="button"
                          class="sa-act-btn"
                          :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                          :data-confirm="pendingConfirm.kind === 'recheck'"
                          :disabled="!canMutate"
                          @click="pendingConfirm.kind === 'remove'
                            ? requestRemove('agrp-remove:' + groupKey(group), activeGroupTasks(group), { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count })
                            : requestRecheck('agrp-recheck:' + groupKey(group), activeGroupTasks(group), isHighRiskRecheck(group), group.missing_size)"
                        >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                        <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                      </div>
                      <label v-if="pendingConfirm.kind === 'remove' && pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                        <input type="checkbox" v-model="includeExclusiveFiles" />
                        <span>{{ pendingConfirm.exclusiveLabel }}</span>
                      </label>
                    </div>
                    <div class="sa-kv-card">
                      <div class="sa-task-row" v-for="t in group.tasks" :key="t.client + ':' + t.hash">
                        <div class="sa-task-line">
                          <span class="sa-site-chip">{{ shortSite(t.site) }}</span>
                          <strong class="sa-task-client">{{ t.client }}</strong>
                          <span class="sa-task-meta">{{ countText(t.files) }} 文件 · {{ bytes(t.expected) }}</span>
                          <div class="sa-task-btns">
                            <template v-if="(group.missing > 0 || group.mismatch > 0) && t.uid">
                              <button
                                type="button"
                                class="sa-act-btn"
                                :data-done="isTaskRechecked(t)"
                                :disabled="!canMutate"
                                @click="requestRecheck('atask-recheck:' + groupKey(group) + ':' + taskKey(t), [t], isHighRiskRecheck(group), group.missing_size)"
                              >
                                <Icon :name="isTaskRechecked(t) ? 'check' : 'refresh'" :size="11" />
                                {{ isTaskRechecked(t) ? '已发起' : '校验' }}
                              </button>
                              <button
                                type="button"
                                class="sa-act-btn is-danger"
                                :disabled="!canMutate"
                                @click="requestRemove('atask-remove:' + groupKey(group) + ':' + taskKey(t), [t], activeGroupTasks(group).length === 1 ? { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count } : null)"
                              >
                                <Icon name="trash" :size="11" />移除
                              </button>
                            </template>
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
                        </div>
                        <div
                          v-if="pendingConfirm?.id === 'atask-recheck:' + groupKey(group) + ':' + taskKey(t) || pendingConfirm?.id === 'atask-remove:' + groupKey(group) + ':' + taskKey(t)"
                          class="sa-confirm-strip is-inline"
                          :data-kind="pendingConfirm.kind"
                        >
                          <Icon name="alert" :size="12" />
                          <span>{{ pendingConfirm.note }}</span>
                          <div class="sa-confirm-btns">
                            <button
                              type="button"
                              class="sa-act-btn"
                              :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                              :data-confirm="pendingConfirm.kind === 'recheck'"
                              :disabled="!canMutate"
                              @click="pendingConfirm.kind === 'remove'
                                ? requestRemove('atask-remove:' + groupKey(group) + ':' + taskKey(t), [t], activeGroupTasks(group).length === 1 ? { files: group.exclusive_present_count, bytes: group.exclusive_present_size, hardlinks: group.hardlinked_count } : null)
                                : requestRecheck('atask-recheck:' + groupKey(group) + ':' + taskKey(t), [t], isHighRiskRecheck(group), group.missing_size)"
                            >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                            <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                          </div>
                          <label v-if="pendingConfirm.kind === 'remove' && pendingConfirm.exclusiveLabel" class="sa-confirm-opt">
                            <input type="checkbox" v-model="includeExclusiveFiles" />
                            <span>{{ pendingConfirm.exclusiveLabel }}</span>
                          </label>
                        </div>
                        <div v-if="t.title && t.title !== group.title" class="sa-task-title">{{ t.title }}</div>
                      </div>
                    </div>
                  </div>

                  <div v-if="assetGroupFilesMap[groupKey(group)]?.items?.length" class="sa-detail-section">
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
                      <div v-for="f in assetGroupFilesMap[groupKey(group)].items" :key="f.path" class="sa-group-file-row">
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
                      <div v-if="affectedRefs(item).length > 1" class="sa-task-btns">
                        <button
                          type="button"
                          class="sa-act-btn"
                          :disabled="!canMutate"
                          @click="requestRecheck('afile-recheck:' + item.path, affectedRefs(item), affectedRefs(item).some(r => isFileRefHighRisk(item, r)), Math.max(...affectedRefs(item).map(r => fileMissingBytes(item, r))))"
                        >
                          <Icon name="refresh" :size="11" />校验全部
                        </button>
                        <button
                          type="button"
                          class="sa-act-btn is-danger"
                          :disabled="!canMutate"
                          @click="requestRemove('afile-remove:' + item.path, affectedRefs(item))"
                        >
                          <Icon name="trash" :size="11" />移除全部
                        </button>
                      </div>
                    </div>
                    <div
                      v-if="pendingConfirm?.id === 'afile-recheck:' + item.path || pendingConfirm?.id === 'afile-remove:' + item.path"
                      class="sa-confirm-strip is-card"
                      :data-kind="pendingConfirm.kind"
                    >
                      <Icon name="alert" :size="13" />
                      <span>{{ pendingConfirm.note }}</span>
                      <div class="sa-confirm-btns">
                        <button
                          type="button"
                          class="sa-act-btn"
                          :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                          :data-confirm="pendingConfirm.kind === 'recheck'"
                          :disabled="!canMutate"
                          @click="pendingConfirm.kind === 'remove'
                            ? requestRemove('afile-remove:' + item.path, affectedRefs(item))
                            : requestRecheck('afile-recheck:' + item.path, affectedRefs(item), affectedRefs(item).some(r => isFileRefHighRisk(item, r)), Math.max(...affectedRefs(item).map(r => fileMissingBytes(item, r))))"
                        >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                        <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                      </div>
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
                          <div class="sa-task-btns">
                            <template v-if="isAffectedRef(item, r)">
                              <button
                                type="button"
                                class="sa-act-btn"
                                :data-done="isTaskRechecked(r)"
                                :disabled="!canMutate"
                                @click="requestRecheck('afref-recheck:' + item.path + ':' + taskKey(r), [r], isFileRefHighRisk(item, r), fileMissingBytes(item, r))"
                              >
                                <Icon :name="isTaskRechecked(r) ? 'check' : 'refresh'" :size="11" />
                                {{ isTaskRechecked(r) ? '已发起' : '校验' }}
                              </button>
                              <button
                                type="button"
                                class="sa-act-btn is-danger"
                                :disabled="!canMutate"
                                @click="requestRemove('afref-remove:' + item.path + ':' + taskKey(r), [r])"
                              >
                                <Icon name="trash" :size="11" />移除
                              </button>
                            </template>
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
                        </div>
                        <div
                          v-if="pendingConfirm?.id === 'afref-recheck:' + item.path + ':' + taskKey(r) || pendingConfirm?.id === 'afref-remove:' + item.path + ':' + taskKey(r)"
                          class="sa-confirm-strip is-inline"
                          :data-kind="pendingConfirm.kind"
                        >
                          <Icon name="alert" :size="12" />
                          <span>{{ pendingConfirm.note }}</span>
                          <div class="sa-confirm-btns">
                            <button
                              type="button"
                              class="sa-act-btn"
                              :class="{ 'is-danger': pendingConfirm.kind === 'remove' }"
                              :data-confirm="pendingConfirm.kind === 'recheck'"
                              :disabled="!canMutate"
                              @click="pendingConfirm.kind === 'remove'
                                ? requestRemove('afref-remove:' + item.path + ':' + taskKey(r), [r])
                                : requestRecheck('afref-recheck:' + item.path + ':' + taskKey(r), [r], isFileRefHighRisk(item, r), fileMissingBytes(item, r))"
                            >{{ pendingConfirm.kind === 'remove' ? '确认移除' : '确认校验' }}</button>
                            <button type="button" class="sa-plain sa-act-cancel" @click="pendingConfirm = null">取消</button>
                          </div>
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
