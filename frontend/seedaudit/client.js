// 支持 MP 的统一响应及直接返回的插件数据，支持 POST 传递 JSON 负载。
export async function request(props, endpoint, params = {}, method = 'get', signal, data = {}) {
  const url = 'plugin/' + encodeURIComponent(props.pluginId) + '/' + endpoint
  const options = { params, signal, feedback: 'silent' }
  const body = method === 'post'
    ? await props.api.post(url, data ?? {}, options)
    : await props.api.get(url, options)
  if (!body || body.success === false) throw new Error(body?.message || body?.detail || '请求失败')
  return body.success === true && Object.hasOwn(body, 'data') ? body.data : body
}

export function errorMessage(err, fallback = '操作失败，请稍后重试。') {
  const detail = err?.response?.data?.detail || err?.response?.data?.message || err?.message
  return typeof detail === 'string' && detail.trim() ? detail.trim() : fallback
}

// 直接调用 MP 标准配置更新接口，避免宿主 save 事件强制关闭插件弹窗。
export async function savePluginConfig(props, payload, signal) {
  if (typeof props.api?.put !== 'function') return { direct: false }
  const url = 'plugin/' + encodeURIComponent(props.pluginId)
  const body = await props.api.put(url, payload, { signal, feedback: 'silent' })
  if (!body || body.success === false) {
    throw new Error(body?.message || '保存配置失败，请检查管理员权限后重试。')
  }
  return { direct: true }
}

export function normalizePath(raw) {
  let value = String(raw ?? '').trim().replace(/\\/g, '/')
  if (!value) return ''
  value = value.replace(/\/{2,}/g, '/')
  if (value === '/' || /^[A-Za-z]:\/$/.test(value)) return value
  return value.replace(/\/+$/, '') || '/'
}

export function parsePaths(input) {
  const items = Array.isArray(input) ? input : String(input ?? '').split(/\r?\n/)
  return [...new Set(items.map(normalizePath).filter(Boolean))]
}

export function isValidAbsoluteDir(path) {
  const value = normalizePath(path)
  if (!value || value === '/' || /^[A-Za-z]:\/?$/.test(value) || value.includes('\0')) return false
  if (!/^(\/|[A-Za-z]:\/)/.test(value)) return false
  return !value.split('/').includes('..')
}

export function pathsConflict(a, b) {
  const left = normalizePath(a)
  const right = normalizePath(b)
  if (!left || !right) return false
  return left === right || left.startsWith(right + '/') || right.startsWith(left + '/')
}

export function validateDirectorySets(roots, libraries) {
  const rootErrors = {}
  const libErrors = {}
  const seen = []
  let summary = ''
  const record = (map, path, message) => {
    if (!map[path]) map[path] = message
    if (!summary) summary = message
  }
  for (const [kind, list, map] of [['root', roots, rootErrors], ['library', libraries, libErrors]]) {
    for (const path of list) {
      if (!isValidAbsoluteDir(path)) {
        record(map, path, '请使用规范的绝对子目录，不能扫描文件系统根目录。')
        continue
      }
      const clash = seen.find(prev => pathsConflict(prev.path, path))
      if (clash) {
        const message = clash.kind === kind
          ? `与 ${clash.path} 存在重复或包含关系`
          : `下载目录与保护目录不可重复或嵌套（冲突：${clash.path}）`
        record(map, path, message)
        record(clash.kind === 'root' ? rootErrors : libErrors, clash.path, message)
        continue
      }
      seen.push({ kind, path })
    }
  }
  return { rootErrors, libErrors, summary }
}

// 复用 MP 原生本地目录列举接口，仅返回子目录，不暴露文件内容。
export async function listLocalDirectories(props, path = '/', signal) {
  const target = normalizePath(path) || '/'
  const body = await props.api.post('storage/list', {
    storage: 'local',
    type: 'dir',
    path: target,
  }, {
    params: { sort: 'name' },
    signal,
    feedback: 'silent',
  })
  if (body?.success === false) throw new Error(body.message || '无法读取该目录')
  const items = Array.isArray(body) ? body : (Array.isArray(body?.data) ? body.data : null)
  if (!items) throw new Error('无法解析目录列表')
  const seen = new Map()
  for (const item of items) {
    if (!item || item.type !== 'dir' || !item.path) continue
    const clean = normalizePath(item.path)
    if (!clean || clean === target || seen.has(clean)) continue
    const fallbackName = clean.split('/').filter(Boolean).pop() || clean
    seen.set(clean, { path: clean, name: String(item.name || fallbackName).replace(/\/+$/, '') || fallbackName })
  }
  return [...seen.values()].sort((a, b) => {
    const hiddenA = a.name.startsWith('.') ? 1 : 0
    const hiddenB = b.name.startsWith('.') ? 1 : 0
    if (hiddenA !== hiddenB) return hiddenA - hiddenB
    return a.name.localeCompare(b.name, 'zh-CN', { numeric: true, sensitivity: 'base' })
  })
}

export function splitRelativePath(fullPath, rootPath) {
  const cleanFull = String(fullPath || '')
  const cleanRoot = String(rootPath || '').replace(/\/+$/, '')
  const rel = cleanRoot && cleanFull.startsWith(cleanRoot + '/') ? cleanFull.slice(cleanRoot.length + 1) : cleanFull
  const idx = rel.lastIndexOf('/')
  if (idx === -1) return { dir: '', name: rel }
  const dir = rel.slice(0, idx)
  const name = rel.slice(idx + 1)
  // 单层目录名与去掉后缀的文件名一致时，不再重复展示冗余目录副行。
  const stem = name.replace(/\.[^.]+$/, '')
  return { dir: dir === stem ? '' : dir, name }
}

export function countText(value) {
  return Number(value || 0).toLocaleString('zh-CN')
}

export const labels = {
  broken: '残缺种子', orphan: '无主文件', abnormal: '异常种子',
  missing: '文件缺失', mismatch: '大小异常', review: '长期无种', watch: '新发现',
  normal: '单站保种', shared: '多站保种', protected: '保护文件',
}

export const shortLabels = {
  missing: '缺失', mismatch: '大小异常', review: '长期无种', watch: '新发现',
  normal: '单站', shared: '多站', protected: '保护',
}

export const actionLabels = {
  recheck: '校验修复',
  remove_task: '移除种子',
  quarantine: '移入回收站',
  restore: '还原文件',
  purge: '彻底删除',
}

export function actionLabel(action) {
  return actionLabels[action] || action || '操作'
}

export function durationText(seconds) {
  const sec = Number(seconds || 0)
  if (!Number.isFinite(sec) || sec <= 0) return '刚添加'
  const hours = Math.floor(sec / 3600)
  if (hours < 1) return '< 1 小时'
  if (hours < 48) return `${hours} 小时`
  return `${Math.floor(hours / 24)} 天`
}

const SYSTEM_FILES = new Set(['thumbs.db', 'desktop.ini', '.ds_store'])
const TEMP_EXTS = ['.part', '.!qb', '.tmp']
const META_EXTS = [
  '.nfo', '.srt', '.ass', '.ssa', '.sub', '.idx', '.jpg', '.png',
  '.sfv', '.torrent', '.sha1', '.md5', '.url', '.strm',
]

export function protectedReason(item) {
  if (!item) return '安全保护'
  if (item.symbolic) return '软链接关联'
  if ((item.nlink || 1) > 1) return `硬链接 ×${item.nlink}`
  const lower = String(item.path || '').toLowerCase()
  const parts = lower.split('/').filter(Boolean)
  const base = parts[parts.length - 1] || ''
  if (SYSTEM_FILES.has(base)) return '系统缓存文件'
  if (TEMP_EXTS.some(ext => base.endsWith(ext))) return '下载临时文件'
  if (META_EXTS.some(ext => base.endsWith(ext))) return '外挂元数据'
  if (parts.some(p => p.startsWith('.') || p === 'sample' || p === 'samples')) return '隐藏或样本文件'
  return '安全保护'
}

export function pctText(part, total) {
  if (!total || !part) return '0%'
  const pct = (part / total) * 100
  return pct < 0.1 ? '<0.1%' : pct.toFixed(1) + '%'
}

export function shortSite(domain) {
  return String(domain || '').replace(/^(tracker|t|pt)\./i, '') || '站点未知'
}

export function shortHash(hash) {
  const value = String(hash || '').trim()
  if (value.length <= 18) return value
  return `${value.slice(0, 8)}…${value.slice(-8)}`
}

export function splitGroupFiles(files = [], rootPath = '') {
  const cleanRoot = normalizePath(rootPath)
  if (!files?.length) return { dir: cleanRoot, items: [] }
  const dirPartsList = files.map(f => {
    const full = String(f.path || '')
    const idx = full.lastIndexOf('/')
    return idx > 0 ? full.slice(0, idx).split('/') : ['']
  })
  let prefix = dirPartsList[0]
  for (let i = 1; i < dirPartsList.length; i++) {
    const cur = dirPartsList[i]
    let j = 0
    while (j < prefix.length && j < cur.length && prefix[j] === cur[j]) j++
    prefix = prefix.slice(0, j)
  }
  const common = prefix.join('/') || cleanRoot
  const strip = common ? common + '/' : ''
  return {
    dir: common,
    items: files.map(f => {
      const full = String(f.path || '')
      const relName = strip && full.startsWith(strip) ? full.slice(strip.length) : full
      return { ...f, relName }
    }),
  }
}

export async function copyText(text) {
  const value = String(text ?? '')
  if (!value) return false
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch {}
  }
  if (typeof document === 'undefined') return false
  const el = document.createElement('textarea')
  el.value = value
  el.setAttribute('readonly', '')
  el.style.cssText = 'position:fixed;left:-9999px;opacity:0'
  document.body.appendChild(el)
  el.select()
  let ok = false
  try { ok = document.execCommand('copy') } catch {}
  document.body.removeChild(el)
  return ok
}

export function groupBadge(group) {
  if (!group) return { kind: 'normal', text: '单站' }
  if (group.missing > 0) return { kind: 'missing', text: `缺 ${group.missing} 文件` }
  if (group.mismatch > 0) return { kind: 'mismatch', text: `异常 ${group.mismatch}` }
  if (group.task_count > 1) {
    return { kind: 'shared', text: group.site_count > 1 ? `${group.site_count} 站辅种` : `${group.task_count} 任务` }
  }
  return { kind: 'normal', text: '单站' }
}

export const HIGH_RISK_MISSING_BYTES = 500 * 1024 * 1024

export function completenessValue(group) {
  if (!group) return 100
  if (typeof group.completeness === 'number' && Number.isFinite(group.completeness)) {
    return Math.max(0, Math.min(100, group.completeness))
  }
  return group.missing > 0 || group.mismatch > 0 ? 0 : 100
}

export function completenessText(group) {
  const val = completenessValue(group)
  if (val >= 100) return '100%'
  if (val <= 0) return '0%'
  return (Number.isInteger(val) ? String(val) : val.toFixed(1).replace(/\.0$/, '')) + '%'
}

export function isHighRiskRecheck(group) {
  if (!group || (!group.missing && !group.mismatch)) return false
  return completenessValue(group) < 95 || Number(group.missing_size || 0) >= HIGH_RISK_MISSING_BYTES
}

export function missingSummary(group) {
  if (!group || (!group.missing && !group.mismatch)) return ''
  return `完整 ${completenessText(group)} · 缺 ${bytes(Number(group.missing_size || 0))}`
}

export function timestamp(seconds) {
  return seconds ? new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false }) : '暂无'
}

export function bytes(value) {
  if (value == null) return '文件不在原路径'
  let unit = 0
  while (value >= 1024 && unit < 5) { value /= 1024; unit++ }
  return Number(value.toFixed(2)) + ' ' + ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'][unit]
}
