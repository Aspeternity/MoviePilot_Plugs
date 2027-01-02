<script setup>
import css from './audit.css?inline'
import Icon from './Icon.vue'
defineOptions({ inheritAttrs: false })
defineProps({ title: String })
defineEmits(['close'])
</script>

<template>
  <Teleport to="head"><component :is="'style'" v-text="css" /></Teleport>
  <div class="seed-audit">
    <div class="sa-shell">
      <header class="sa-header">
        <span class="sa-mark"><Icon name="scan" :size="23" /></span>
        <h2>{{ title }}</h2>
        <span class="sa-label"><Icon name="shieldCheck" :size="13" />V2 治理</span>
        <span class="sa-spacer"></span>
        <slot name="tools" />
        <button type="button" class="sa-close sa-plain" aria-label="关闭" @click="$emit('close')"><Icon name="close" :size="21" /></button>
      </header>
      <slot />
    </div>
    <slot name="overlay" />
  </div>
</template>
