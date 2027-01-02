<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import Icon from './Icon.vue'
import { bytes, countText, errorMessage, request, splitRelativePath, timestamp } from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
})
const emit = defineEmits(['close', 'changed'])

const controller = new AbortController()
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = shallowRef(null)
const page = ref(1)
const data = shallowRef({ total: 0, active_count: 0, active_size: 0, rows: [] })
const selectedIds = ref(new Set())
const confirmState = shallowRef(null)

const pages = computed(() => Math.max(1, Math.ceil((data.value.total || 0) / 40)))
const selectedRows = computed(() => (data.value.rows || []).filter(r => selectedIds.value.has(r.id)))
const selectedBytes = computed(() => selectedRows.value.reduce((s, r) => s + Number(r.size || 0), 0))

async function load(nextPage = 1) {
  loading.value = true
  error.value = ''
  page.value = nextPage
  selectedIds.value = new Set()
  confirmState.value = null
  try {
    data.value = await request(props, 'quarantine', {
      number: nextPage,
      status: 'quarantined',
    }, 'get', controller.signal)
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      error.value = errorMessage(err, '无法读取回收站列表，请稍后重试。')
    }
  } finally {
    loading.value = false
  }
}

function toggleSelect(id) {
  const next = new Set(selectedIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  selectedIds.value = next
  confirmState.value = null
}

function selectAllPage() {
  selectedIds.value = new Set((data.value.rows || []).map(r => r.id))
  confirmState.value = null
}

function clearSelect() {
  selectedIds.value = new Set()
  confirmState.value = null
}

async function restoreIds(ids) {
  if (busy.value || !ids.length) return
  busy.value = true
  confirmState.value = null
  notice.value = null
  try {
    const res = await request(props, 'quarantine/restore', {}, 'post', controller.signal, { ids })
    if (res.failed === 0) {
      notice.value = { tone: 'ok', text: `已还原 ${countText(res.succeeded)} 个文件至原路径，如需刷新统计请点击「立即巡检」。` }
    } else if (res.succeeded > 0) {
      notice.value = { tone: 'warn', text: `已还原 ${countText(res.succeeded)} 个，另有 ${countText(res.failed)} 个失败（${res.results.find(r => !r.ok)?.message || '请查看操作记录'}）。` }
    } else {
      notice.value = { tone: 'danger', text: res.results?.[0]?.message || '还原失败，请查看操作记录。' }
    }
    emit('changed')
    await load(page.value)
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      notice.value = { tone: 'danger', text: errorMessage(err, '还原操作失败。') }
    }
  } finally {
    busy.value = false
  }
}

async function purgeRequest(confirmId, payload, noteText) {
  if (busy.value) return
  if (confirmState.value?.id !== confirmId) {
    confirmState.value = { id: confirmId, payload, note: noteText }
    return
  }
  busy.value = true
  confirmState.value = null
  notice.value = null
  try {
    const res = await request(props, 'quarantine/purge', {}, 'post', controller.signal, payload)
    if (res.failed === 0) {
      notice.value = { tone: 'ok', text: `已彻底删除 ${countText(res.succeeded)} 个文件，释放 ${bytes(res.freed_bytes || 0)}。` }
    } else if (res.succeeded > 0) {
      notice.value = { tone: 'warn', text: `已彻底删除 ${countText(res.succeeded)} 个，另有 ${countText(res.failed)} 个失败。` }
    } else {
      notice.value = { tone: 'danger', text: res.results?.[0]?.message || '彻底删除失败。' }
    }
    emit('changed')
    await load(1)
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      notice.value = { tone: 'danger', text: errorMessage(err, '彻底删除失败。') }
    }
  } finally {
    busy.value = false
  }
}

function onKeydown(e) {
  if (e.key === 'Escape') emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  load(1)
})
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  controller.abort()
})
</script>

<template>
  <div class="sa-modal-mask" role="dialog" aria-modal="true" aria-label="回收站" @click.self="emit('close')">
    <div class="sa-modal sa-log-modal">
      <header class="sa-modal-head">
        <div class="sa-log-head-title">
          <Icon name="archive" :size="17" />
          <h3>回收站</h3>
          <span class="sa-count">{{ countText(data.active_count) }} 个文件</span>
          <span v-if="data.active_size > 0" class="sa-count">{{ bytes(data.active_size) }}</span>
        </div>
        <div class="sa-log-head-tools">
          <button type="button" class="sa-plain sa-icon-btn" :disabled="loading || busy" title="刷新" aria-label="刷新" @click="load(page)">
            <Icon name="refresh" :size="15" />
          </button>
          <button type="button" class="sa-plain sa-close" aria-label="关闭" @click="emit('close')">
            <Icon name="close" :size="19" />
          </button>
        </div>
      </header>

      <div class="sa-log-bar">
        <div class="sa-quick-picks">
          <button v-if="data.rows.length" type="button" class="sa-pick-btn" @click="selectAllPage">全选本页</button>
          <button v-if="selectedIds.size" type="button" class="sa-pick-btn" @click="clearSelect">清空选择</button>
          <span v-if="!data.rows.length" class="sa-foot-note">同卷暂存于 .seedaudit_trash，可随时还原或彻底清空释放空间</span>
        </div>
        <div class="sa-q-bar-right">
          <button
            v-if="data.active_count > 0"
            type="button"
            class="sa-act-btn is-danger"
            :disabled="busy"
            @click="purgeRequest('purge-all', { all: true }, `将永久删除回收站全部 ${countText(data.active_count)} 个文件（释放 ${bytes(data.active_size)}），不可恢复！`)"
          >
            <Icon name="trash" :size="12" />清空回收站
          </button>
        </div>
      </div>

      <div v-if="selectedRows.length" class="sa-batch-bar">
        <div class="sa-batch-main">
          <span class="sa-batch-summary">已选 <strong>{{ selectedRows.length }}</strong> 个文件（{{ bytes(selectedBytes) }}）</span>
          <div class="sa-batch-actions">
            <button type="button" class="sa-act-btn" :disabled="busy" @click="restoreIds(selectedRows.map(r => r.id))">
              <Icon name="undo" :size="12" />{{ busy ? '处理中…' : '还原已选' }}
            </button>
            <button
              type="button"
              class="sa-act-btn is-danger"
              :disabled="busy"
              @click="purgeRequest('purge-sel', { ids: selectedRows.map(r => r.id) }, `将永久删除所选 ${selectedRows.length} 个文件（释放 ${bytes(selectedBytes)}），不可恢复！`)"
            >
              <Icon name="trash" :size="12" />彻底删除
            </button>
          </div>
        </div>
      </div>

      <div v-if="confirmState" class="sa-q-confirm-wrap">
        <div class="sa-confirm-strip" data-kind="remove">
          <Icon name="alert" :size="13" />
          <span>{{ confirmState.note }}</span>
          <div class="sa-confirm-btns">
            <button
              type="button"
              class="sa-act-btn is-danger"
              :disabled="busy"
              @click="purgeRequest(confirmState.id, confirmState.payload, confirmState.note)"
            >确认彻底删除</button>
            <button type="button" class="sa-plain sa-act-cancel" @click="confirmState = null">取消</button>
          </div>
        </div>
      </div>

      <div v-if="notice" class="sa-q-notice-wrap">
        <div class="sa-notice-bar sa-notice-tight" :data-tone="notice.tone" role="status">
          <Icon :name="notice.tone === 'ok' ? 'check' : 'alert'" :size="14" />
          <span class="sa-notice-text">{{ notice.text }}</span>
          <button type="button" class="sa-plain sa-notice-close" aria-label="关闭提示" @click="notice = null">
            <Icon name="close" :size="13" />
          </button>
        </div>
      </div>

      <div class="sa-log-list">
        <div v-if="error" class="sa-modal-err">
          <div class="sa-warn" role="alert">{{ error }}</div>
        </div>
        <div v-else-if="loading && !data.rows.length" class="sa-empty">正在读取回收站…</div>
        <div v-else-if="!data.rows.length" class="sa-state-center sa-log-empty">
          <span class="sa-empty-ico"><Icon name="archive" :size="20" /></span>
          <strong>回收站为空</strong>
          <p>清理无主文件或移除独占种子时，文件会先同卷暂存至此，可随时一键还原或彻底清空。</p>
        </div>
        <div v-else class="sa-log-items">
          <div v-for="row in data.rows" :key="row.id" class="sa-q-row" :data-selected="selectedIds.has(row.id)">
            <label class="sa-q-check">
              <input
                type="checkbox"
                class="sa-row-check"
                :checked="selectedIds.has(row.id)"
                @change="toggleSelect(row.id)"
              />
            </label>
            <div class="sa-q-info">
              <div class="sa-q-title">
                <strong :title="row.original_path">{{ splitRelativePath(row.original_path, row.root).name }}</strong>
                <span class="sa-file-size">{{ bytes(row.size) }}</span>
              </div>
              <div class="sa-q-meta">
                <code :title="row.original_path">{{ splitRelativePath(row.original_path, row.root).dir || row.root }}</code>
                <span class="sa-log-time">{{ timestamp(row.moved_at) }}</span>
              </div>
            </div>
            <div class="sa-q-actions">
              <button type="button" class="sa-act-btn" :disabled="busy" @click="restoreIds([row.id])">
                <Icon name="undo" :size="11" />还原
              </button>
              <button
                type="button"
                class="sa-act-btn is-danger"
                :disabled="busy"
                @click="purgeRequest('purge-' + row.id, { ids: [row.id] }, `将永久删除「${splitRelativePath(row.original_path, row.root).name}」（${bytes(row.size)}），不可恢复！`)"
              >
                <Icon name="trash" :size="11" />删除
              </button>
            </div>
          </div>
        </div>
      </div>

      <footer class="sa-modal-foot">
        <span class="sa-page-info">
          共 {{ countText(data.total) }} 个文件{{ pages > 1 ? ` · 第 ${page} / ${pages} 页` : '' }}
        </span>
        <div class="sa-modal-btns">
          <button v-if="pages > 1" :disabled="loading || page <= 1" @click="load(page - 1)">上一页</button>
          <button v-if="pages > 1" :disabled="loading || page >= pages" @click="load(page + 1)">下一页</button>
          <button type="button" @click="emit('close')">关闭</button>
        </div>
      </footer>
    </div>
  </div>
</template>
