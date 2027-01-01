<script setup>
import css from './audit.css?inline'
defineProps({ title: String })
defineEmits(['close'])
</script>

<template>
  <Teleport to="head"><component :is="'style'" v-text="css" /></Teleport>
  <div class="seed-audit">
    <header>
      <div class="sa-brand">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M3 7 6 3h12l3 4v5M3 7v10a2 2 0 0 0 2 2h5M3 8h18M6 12h2"/>
          <circle cx="16" cy="16" r="4"/><path d="m19 19 3 3"/>
        </svg>
        <strong>{{ title }}</strong>
        <span class="sa-label">只读</span>
      </div>
      <button type="button" aria-label="关闭" @click="$emit('close')">关闭</button>
    </header>
    <slot />
  </div>
</template>
