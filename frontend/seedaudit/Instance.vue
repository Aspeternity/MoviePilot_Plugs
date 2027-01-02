<script setup>
import { computed } from 'vue'
import Icon from './Icon.vue'
const props = defineProps({ item: { type: Object, required: true } })
const driver = computed(() => ({
  qbittorrent: ['qB', 'qBittorrent'], transmission: ['TR', 'Transmission'],
}[props.item.kind] || ['··', props.item.kind]))
const state = computed(() =>
  props.item.excluded || props.item.status === '已排除' ? 'muted'
    : props.item.status === '已核对' ? 'check'
    : props.item.status === '待扫描' ? 'time'
    : 'alert')
const icon = computed(() => state.value === 'muted' ? 'off' : state.value)
</script>

<template>
  <div class="sa-instance">
    <span class="sa-driver" :data-driver="item.kind" :title="driver[1]">{{ driver[0] }}</span>
    <div class="sa-who">
      <div class="sa-who-title">
        <strong>{{ item.name }}</strong>
        <small v-if="!item.name.toLowerCase().includes(driver[1].toLowerCase())">{{ driver[1] }}</small>
      </div>
      <div v-if="$slots.meta" class="sa-who-meta"><slot name="meta" /></div>
    </div>
    <span class="sa-state" :data-state="state"><Icon :name="icon" :size="13" />{{ item.status }}</span>
  </div>
</template>
