<script setup lang="ts">
import { computed } from 'vue'
import { statusInfo, canonical } from './runStatus'
const props = defineProps<{ status?: string }>()
const info = computed(() => statusInfo(props.status))
</script>
<template>
  <span class="run-badge" :style="{color:`var(--status-${info[1]})`}" :title="status">
    <el-icon><component :is="info[2]" /></el-icon>{{ info[0] }}<template v-if="canonical(status)==='unknown' && status"> · {{ status }}</template>
  </span>
</template>
<style scoped>
.run-badge {display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:650;overflow-wrap:anywhere}
</style>
