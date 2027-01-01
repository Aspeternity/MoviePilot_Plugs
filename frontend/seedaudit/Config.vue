<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import Panel from './Panel.vue'
import { request } from './client'

const props = defineProps({
  api: { type: [Object, Function], required: true },
  pluginId: { type: String, required: true },
  initialConfig: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['close', 'save', 'switch'])
const config = reactive({ scopes: {} })
const ready = ref(false)
const error = ref('')
const instances = ref([])
const controller = new AbortController()
const roots = computed(() => [...new Set((config.roots || '').split(/\r?\n/).map(p => p.trim().replace(/\/+$/, '')).filter(Boolean))])
async function load() {
  error.value = ''
  try {
    const data = await request(props, 'status', {}, 'get', controller.signal)
    if (!data.config) throw new Error()
    Object.assign(config, data.config)
    instances.value = data.instances.filter(i => !i.pending)
    ready.value = true
  } catch {
    error.value = '未能读取管理员配置，请检查登录状态和插件版本。'
  }
}
function toggle(item, root, checked) {
  const scope = new Set(config.scopes[item.key] || [])
  if (checked) scope.add(root)
  else scope.delete(root)
  config.scopes[item.key] = [...scope]
}
function save() {
  if (!roots.value.length || roots.value.some(path => !/^(\/|[A-Za-z]:\/)/.test(path))) {
    error.value = '请填写 MP 可见的绝对下载目录，每行一个。'
    return
  }
  if (config.enabled && config.cron.trim().split(/\s+/).length !== 5) {
    error.value = '请使用五段 Cron 表达式。'
    return
  }
  for (const key of Object.keys(config.scopes)) {
    const paths = config.scopes[key].filter(path => roots.value.includes(path))
    config.scopes[key] = paths.length === roots.value.length ? [] : paths
  }
  emit('save', JSON.parse(JSON.stringify(config)))
}
onMounted(load)
onUnmounted(() => controller.abort())
</script>

<template>
  <Panel title="巡检设置" @close="emit('close')">
    <div v-if="!ready && !error" role="status">正在读取下载器配置…</div>
    <form v-if="ready" @submit.prevent="save">
      <section>
        <h3>下载目录</h3>
        <p>填写 MoviePilot 容器能读取的源目录，每行一个。不要填媒体库、临时下载目录或整个磁盘。</p>
        <textarea required v-model="config.roots" rows="3" aria-label="下载目录" placeholder="/data/pt"></textarea>
        <label>媒体库保护目录（选填）<textarea v-model="config.libraries" rows="2" placeholder="/data/library"></textarea></label>
        <label>已有挂载标记文件名（选填）<input v-model.trim="config.marker" placeholder="例如 .volume-ok" /></label>
        <p>填写后，每个下载目录都必须存在此文件。插件不会创建它。</p>
        <label class="sa-toggle"><input type="checkbox" v-model="config.weak" />文件标识不可靠，保护所有无引用文件</label>
      </section>
      <section>
        <h3>下载器与目录</h3>
        <p>每台默认覆盖全部目录，包括新发现的实例。仅在确定存储独立时勾选限定目录。不勾选表示全部。</p>
        <p v-if="!instances.length">尚未发现下载器，请检查 MP 的下载器设置。</p>
        <div v-for="item in instances" :key="item.key" class="sa-row">
          <strong>{{ item.name }}</strong> · {{ item.kind }} · {{ item.status }}
          <p v-for="pair in item.mappings" :key="pair.join('|')">{{ pair[1] }} → {{ pair[0] }}</p>
          <p v-if="!item.mappings.length">沿用相同路径。不同容器路径请在 MP 下载器设置中映射。</p>
          <label v-for="root in roots" :key="root" class="sa-toggle">
            <input type="checkbox" :checked="config.scopes[item.key]?.includes(root)"
                   @change="toggle(item, root, $event.target.checked)" />{{ root }}
          </label>
        </div>
      </section>
      <section>
        <h3>巡检计划</h3>
        <label>无引用观察期（小时）<input type="number" required min="1" max="720" v-model.number="config.hours" /></label>
        <label class="sa-toggle"><input type="checkbox" v-model="config.enabled" />启用定时巡检</label>
        <label v-if="config.enabled">Cron（北京时间，周一为 0）<input required v-model.trim="config.cron" /></label>
        <label class="sa-toggle"><input type="checkbox" v-model="config.notify" />汇总有变化时发送 MP 通知</label>
      </section>
      <p v-if="error" class="sa-warn" role="alert">{{ error }}</p>
      <footer><button type="button" @click="emit('switch')">查看巡检</button><button class="sa-primary" type="submit">保存配置</button></footer>
    </form>
    <div v-else-if="error" role="alert">{{ error }} <button @click="load">重试</button></div>
  </Panel>
</template>
