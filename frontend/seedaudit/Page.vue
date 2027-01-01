<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef } from 'vue'
import Panel from './Panel.vue'
import { request, bytes, labels, timestamp } from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
  show_switch: { type: Boolean, default: true },
})
const emit = defineEmits(['close', 'switch'])
const controller = new AbortController()
const data = shallowRef(null)
const files = shallowRef({ total: 0, rows: [] })
const search = ref('')
const root = ref('')
const category = ref('')
const number = ref(1)
const error = ref('')
const loading = ref(false)
const confirm = ref('')
let timer, serial = 0
const roots = computed(() => data.value?.report?.roots || {})
const totals = computed(() => {
  const counts = {}
  for (const [name, status] of Object.entries(roots.value)) {
    if ((root.value && root.value !== name) || status.error) continue
    for (const [key, value] of Object.entries(status.counts || {})) counts[key] = (counts[key] || 0) + value
  }
  return counts
})
const valid = computed(() => data.value && !data.value.stale && Object.values(roots.value).some(r => !r.error))
const pages = computed(() => Math.max(1, Math.ceil(files.value.total / 40)))

async function query(page = 1) {
  const version = ++serial
  number.value = page
  files.value = { total: 0, rows: [] }
  if (!valid.value) return
  try {
    const response = await request(props, 'files', {
      root: root.value, number: page, search: search.value, category: category.value,
    }, 'get', controller.signal)
    if (version !== serial) return
    if (response.stale) { data.value = { ...data.value, stale: true }; return }
    files.value = response
  } catch {
    if (version === serial) error.value = '无法加载文件记录，请刷新。'
  }
}

async function update(action, params = {}) {
  if (loading.value) return
  clearTimeout(timer)
  loading.value = true
  error.value = ''
  try {
    if (action) {
      const result = await request(props, action, params, 'post', controller.signal)
      if (result.error) error.value = result.error
    }
    data.value = await request(props, 'status', {}, 'get', controller.signal)
    if (data.value.running) {
      timer = setTimeout(() => update(), 2500)
    } else {
      if (!Object.hasOwn(roots.value, root.value)) root.value = ''
      await query()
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
onUnmounted(() => { clearTimeout(timer); controller.abort() })
</script>

<template>
  <Panel title="PT 保种巡检" @close="emit('close')">
    <div class="sa-tools">
      <button v-if="show_switch" @click="emit('switch')">设置</button>
      <button :disabled="loading" @click="update()">刷新</button>
      <button v-if="data?.running" :disabled="loading" @click="update('cancel')">取消巡检</button>
      <button v-else class="sa-primary" :disabled="loading || !data" @click="update('scan')">立即巡检</button>
    </div>
    <p v-if="error || data?.error" class="sa-warn" role="alert">{{ error || data.error }}</p>
    <template v-if="data">
      <div v-if="data.running" class="sa-info" role="status"><strong>{{ data.stage || '巡检中' }}</strong> · 正在显示上轮快照</div>
      <div v-if="!data.config.roots" class="sa-info">先在设置中填写 MP 可以读取的下载目录，再开始巡检。</div>
      <p v-else-if="data.stale" class="sa-info">尚无匹配当前配置的快照，请重新巡检。</p>
      <details :open="data.stale || data.instances.some(i => i.pending || i.status !== '已核对')">
        <summary>下载器 · {{ data.instances.length }} 台</summary>
        <p v-if="!data.instances.length">没有受管实例，已暂停无引用判断。</p>
        <div v-for="i in data.instances" :key="i.key" class="sa-row">
          <div class="sa-flex"><strong>{{ i.name }}</strong><span>{{ i.kind }}</span><b>{{ i.status }}</b></div>
          <p v-if="i.last">上次完整清单 {{ timestamp(i.last) }} · {{ i.count }} 个任务 · 范围外 {{ i.outside }} 个文件</p>
          <p v-if="i.sample">映射样本 · {{ i.sample }}</p>
          <template v-if="i.pending">
            <p>旧实例已离开 MP，确认迁移完成或永久停用后，才可解除其目录保护。</p>
            <button :disabled="data.running || loading" @click="retire(i)">{{ confirm === i.key ? '再次确认退役' : '确认退役' }}</button>
            <button v-if="confirm === i.key" @click="confirm = ''">返回</button>
          </template>
        </div>
      </details>
      <template v-if="!data.stale">
        <p>上轮巡检 {{ timestamp(data.report.at) }}</p>
        <div v-for="(status, path) in roots" :key="path" :class="status.error ? 'sa-warn' : 'sa-row'">
          <strong>{{ path }}</strong>
          <p v-if="status.error">暂停判断 · {{ status.error }}。上次成功 {{ timestamp(status.last) }}</p>
          <p v-else>扫描 {{ status.files }} 个文件 · {{ status.counts.affected }} 个异常任务 · {{ status.counts.hardlinks || 0 }} 个多链接路径</p>
          <p v-if="status.warning && !status.error" class="sa-warn">{{ status.warning }}</p>
        </div>
      </template>
      <section v-if="valid">
        <div class="sa-flex">
          <h3>逐文件核对</h3>
          <select v-if="Object.keys(roots).length > 1" v-model="root" aria-label="目录" @change="query()">
            <option value="">全部有效目录</option>
            <option v-for="(status, path) in roots" :key="path" :disabled="!!status.error" :value="path">{{ path }}</option>
          </select>
        </div>
        <div class="sa-grid">
          <button v-for="(label, key) in labels" :key="key" :aria-pressed="category === key"
                  @click="category = category === key ? '' : key; query()">
            {{ label }} <b>{{ totals[key] || 0 }}</b>
          </button>
          <button :aria-pressed="!category" @click="category = ''; query()">全部</button>
        </div>
        <form class="sa-tools" @submit.prevent="query()">
          <input v-model.trim="search" type="search" aria-label="搜索巡检记录" maxlength="256" placeholder="文件、任务、站点或哈希" />
          <button type="submit">搜索</button>
        </form>
        <p v-if="category === 'review' || category === 'watch'" class="sa-info">只统计已覆盖范围。无引用不代表可以删除，请核对其他下载器、媒体库与自留用途。</p>
        <p role="status">{{ files.total }} 条记录 · 展开查看关联任务</p>
        <details v-for="item in files.rows" :key="item.path">
          <summary><span class="sa-tag" :data-kind="item.category">{{ labels[item.category] }}</span>{{ item.path.slice(item.root.length + 1) }}</summary>
          <p>{{ item.path }} · {{ bytes(item.size) }}</p>
          <p v-if="item.category === 'watch' || item.category === 'review'">自 {{ timestamp(item.since) }} 起未发现任务引用</p>
          <p v-if="item.symbolic">关联软链接或其目标，已保护</p>
          <p v-if="item.nlink > 1">硬链接数 {{ item.nlink }} · 已知的其他路径 {{ item.aliases.length }} 条</p>
          <p v-for="alias in item.aliases" :key="alias">{{ alias }}</p>
          <div class="sa-row" v-for="r in item.refs" :key="r.uid + r.hash">
            <strong>{{ r.client }}</strong> · {{ r.site || '站点未知' }} · {{ r.title }}
            <p>{{ r.hash }} · 应有 {{ bytes(r.expected) }} · {{ r.required ? '核对大小' : r.selected ? '暂不核对' : '未选择' }}</p>
          </div>
        </details>
        <footer v-if="pages > 1">
          <button :disabled="number <= 1" @click="query(number - 1)">上一页</button>
          {{ number }} / {{ pages }}
          <button :disabled="number >= pages" @click="query(number + 1)">下一页</button>
        </footer>
      </section>
    </template>
  </Panel>
</template>
