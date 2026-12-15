<script setup lang="ts">
import { onMounted, ref } from 'vue'
import api from '../../api'
const enabled = ref(false), busy = ref(false), node = ref('result'), result = ref('')
onMounted(async () => {
  try {
    const r = await api.get('/workspace/diagnostic-drill') as any
    enabled.value = r.code === 200 && r.data === true
  } catch { enabled.value = false }
})
async function probe() {
  if (busy.value) return
  busy.value = true
  result.value = ''
  try {
    const r = await api.post('/workspace/diagnostic-drill', null, {params:{nodeId:node.value}}) as any
    result.value = r.data?.sandbox === true ? `${r.data.nodeId} · ${r.data.errorType} · ${r.data.suggestedAction}` : r.message || '演练数据尚不可用'
  } catch { result.value = '演练不可用' }
  finally { busy.value = false }
}
</script>
<template>
  <section v-if="enabled" class="diagnostic-drill">
    <strong>故障演练模式，不触发真实外部操作</strong>
    <el-input v-model="node" aria-label="演练节点" :disabled="busy" />
    <button class="console-secondary" :disabled="busy" @click="probe">运行隔离演练</button>
    <output>{{ result }}</output>
  </section>
</template>
<style scoped>
.diagnostic-drill {display:flex;flex-wrap:wrap;align-items:center;gap:12px;padding:12px;border:1px solid var(--status-warning);color:var(--status-warning)}
.diagnostic-drill .el-input {width:140px}
</style>
