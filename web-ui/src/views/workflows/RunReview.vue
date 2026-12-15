<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import api from '../../api'
import StatusBadge from '../../components/StatusBadge.vue'
import { canonical } from '../../components/runStatus'

type Run = { nodeId:string|number; status:string; attempt:number; traceId?:string }
type Trace = { status?:string; summaryOnly?:boolean; model?:string; usage_source?:string; cost_source?:string;
  total_cost?:number; input_tokens?:number; output_tokens?:number; provider_error_type?:string;
  spans?:Array<{id:number; span_type:string; status:string; duration_ms?:number}> }
const props = defineProps<{mode:'trace'|'compare'; runs:Run[]; options:number[]}>()
const traces = computed(()=>props.runs.filter(r=>r.traceId))
const baseline = ref<number>()
const traceId = ref('')
const trace = ref<Trace>()
const previous = ref<Run[]>([])
const message = ref('')
const retry = ref(0)
const url = computed(()=>props.mode==='trace'
  ? traceId.value && `/product/traces/${encodeURIComponent(traceId.value)}`
  : baseline.value && `/workspace/workflow/executions/${baseline.value}/diagnostics`)
watch([url,retry], async ([path],_,cleanup)=>{
  let current = true
  cleanup(()=>{current=false})
  previous.value=[]
  trace.value=undefined
  message.value=''
  if(!path) return
  message.value='读取中…'
  try {
    const result = await api.get(path) as any
    if(!current) return
    if(result.code!==200 || !result.data) throw new Error()
    message.value=''
    if(props.mode==='trace') trace.value=result.data
    else if(Array.isArray(result.data.nodeRuns) && result.data.nodeRuns.length && props.runs.length) previous.value=result.data.nodeRuns
    else message.value='节点数据尚不可用'
  } catch { if(current) message.value='读取失败' }
})
function latest(rows:Run[]) {
  const map = new Map<string,Run>()
  for(const row of rows){
    if(row.nodeId==null) continue
    const id=String(row.nodeId)
    if(!map.has(id) || (row.attempt??0) >= (map.get(id)?.attempt??0)) map.set(id,row)
  }
  return map
}
function change(a?:Run,b?:Run){
  if(!a || !b) return a?'本次无记录':'新增记录'
  const from=canonical(a.status), to=canonical(b.status)
  if(from==='unknown'||to==='unknown') return '无法判断'
  if(to==='failed') return from==='failed'?'持续失败':'新增失败'
  if(from==='failed' && to==='completed') return '已修复'
  return from===to?'状态相同':'状态变化'
}
const diff=computed(()=>{
  const a=latest(previous.value), b=latest(props.runs)
  return [...new Set([...a.keys(),...b.keys()])].map(id=>({id,before:a.get(id),after:b.get(id),label:change(a.get(id),b.get(id))}))
})
</script>

<template>
  <section class="review" aria-label="运行复盘">
    <template v-if="mode==='compare'">
      <label v-if="options.length">基准运行 <select v-model="baseline"><option disabled :value="undefined">请选择</option><option v-for="id in options" :key="id" :value="id">#{{ id }}</option></select></label>
      <p v-else>暂无其他运行记录</p>
      <table v-if="previous.length"><thead><tr><th>节点</th><th>基准</th><th>本次</th><th>变化</th></tr></thead>
        <tbody><tr v-for="row in diff" :key="row.id"><td>{{ row.id }}</td><td><StatusBadge v-if="row.before" :status="row.before.status" /></td><td><StatusBadge v-if="row.after" :status="row.after.status" /></td><td>{{ row.label }}</td></tr></tbody>
      </table>
    </template>
    <template v-else>
      <label v-if="traces.length">节点尝试 <select v-model="traceId"><option disabled value="">请选择</option><option v-for="r in traces" :key="r.traceId" :value="r.traceId">{{ r.nodeId }} · #{{ r.attempt }}</option></select></label>
      <p v-else>Trace 数据尚不可用</p>
      <template v-if="trace">
        <StatusBadge :status="trace.status==='success'?'completed':trace.status" />
        <p v-if="trace.summaryOnly">仅 Trace 摘要</p>
        <template v-else>
          <p>模型 {{ trace.model || '未知' }} · 用量来源 {{ trace.usage_source || 'unknown' }}</p>
          <p v-if="['provider','partial'].includes(trace.usage_source || '')">输入 {{ trace.input_tokens ?? '未知' }} · 输出 {{ trace.output_tokens ?? '未知' }} tokens</p>
          <p>估算成本 {{ trace.usage_source==='provider' && trace.cost_source==='estimated_usd' && trace.total_cost!=null ? trace.total_cost+' USD' : '未知' }}</p>
          <p v-if="trace.provider_error_type">供应商错误 {{ trace.provider_error_type }}</p>
          <p v-if="!trace.spans?.length">调用明细尚不可用</p>
          <p v-for="s in trace.spans" :key="s.id">{{ s.span_type }} · <StatusBadge :status="s.status==='success'?'completed':s.status" /> · {{ s.duration_ms==null?'耗时未知':s.duration_ms+' ms' }}</p>
        </template>
      </template>
    </template>
    <p v-if="message" role="status">{{ message }} <button v-if="message==='读取失败'" class="console-secondary" @click="retry++">重试</button></p>
  </section>
</template>

<style scoped>
.review {overflow:auto;overflow-wrap:anywhere;padding:16px 0;border-block:1px solid var(--border)}
select {max-width:70%;padding:8px;background:var(--surface-1);color:var(--text-1);border:1px solid var(--border)}
table {width:100%;table-layout:fixed;text-align:left;margin-top:16px}
td,th {padding:8px 2px}
</style>
