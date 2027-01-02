<script setup>
import { ref } from 'vue'
import Icon from './Icon.vue'
import { normalizePath, parsePaths } from './client'

const props = defineProps({
  label: { type: String, required: true },
  required: { type: Boolean, default: false },
  hint: { type: String, default: '' },
  placeholder: { type: String, default: '输入容器内路径回车添加，或点右侧浏览…' },
  kind: { type: String, default: 'root' },
  modelValue: { type: Array, default: () => [] },
  errors: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['update:modelValue', 'browse'])
const draft = ref('')

function addPaths(raw) {
  const incoming = parsePaths(raw)
  if (!incoming.length) return
  const next = [...props.modelValue]
  for (const path of incoming) {
    if (!next.includes(path)) next.push(path)
  }
  emit('update:modelValue', next)
}

function submitDraft() {
  if (!draft.value.trim()) return
  addPaths(draft.value)
  draft.value = ''
}

function onPaste(event) {
  const text = event.clipboardData?.getData('text') || ''
  if (!/\r|\n/.test(text)) return
  event.preventDefault()
  addPaths(text)
  draft.value = ''
}

function remove(path) {
  emit('update:modelValue', props.modelValue.filter(item => item !== path))
}

function openBrowse() {
  const seed = normalizePath(draft.value)
  emit('browse', /^(\/|[A-Za-z]:\/)/.test(seed) ? seed : '')
}
</script>

<template>
  <div class="sa-card sa-path-card">
    <div class="sa-path-head">
      <div class="sa-path-head-main">
        <div class="sa-path-title">
          <strong>{{ label }}</strong>
          <span v-if="required" class="sa-req">必填</span>
        </div>
        <p v-if="hint" class="sa-path-desc">{{ hint }}</p>
      </div>
      <span v-if="modelValue.length > 1" class="sa-path-count">{{ modelValue.length }} 项</span>
    </div>

    <div class="sa-path-well">
      <div v-for="path in modelValue" :key="path" class="sa-path-row" :class="{ 'is-error': Boolean(errors[path]) }">
        <span class="sa-path-ico" :data-kind="kind">
          <Icon :name="kind === 'library' ? 'shield' : 'folder'" :size="15" />
        </span>
        <div class="sa-path-info">
          <span class="sa-path-text">{{ path }}</span>
          <small v-if="errors[path]" class="sa-path-err">{{ errors[path] }}</small>
        </div>
        <button type="button" class="sa-plain sa-path-del" :aria-label="'移除 ' + path" @click="remove(path)">
          <Icon name="close" :size="14" />
        </button>
      </div>

      <div class="sa-path-composer" :class="{ 'has-items': modelValue.length > 0 }">
        <Icon name="plus" :size="14" class="sa-composer-ico" />
        <input
          v-model="draft"
          type="text"
          :aria-label="'添加' + label"
          :placeholder="placeholder"
          @keydown.enter.prevent="submitDraft"
          @paste="onPaste"
        />
        <button v-if="draft.trim()" type="button" class="sa-composer-add" @click="submitDraft">添加</button>
        <span class="sa-composer-sep" aria-hidden="true" />
        <button type="button" class="sa-composer-browse" :aria-label="'浏览并添加' + label" @click="openBrowse">
          <Icon name="folderPlus" :size="15" />浏览
        </button>
      </div>
    </div>
  </div>
</template>
