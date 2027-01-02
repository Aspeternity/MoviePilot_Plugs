<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import Icon from './Icon.vue'
import { actionLabel, countText, errorMessage, request, shortHash, shortSite, timestamp } from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
})
const emit = defineEmits(['close'])

const controller = new AbortController()
const loading = ref(false)
const error = ref('')
const filterAction = ref('')
const page = ref(1)
const data = shallowRef({ total: 0, rows: [] })

const filters = [
  { key: '', label: '全部' },
  { key: 'recheck', label: '校验修复' },
  { key: 'remove_task', label: '移除种子' },
  { key: 'quarantine', label: '移入回收站' },
  { key: 'restore', label: '还原' },
  { key: 'purge', label: '彻底删除' },
]

const pages = computed(() => Math.max(1, Math.ceil((data.value.total || 0) / 40)))

async function load(nextPage = 1) {
  loading.value = true
  error.value = ''
  page.value = nextPage
  try {
    data.value = await request(props, 'logs', {
      number: nextPage,
      action: filterAction.value,
    }, 'get', controller.signal)
  } catch (err) {
    if (err?.name !== 'CanceledError' && err?.name !== 'AbortError') {
      error.value = errorMessage(err, '无法读取操作记录，请稍后重试。')
    }
  } finally {
    loading.value = false
  }
}

function selectFilter(key) {
  if (filterAction.value === key) return
  filterAction.value = key
  load(1)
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
  <div class="sa-modal-mask" role="dialog" aria-modal="true" aria-label="操作记录" @click.self="emit('close')">
    <div class="sa-modal sa-log-modal">
      <header class="sa-modal-head">
        <div class="sa-log-head-title">
          <Icon name="history" :size="17" />
          <h3>操作记录</h3>
          <span class="sa-count">{{ countText(data.total) }} 条</span>
        </div>
        <div class="sa-log-head-tools">
          <button type="button" class="sa-plain sa-icon-btn" :disabled="loading" title="刷新记录" aria-label="刷新记录" @click="load(page)">
            <Icon name="refresh" :size="15" />
          </button>
          <button type="button" class="sa-plain sa-close" aria-label="关闭" @click="emit('close')">
            <Icon name="close" :size="19" />
          </button>
        </div>
      </header>

      <div class="sa-log-bar">
        <div class="sa-seg" role="group" aria-label="筛选操作类型">
          <button
            v-for="item in filters"
            :key="item.key || 'all'"
            type="button"
            :aria-pressed="filterAction === item.key"
            @click="selectFilter(item.key)"
          >{{ item.label }}</button>
        </div>
        <span class="sa-foot-note">保留最近 500 条记录</span>
      </div>

      <div class="sa-log-list">
        <div v-if="error" class="sa-modal-err">
          <div class="sa-warn" role="alert">{{ error }}</div>
        </div>
        <div v-else-if="loading && !data.rows.length" class="sa-empty">正在读取操作记录…</div>
        <div v-else-if="!data.rows.length" class="sa-state-center sa-log-empty">
          <span class="sa-empty-ico"><Icon name="history" :size="20" /></span>
          <strong>暂无操作记录</strong>
          <p>执行重新校验、隔离或清理后，所有操作及结果都会记录在此以便追溯。</p>
        </div>
        <div v-else class="sa-log-items">
          <div v-for="row in data.rows" :key="row.id" class="sa-log-row">
            <div class="sa-log-top">
              <span class="sa-log-status" :data-ok="row.ok">{{ row.ok ? '成功' : '失败' }}</span>
              <span class="sa-log-act">{{ actionLabel(row.action) }}</span>
              <strong class="sa-log-target" :title="row.target">{{ row.target }}</strong>
              <span class="sa-log-time">{{ timestamp(row.at) }}</span>
            </div>
            <div class="sa-log-sub">
              <span class="sa-log-msg" :data-ok="row.ok">{{ row.message }}</span>
              <span v-if="row.detail?.site" class="sa-site-chip">{{ shortSite(row.detail.site) }}</span>
              <code v-if="row.detail?.hash" class="sa-log-hash" :title="row.detail.hash">{{ shortHash(row.detail.hash) }}</code>
            </div>
          </div>
        </div>
      </div>

      <footer class="sa-modal-foot">
        <span class="sa-page-info">
          共 {{ countText(data.total) }} 条{{ pages > 1 ? ` · 第 ${page} / ${pages} 页` : '' }}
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
