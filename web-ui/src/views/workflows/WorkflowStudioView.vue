<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
const Drill = import.meta.env.DEV && import.meta.env.VITE_DIAGNOSTICS_DEMO === 'true'
  ? defineAsyncComponent(() => import('./DiagnosticDrill.vue')) : null
import { Check, CircleCheck, Close, Connection, Plus, Promotion, Refresh, SetUp, VideoPlay } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useAuthStore } from '../../stores/auth'
import { useI18n } from 'vue-i18n'
import api from '../../api'
import StatusBadge from '../../components/StatusBadge.vue'
import RunReview from './RunReview.vue'
const view = ref<'graph'|'timeline'|'trace'|'compare'>('graph')
let generation = 0
import { anomalies, canonical, statusInfo } from '../../components/runStatus'

const { locale } = useI18n()
const auth = useAuthStore()
const summaryOnly = ref(false)
const panel = ref('graph')
const meta = ref<{status?:string; initiatorId?:number; startedAt?:string; completedAt?:string; snapshotVersion?:string}>({})
const elapsed = computed(() => {
  const ms = Date.parse(meta.value.completedAt || '') - Date.parse(meta.value.startedAt || '')
  return ms >= 0 ? `${(ms / 1000).toFixed(2)} s` : '—'
})
function inspect(id: NodeId) {
  if (executionId.value) graphPath.value = locate(rootGraph.value, String(id)) || []
  selectedId.value = id
  panel.value = 'detail'
}
function sources(raw: unknown) {
  try {
    const refs = typeof raw === 'string' ? JSON.parse(raw) : raw
    if (Array.isArray(refs)) return refs.map(r => `${r.fromNodeId}.${r.outputKey}`).join('、') || '无上游引用'
  } catch { /* Legacy records can contain plain text. */ }
  return typeof raw === 'string' ? raw : '数据尚不可用'
}
interface NodeRun { dispatchId?: string; requiresReconciliation?: boolean; constraintViolated?: string }

type NodeType = 'entry' | 'agent' | 'approval' | 'tool' | 'output' | 'branch' | 'subflow'
type NodeId = string | number
interface FlowNode { id: NodeId; type: NodeType; title: string; detail: string; x: number; y: number; agentId?: number; prompt?: string; toolName?: string; inputRefs?: Array<{ fromNodeId: NodeId; outputKey: string }> }
interface FlowEdge { source: NodeId; target: NodeId; condition?: string; kind?: 'control' | 'input' }
interface FlowNode { templateId?: number; childGraph?: RunGraph; condition?: {field:string;equals:unknown} }
interface RunGraph { nodes:FlowNode[]; edges:FlowEdge[]; missingFields?:string[] }
interface WorkflowEvent { errorType?:string; missingFields?:string[] }
const rootGraph = ref<RunGraph>()
const graphPath = ref<FlowNode[]>([])
function locate(graph:RunGraph | undefined, id:string):FlowNode[] | undefined {
  if (!graph) return
  if (graph.nodes.some(n=>String(n.id)===id)) return []
  for (const node of graph.nodes) {
    const child = locate(node.childGraph,id)
    if (child) return [node,...child]
  }
}
function openLevel(path:FlowNode[]) {
  graphPath.value = path
  const list = executionGraph.value?.nodes || []
  selectedId.value = list.find(n=>failedNodes.value.some(r=>String(r.nodeId)===String(n.id)))?.id ?? list[0]?.id ?? 1
  panel.value = 'graph'
}
interface Template extends WorkflowResource { template_key?: string }
const parents = ref<Array<{ resource: WorkflowResource; node: FlowNode }>>([])

async function enterChild() {
  if (!workflow.value || executionId.value || saving.value || parents.value.length >= 5) return
  const node = selected.value
  saving.value = true
  try {
    let child: Template
    if (node.templateId) {
      const response = await api.get('/product/workflows/templates') as any
      const template = (response.data as Template[])?.find(item => item.id === node.templateId)
      if (!template) throw new Error('子流程模板不可用')
      child = JSON.parse(JSON.stringify(template))
    } else {
      child = { id: 0, name: node.title, description: '', status: 'draft', updated_at: '', config: {
        nodes: [{ id: 'in', type: 'entry', title: '子流程入口', detail: '', x: 40, y: 80 }], edges: [] } }
    }
    parents.value.push({ resource: workflow.value, node })
    workflow.value = child
    nodes.value = child.config.nodes ||= []
    selectedId.value = nodes.value[0]?.id ?? 1
  } catch (error: any) { ElMessage.error(error.message || '读取子流程失败') }
  finally { saving.value = false }
}

function leaveChild(templateId?: number) {
  const parent = parents.value.pop()
  if (!parent) return
  if (templateId) parent.node.templateId = templateId
  workflow.value = parent.resource
  nodes.value = parent.resource.config.nodes || []
  selectedId.value = parent.node.id
}
interface WorkflowResource { id: number; name: string; description: string; status: string; updated_at: string; config: { version?: number; nodes?: FlowNode[]; edges?: FlowEdge[] } }
interface WorkflowExecution { id: number; status: string; started_at: string; result: { steps?: Array<{ nodeId: NodeId; status: string; errorType?: string }> } }
interface NodeRun { nodeId: NodeId; agentId?: number; status: string; errorType?: string; timestamp?: string; attempt: number; missingFields: string[]; upstreamInputSource?: string; ruleId?: string; suggestedAction?: string; traceId?: string; agentVersion?: number; model?: string }
interface WorkflowEvent { id: number; sequence: number; nodeId?: NodeId; eventType: string; timestamp: string; parentEventId?: number; causationId?: number }

const terminalExecutionStatuses = new Set(['completed', 'failed', 'cancelled', 'waiting_for_approval'])

const defaultNodes: FlowNode[] = [
  { id: 1, type: 'entry', title: '客户请求', detail: 'Web 对话入口', x: 40, y: 135 },
  { id: 2, type: 'agent', title: '理赔材料助手', detail: '读取材料并判断意图', x: 250, y: 60 },
  { id: 3, type: 'approval', title: '金额复核', detail: '超过 ¥5,000 时触发', x: 475, y: 60 },
  { id: 4, type: 'tool', title: '赔付系统', detail: 'refund.execute', x: 700, y: 60 },
  { id: 5, type: 'agent', title: '结果解释', detail: '生成清晰的客户答复', x: 475, y: 220 },
  { id: 6, type: 'output', title: '返回客户', detail: '记录结果与审计', x: 700, y: 220 },
]

const workflow = ref<WorkflowResource | null>(null)
const resources = ref<WorkflowResource[]>([])
const executionId = ref<number>()
const diagnostics = ref<NodeRun[]>([])
const pending = computed(() => diagnostics.value.filter(row => row.requiresReconciliation))

async function reconcile(row: NodeRun, decision: 'applied' | 'not_applied') {
  const id = executionId.value
  if (!id || !auth.isAdmin || transitioning.value) return
  transitioning.value = true
  try {
    let artifact
    if (decision === 'applied') {
      const answer = await ElMessageBox.prompt('已核实的结果对象（JSON）', `登记已执行：${row.nodeId}`, { inputType: 'textarea' })
      artifact = JSON.parse(answer.value)
      if (!artifact || typeof artifact !== 'object' || Array.isArray(artifact)) throw new Error('需要 JSON 对象')
    } else await ElMessageBox.confirm(`确认外部系统未执行 ${row.nodeId}，且没有仍在处理的请求？重试会重新派发。`, '确认未执行')
    if (executionId.value !== id) return
    const response = await api.post(`/workspace/workflow/executions/${id}/transition`, {
      action: 'reconcile', nodeId: row.nodeId, dispatchId: row.dispatchId, attempt: row.attempt, decision, artifact,
    }) as any
    if (response.code !== 200) throw new Error(response.message)
    await loadDiagnostics()
  } catch (e: any) {
    if (e !== 'cancel' && e !== 'close') ElMessage.error(e?.message || '对账失败')
  } finally { transitioning.value = false }
}
const diagnosticError = ref('')
const executionGraph = computed(() => graphPath.value.at(-1)?.childGraph ?? rootGraph.value)
const events = ref<WorkflowEvent[]>([])
const alerts = computed(() => anomalies(events.value))
const currentRuns = computed(() => diagnostics.value.filter(r => String(r.nodeId) === String(selectedId.value)).sort((a,b) => b.attempt - a.attempt))
const activeRun = computed(() => currentRuns.value[0])
const message = ref('请整理这条客户请求并给出处理建议。')
const executions = ref<WorkflowExecution[]>([])
const nodes = ref<FlowNode[]>([])
const selectedId = ref<NodeId>(1)
const loading = ref(false)
const saving = ref(false)
const running = ref(false)
const transitioning = ref(false)
const confirmSideEffects = ref(false)
const canvasNodes = computed(() => executionId.value ? executionGraph.value?.nodes || [] : nodes.value)
const selected = computed(() => canvasNodes.value.find(node => String(node.id) === String(selectedId.value)) || canvasNodes.value[0] || defaultNodes[0])
const lastExecution = computed(() => executions.value[0])
const displayedExecution = computed(() => executions.value.find(item => item.id === executionId.value))
const latestRuns = computed(() => {
  const latest = new Map<string, NodeRun>()
  for (const run of diagnostics.value) {
    const key = String(run.nodeId)
    if (!latest.has(key) || run.attempt >= latest.get(key)!.attempt) latest.set(key, run)
  }
  return latest
})
const failedNodes = computed(() => [...latestRuns.value.values()].filter(run => run.status === 'failed'))
const waitingNodes = computed(() => [...latestRuns.value.values()].filter(run => run.status === 'waiting_for_approval'))
const nodeStates = computed(() => {
  const states = new Map((displayedExecution.value?.result?.steps || []).map(step => [String(step.nodeId), canonical(step.status)]))
  latestRuns.value.forEach((run, id) => states.set(id, canonical(run.status)))
  return states
})
const edges = computed<FlowEdge[]>(() => {
  const control = executionId.value ? executionGraph.value?.edges || [] : workflow.value?.config.edges ?? nodes.value.slice(1).map((node, index) => ({ source: nodes.value[index]!.id, target: node.id }))
  const inputs = canvasNodes.value.flatMap(node => (node.inputRefs || []).map(ref => ({ source: ref.fromNodeId, target: node.id, kind: 'input' as const })))
  return [...control.map(edge => ({ ...edge, kind: 'control' as const })), ...inputs]
})
function reachable(reverse:boolean) {
  const affected = new Set(failedNodes.value.map(run => String(run.nodeId)))
  let changed = true
  while (changed) {
    changed = false
    for (const edge of edges.value) {
      const [from,to] = reverse ? [edge.target,edge.source] : [edge.source,edge.target]
      if (affected.has(String(from)) && !affected.has(String(to))) {
        affected.add(String(to))
        changed = true
      }
    }
  }
  return affected
}
const affectedNodes = computed(()=>reachable(false))
const upstream = computed(()=>reachable(true))
const connectors = computed(() => edges.value.flatMap(edge => {
  const source = canvasNodes.value.find(node => String(node.id) === String(edge.source))
  const target = canvasNodes.value.find(node => String(node.id) === String(edge.target))
  if (!source || !target) return []
  const x = source.x + 174, y = source.y + 42, dx = target.x - x, dy = target.y + 42 - y
  return [{ ...edge, style: { left: x + 'px', top: y + 'px', width: Math.hypot(dx, dy) + 'px', transform: 'rotate(' + Math.atan2(dy, dx) + 'rad)' } }]
}))

const typeLabel: Record<NodeType, string> = { entry: '入口', agent: 'Agent', approval: '审批', tool: '工具', output: '输出', branch: '条件', subflow: '子流程' }

async function createWorkflow() {
  const config = { version: 1, nodes: [
    { id: 'request', type: 'entry', title: '客户请求', detail: '业务输入', x: 40, y: 80 },
    { id: 'result', type: 'output', title: '处理结果', detail: '上游产物', x: 300, y: 80, inputRefs: [{ fromNodeId: 'request', outputKey: 'message' }] },
  ], edges: [{ source: 'request', target: 'result' }] }
  try {
    const response = await api.post('/workspace/workflow', { name: '工单输入交接', description: '客户请求输入交接验证', status: 'draft', config }) as any
    if (response.code !== 200) throw new Error(response.message)
    resources.value.unshift(response.data)
    await selectWorkflow(response.data.id)
  } catch (error: any) { ElMessage.error(error?.message || '创建失败') }
}

function updateInputRefs(event: Event) {
  try {
    const value = JSON.parse((event.target as HTMLTextAreaElement).value)
    if (!Array.isArray(value) || value.some(ref => !ref || !['string', 'number'].includes(typeof ref.fromNodeId) || typeof ref.outputKey !== 'string')) throw new Error()
    selected.value.inputRefs = value
  } catch { ElMessage.error('输入引用必须为包含 fromNodeId 和 outputKey 的 JSON 数组') }
}

async function selectWorkflow(id: number) {
  workflow.value = resources.value.find(item => item.id === id) || null
  nodes.value = workflow.value ? (workflow.value.config.nodes ||= []) : []
  selectedId.value = nodes.value[0]?.id || 1
  executions.value = []
  executionId.value = undefined
  diagnostics.value = []
  rootGraph.value = undefined
  graphPath.value = []
  events.value = []
  await loadExecutions()
}

async function loadDiagnostics() {
  const request = ++generation
  view.value = 'graph'
  const id = executionId.value
  meta.value = {}
  panel.value = 'graph'
  summaryOnly.value = false
  confirmSideEffects.value = false
  diagnostics.value = []
  rootGraph.value = undefined
  graphPath.value = []
  events.value = []
  diagnosticError.value = ''
  if (!executionId.value) return
  try {
    const response = await api.get('/workspace/workflow/executions/' + executionId.value + '/diagnostics') as any
    if (response.code !== 200) throw new Error(response.message)
    if (id !== executionId.value || request !== generation) return
    summaryOnly.value = response.data.summaryOnly === true
    meta.value = response.data
    diagnostics.value = (response.data.nodeRuns || []).map((r: NodeRun) => ({ ...r, status: canonical(r.status) === 'unknown' ? r.status : canonical(r.status), missingFields: r.missingFields || [] }))
    const graph = response.data.graph
    function layout(g:RunGraph):RunGraph {
      return {...g,nodes:g.nodes.map((n,i)=>({...n,x:n.x ?? 30+i%3*220,y:n.y ?? 50+Math.floor(i/3)*136,
        childGraph:n.childGraph ? layout(n.childGraph) : undefined}))}
    }
    if (Array.isArray(graph?.nodes)) rootGraph.value = layout(graph)
    selectedId.value = failedNodes.value[0]?.nodeId ?? waitingNodes.value[0]?.nodeId ?? graph?.nodes?.[0]?.id ?? 1
    graphPath.value = locate(rootGraph.value,String(selectedId.value)) || []
    events.value = [...(response.data.events || [])].sort((a,b) => a.sequence-b.sequence)
    if (!diagnostics.value.length) diagnosticError.value = '节点数据尚不可用'
    if (response.data.missingFields?.length) diagnosticError.value = 'UNKNOWN · 缺失 ' + response.data.missingFields.join(', ')
  } catch { if (id === executionId.value && request === generation) diagnosticError.value = '诊断数据读取失败，请稍后重试' }
}

function editDefinition() {
  summaryOnly.value = false
  executionId.value = undefined
  rootGraph.value = undefined
  graphPath.value = []
  diagnostics.value = []
  events.value = []
  diagnosticError.value = ''
  selectedId.value = nodes.value[0]?.id || 1
}

async function load() {
  loading.value = true
  try {
    const response = await api.get('/workspace/workflow') as any
    if (response.code !== 200) throw new Error(response.message)
    resources.value = response.data || []
    const query = new URLSearchParams(location.search)
    const requested = query.get('workflow')
    const target = requested ? resources.value.find(r=>String(r.id)===requested) : resources.value[0]
    if (requested && !target) throw new Error('指定工作流不可用')
    if (target) await selectWorkflow(target.id)
    const run = query.get('execution')
    if (requested && run) {
      const match = executions.value.find(e=>String(e.id)===run)
      if (!match) {
        editDefinition()
        throw new Error('指定运行不在可用记录中')
      }
      executionId.value=match.id
      await loadDiagnostics()
    }
  } catch (error: any) {
    ElMessage.error(error?.message || '工作流读取失败')
  } finally {
    loading.value = false
  }
}
async function loadExecutions() {
  if (!workflow.value) return
  const response = await api.get(`/workspace/workflow/${workflow.value.id}/executions`) as any
  if (response.code !== 200) throw new Error(response.message || '执行记录读取失败')
  executions.value = response.data || []
  if (!executionId.value && executions.value[0]) executionId.value = executions.value[0].id
  await loadDiagnostics()
}
async function refreshExecutions() {
  try { await loadExecutions() }
  catch (error: any) { ElMessage.error(error?.message || '执行记录读取失败') }
}
async function transitionExecution(action: 'retry' | 'approve' | 'reject', nodeId?: NodeId) {
  if (!executionId.value || transitioning.value || (action === 'retry' && !confirmSideEffects.value)) return
  transitioning.value = true
  try {
    const response = await api.post('/workspace/workflow/executions/' + executionId.value + '/transition', {
      action, nodeId, confirmSideEffects: action === 'retry' && confirmSideEffects.value,
    }) as any
    if (response.code !== 200) throw new Error(response.message || '操作失败')
    await loadExecutions()
    ElMessage.success('执行状态已更新')
  } catch (error: any) {
    ElMessage.error(error?.message || '操作失败')
  } finally {
    transitioning.value = false
  }
}
async function waitForExecution(executionId: number) {
  const deadline = Date.now() + 90_000
  while (Date.now() < deadline) {
    await new Promise(resolve => window.setTimeout(resolve, 750))
    await loadExecutions()
    const execution = executions.value.find(item => Number(item.id) === executionId)
    if (execution && terminalExecutionStatuses.has(execution.status)) return execution
  }
  throw new Error('流程仍在后台执行，请稍后刷新查看结果')
}
function setComparison(event:Event) {
  const condition = selected.value.condition
  if (!condition) return
  try {
    const value = JSON.parse((event.target as HTMLInputElement).value)
    if (value !== null && typeof value === 'object') throw new Error()
    condition.equals = value
  } catch { condition.equals = undefined; ElMessage.error('请输入 JSON 字符串、数字、布尔值或 null') }
}
function setSources(ids:NodeId[]) {
  if (!workflow.value || executionId.value) return
  const keep = edges.value.filter(e=>e.kind==='control' && (String(e.target)!==String(selectedId.value) || e.condition))
  workflow.value.config.edges = [...keep.map(({source,target,condition})=>({source,target,condition})),...ids.map(source=>({source,target:selectedId.value}))]
}
function branchTargets(condition:string) {
  return (workflow.value?.config.edges || []).filter(e=>String(e.source)===String(selectedId.value) && e.condition===condition).map(e=>e.target)
}
function setTargets(condition:string, targets:NodeId[]) {
  if (!workflow.value || executionId.value) return
  const keep = (workflow.value.config.edges || []).filter(e=>String(e.source)!==String(selectedId.value) || e.condition!==condition)
  workflow.value.config.edges = [...keep,...targets.map(target=>({source:selectedId.value,target,condition}))]
}
function checkDraft() {
  for (const node of nodes.value.filter(n=>n.type==='branch')) {
    if (!node.condition?.field.trim() || node.condition.equals === undefined) throw new Error('请填写分支字段和比较值')
    if (!edges.value.some(e=>e.kind==='control' && e.source===node.id && e.condition)) throw new Error('请选择分支出口')
  }
  const remaining = new Set(nodes.value.map(n=>String(n.id)))
  for (const edge of edges.value) if (!remaining.has(String(edge.source)) || !remaining.has(String(edge.target))) throw new Error('引用节点不存在')
  while (remaining.size) {
    const ready = [...remaining].filter(id=>!edges.value.some(e=>String(e.target)===id && remaining.has(String(e.source))))
    if (!ready.length) throw new Error('依赖存在循环，请检查出口和输入引用')
    ready.forEach(id=>remaining.delete(id))
  }
}
async function save() {
  if (!workflow.value || saving.value || executionId.value) return false
  saving.value = true
  try {
    checkDraft()
    if (nodes.value.some(node => node.type === 'subflow' && !node.templateId)) throw new Error('请先保存子流程')
    if (parents.value.length) {
      const child = workflow.value as Template
      const response = await api.post('/product/workflows/templates', {
        name: child.name, templateKey: child.template_key, description: child.description, config: child.config,
      }) as any
      if (response.code !== 200 || !response.data?.id) throw new Error(response.message || '子流程保存失败')
      leaveChild(response.data.id)
      ElMessage.success('已生成子流程版本，请保存父流程')
      return true
    }
    const response = await api.put(`/workspace/workflow/${workflow.value.id}`, {
      name: workflow.value.name,
      description: workflow.value.description,
      status: 'draft',
      config: { ...workflow.value.config, version: Number(workflow.value.config.version || 1) + 1, nodes: nodes.value },
    }) as any
    if (response.code !== 200) throw new Error(response.message || '保存失败')
    workflow.value = response.data
    nodes.value = response.data.config.nodes || []
    const index = resources.value.findIndex(item => item.id === workflow.value?.id)
    if (index >= 0) resources.value[index] = response.data
    ElMessage.success('流程草稿已保存到工作区')
    return true
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败')
    return false
  } finally {
    saving.value = false
  }
}
function addApproval() {
  addNode('approval', '人工复核', '等待人工审批')
}
function addNode(type: NodeType, title: string, detail: string) {
  const id = 'n-' + crypto.randomUUID().slice(0, 12)
  const previous = nodes.value.at(-1)
  if (!workflow.value) return
  workflow.value.config.edges ??= nodes.value.slice(1).map((n,i)=>({source:nodes.value[i]!.id,target:n.id}))
  if (previous && previous.type !== 'branch' && !nodes.value.some(n=>n.type==='branch')) workflow.value.config.edges.push({ source: previous.id, target: id })
  nodes.value.push({ id, type, title, detail, x: 40 + (nodes.value.length % 4) * 220, y: 60 + Math.floor(nodes.value.length / 4) * 160 })
  if (type==='branch') nodes.value.at(-1)!.condition = {field:'message',equals:''}
  selectedId.value = id
}
async function runFlow() {
  if (running.value || !workflow.value || parents.value.length) return
  running.value = true
  try {
    if (!(await save())) return
    const response = await api.post(`/workspace/workflow/${workflow.value.id}/run`, { message: message.value }) as any
    if (response.code !== 200) throw new Error(response.message)
    executionId.value = Number(response.data?.executionId || response.data?.id)
    const execution = executionId.value ? await waitForExecution(executionId.value) : response.data
    const statusMessages: Record<string, string> = {
      completed: '流程执行完成',
      waiting_for_approval: '流程正在等待人工审批',
      queued: '节点已进入执行队列',
      failed: '流程执行失败，请查看节点诊断',
      cancelled: '流程已取消',
    }
    const executionStatus = execution?.status || response.data?.status || 'queued'
    const notification = statusMessages[executionStatus] || `流程状态：${executionStatus}`
    if (executionStatus === 'completed') ElMessage.success(notification)
    else if (executionStatus === 'failed') ElMessage.error(notification)
    else ElMessage.warning(notification)
  } catch (error: any) {
    ElMessage.error(error?.message || '流程运行失败')
  } finally {
    running.value = false
  }
}
onMounted(load)
</script>

<template>
  <div class="console-page workflow-page" v-loading="loading">
    <div class="console-page-head">
      <div class="console-page-head__copy"><span>多 Agent 协作</span><h1>流程编排</h1><p>把 Agent、工具、判断与人工审批组成一条可观察、可复用的业务流程。</p></div>
      <div v-if="parents.length" class="console-page-actions">
        <button class="console-secondary" :disabled="saving" @click="leaveChild()">放弃并返回</button>
        <button class="console-primary" :disabled="saving" @click="save"><el-icon><Check /></el-icon>保存子流程版本</button>
      </div>
      <div v-else class="console-page-actions"><button class="console-secondary" :disabled="saving" @click="createWorkflow"><el-icon><Plus /></el-icon> 新建流程</button><button class="console-secondary" :disabled="saving || !workflow || Boolean(executionId)" @click="save"><el-icon><Check /></el-icon> {{ saving ? '保存中' : '保存草稿' }}</button><button class="console-primary" :disabled="running || saving || !workflow || Boolean(executionId)" @click="runFlow"><el-icon><VideoPlay /></el-icon> {{ running ? '正在执行' : '运行流程' }}</button></div>
    </div>

    <component v-if="Drill" :is="Drill" />
    <section v-if="executionId" class="run-head" aria-label="运行详情">
      <strong>{{ workflow?.name }} / #{{ executionId }}</strong><StatusBadge :status="meta.status || displayedExecution?.status" />
      <span v-if="!summaryOnly">耗时 {{ elapsed }} · 发起人 {{ meta.initiatorId ?? '—' }} · 快照 {{ meta.snapshotVersion ?? '—' }}</span>
      <b v-if="failedNodes.length">{{ failedNodes.length }} 个失败节点</b>
      <span v-if="summaryOnly">仅节点摘要</span>
      <button class="console-secondary" @click="editDefinition">编辑定义</button>
    </section>
    <section v-else class="workflow-summary">
      <div><span class="summary-icon sage"><el-icon><Connection /></el-icon></span><strong>{{ workflow?.name || '流程编排' }}</strong><small>{{ canvasNodes.length }} {{ locale === 'en-US' ? 'nodes' : '个节点' }} · 配置持久化到工作区</small></div>
      <div><span>失败节点</span><strong>{{ failedNodes.length }}</strong><small>{{ diagnosticError || '当前运行诊断' }}</small></div>
      <div><span>审批节点</span><strong>{{ canvasNodes.filter(node => node.type === 'approval').length }}</strong><small>执行到审批节点时暂停</small></div>
      <div><span>最近执行</span><StatusBadge v-if="lastExecution" :status="lastExecution.status" /><small>{{ lastExecution?.started_at || '尚未产生执行记录' }}</small></div>
    </section>

    <section v-if="parents.length" class="execution-controls">{{ parents.map(item => item.resource.name).join(' / ') }} / {{ workflow?.name }}</section>
    <section v-else class="execution-controls" :inert="saving">
      <el-select :model-value="workflow?.id" placeholder="选择工作流" aria-label="选择工作流" @change="selectWorkflow"><el-option v-for="item in resources" :key="item.id" :value="item.id" :label="item.name" /></el-select>
      <el-select v-model="executionId" placeholder="选择执行记录" aria-label="选择执行记录" @change="loadDiagnostics"><el-option v-for="item in executions" :key="item.id" :value="item.id" :label="'#' + item.id + ' · ' + statusInfo(item.status)[0]">#{{ item.id }} · <StatusBadge :status="item.status" /></el-option></el-select>
      <el-input v-model="message" aria-label="业务输入" placeholder="业务输入" />
    </section>

    <section v-if="executionId" class="execution-actions" aria-label="执行操作">
      <button class="console-secondary" :disabled="transitioning" @click="refreshExecutions"><el-icon><Refresh /></el-icon>刷新执行</button>
      <div v-for="row in pending" :key="row.dispatchId" class="approval-actions">
        <span>待对账：{{ row.nodeId }} · {{ row.dispatchId }}</span>
        <template v-if="auth.isAdmin">
          <button class="console-secondary" :disabled="transitioning" @click="reconcile(row, 'applied')">登记已执行</button>
          <button class="console-secondary" :disabled="transitioning" @click="reconcile(row, 'not_applied')">确认未执行</button>
        </template>
      </div>
      <template v-if="displayedExecution?.status === 'failed' && !summaryOnly && !pending.length">
        <label><input v-model="confirmSideEffects" type="checkbox" />我已核对外部动作并确认重试的副作用</label>
        <button class="console-secondary" :disabled="!confirmSideEffects || transitioning" @click="transitionExecution('retry')"><el-icon><Refresh /></el-icon>重试执行</button>
      </template>
      <div v-for="node in displayedExecution?.status === 'waiting_for_approval' ? waitingNodes : []" :key="node.nodeId" class="approval-actions">
        <span>{{ node.nodeId }}</span>
        <button class="console-secondary" :disabled="transitioning" @click="transitionExecution('approve', node.nodeId)"><el-icon><Check /></el-icon>批准</button>
        <button class="console-secondary" :disabled="transitioning" @click="transitionExecution('reject', node.nodeId)"><el-icon><Close /></el-icon>拒绝</button>
      </div>
    </section>
    <nav v-if="executionId && !summaryOnly" class="execution-actions" aria-label="复盘视图">
      <button v-for="(label,key) in {graph:'流程图',timeline:'时间线',trace:'Trace',compare:'运行对比'}" :key="key" :aria-pressed="view===key" :class="view===key?'console-primary':'console-secondary'" @click="view=key">{{ label }}</button>
    </nav>
    <RunReview v-if="executionId && !summaryOnly && (view==='trace'||view==='compare')" :key="executionId" :mode="view" :runs="diagnostics" :options="executions.filter(e=>e.id!==executionId).map(e=>e.id)" />
    <nav v-if="executionId && !summaryOnly && view==='graph'" class="run-tabs" aria-label="运行视图">
      <button :aria-pressed="panel==='graph'" @click="panel='graph'">依赖图</button>
      <button :aria-pressed="panel==='detail'" @click="panel='detail'">详情</button>
    </nav>
    <div v-if="!summaryOnly && (!executionId || view==='graph')" class="studio-shell" :class="{ 'run-mode': executionId, 'show-detail': panel==='detail' }" :inert="saving">
      <aside v-if="!executionId" class="node-palette">
        <div class="studio-title"><span>添加节点</span><small>单击添加到画布</small></div>
        <button v-if="!parents.length" @click="addApproval"><el-icon><CircleCheck /></el-icon><span><strong>人工审批</strong><small>在高风险动作前暂停</small></span><el-icon><Plus /></el-icon></button>
        <button v-if="parents.length < 5" @click="addNode('subflow', '子流程', '子流程')"><el-icon><Connection /></el-icon><strong>子流程</strong><el-icon><Plus /></el-icon></button>
        <button @click="addNode('agent', '处理请求', 'Agent')"><el-icon><SetUp /></el-icon><span><strong>Agent</strong><small>处理业务输入</small></span><el-icon><Plus /></el-icon></button>
        <button @click="addNode('branch','条件判断','条件分支')"><el-icon><Connection /></el-icon><strong>条件分支</strong><el-icon><Plus /></el-icon></button>
        <button @click="addNode('output', '处理结果', '输出')"><el-icon><Promotion /></el-icon><span><strong>输出</strong><small>返回节点产物</small></span><el-icon><Plus /></el-icon></button>
      </aside>

      <section class="flow-canvas">
        <button v-if="graphPath.length" class="console-secondary" @click="openLevel(graphPath.slice(0,-1))">返回上层 · {{ graphPath.at(-1)?.id }}</button>
        <div class="canvas-toolbar"><span>{{ executionId ? '依赖图' : workflow?.name }}</span><span v-if="executionId">{{ canvasNodes.length }} 个节点 · {{ edges.length }} 条依赖</span><b v-else>草稿</b></div>
        <p v-if="executionId && canvasNodes.length && !Array.isArray(executionGraph?.edges)" class="snapshot-warning">依赖数据尚不可用</p>
        <div class="canvas-grid">
          <p v-if="executionId && !canvasNodes.length" class="snapshot-warning">{{ diagnosticError || 'UNKNOWN · 缺少当次执行的定义快照' }}</p>
          <span v-for="(edge, index) in connectors" :key="index" class="connector" :class="[edge.kind, { affected: affectedNodes.has(String(edge.source)), upstream: upstream.has(String(edge.target)) }]" :style="edge.style" :data-source="edge.source" :data-target="edge.target"><small>{{ edge.condition }}</small></span>
          <button v-for="node in canvasNodes" :key="node.id" :data-node-id="node.id" :class="['flow-node-card', node.type, nodeStates.get(String(node.id)), { selected: String(selectedId) === String(node.id), affected: affectedNodes.has(String(node.id)) }]" :style="{ left: `${node.x}px`, top: `${node.y}px` }" @click="inspect(node.id)">
            <StatusBadge v-if="executionId" :status="latestRuns.get(String(node.id))?.status || nodeStates.get(String(node.id))" /><span v-else>{{ typeLabel[node.type] }}</span><strong>{{ node.title || node.id }}</strong><small>{{ executionId ? latestRuns.get(String(node.id))?.errorType || (upstream.has(String(node.id)) ? '失败上游' : typeLabel[node.type]) : node.detail }}</small><i />
          </button>
        </div>
      </section>

      <aside v-if="canvasNodes.length || executionId" class="property-panel">
        <div class="studio-title"><span>{{ executionId ? '节点详情' : '节点设置' }}</span><small>#{{ selectedId }}</small></div>
        <template v-if="executionId">
          <button v-if="selected.childGraph" class="console-secondary" @click="openLevel([...graphPath,selected])">查看历史子图</button>
          <p v-else-if="selected.type==='subflow'">子流程快照尚不可用</p>
          <p v-if="!activeRun">节点数据尚不可用</p>
          <template v-else>
            <StatusBadge :status="activeRun.status" />
            <h3>{{ activeRun.errorType || activeRun.nodeId }}</h3>
            <p v-if="activeRun.agentId">Agent #{{ activeRun.agentId }}</p>
            <p>上游来源：{{ sources(activeRun.upstreamInputSource) }}</p>
            <p v-if="activeRun.suggestedAction" class="advice">{{ activeRun.suggestedAction }}</p>
            <details v-if="activeRun.ruleId"><summary>依据 · {{ activeRun.ruleId }}</summary>匹配记录：{{ activeRun.errorType }} · {{ activeRun.constraintViolated || 'UNKNOWN' }}</details>
            <h4>尝试记录</h4>
            <div v-for="run in currentRuns" :key="run.attempt" class="attempt">#{{ run.attempt }} <StatusBadge :status="run.status" /> {{ run.errorType }}<small>{{ run.timestamp }}</small><p v-if="run.missingFields.length">UNKNOWN · {{ run.missingFields.join(', ') }}</p></div>
          </template>
        </template>
        <fieldset v-if="!executionId || canvasNodes.some(n => String(n.id) === String(selectedId))" :disabled="Boolean(executionId)">
        <button v-if="selected.type === 'subflow' && !executionId" class="console-secondary" @click="enterChild">编辑子流程</button>
        <label><span>节点名称</span><input v-model="selected.title" /></label>
        <template v-if="!executionId">
        <label><span>说明</span><textarea v-model="selected.detail" rows="3" /></label>
        <label v-if="selected.type!=='entry'">控制来源
          <el-select multiple :model-value="edges.filter(e=>e.kind==='control' && !e.condition && String(e.target)===String(selectedId)).map(e=>e.source)" @change="setSources">
            <el-option v-for="n in nodes.filter(x=>x.id!==selectedId && x.type!=='branch')" :key="n.id" :label="n.title+' · '+n.id" :value="n.id" />
          </el-select>
        </label>
        <template v-if="selected.type==='branch' && selected.condition">
          <label>判断字段<input v-model.trim="selected.condition.field" /></label>
          <label>等于（JSON 值）<input :key="selected.id" :value="JSON.stringify(selected.condition.equals)" @change="setComparison" /></label>
          <label v-for="flag in ['true','false']" :key="flag">{{ flag==='true'?'成立出口':'不成立出口' }}
            <el-select multiple :model-value="branchTargets(flag)" @change="setTargets(flag,$event)">
              <el-option v-for="n in nodes.filter(x=>x.id!==selectedId)" :key="n.id" :label="n.title+' · '+n.id" :value="n.id" />
            </el-select>
          </label>
        </template>
        <label v-if="selected.type === 'agent'"><span>Agent ID</span><input v-model.number="selected.agentId" type="number" min="1" /></label>
        <label v-if="selected.type === 'agent'"><span>处理要求</span><textarea v-model="selected.prompt" rows="3" /></label>
        <label v-if="selected.type === 'tool'"><span>工具名称</span><input v-model="selected.toolName" /></label>
        <label><span>输入引用</span><textarea :key="String(selected.id)" :value="JSON.stringify(selected.inputRefs || [], null, 2)" rows="5" @change="updateInputRefs" /></label>
        </template></fieldset>
        <dl v-if="activeRun" class="trace-identity">
          <dt>版本</dt><dd>{{ activeRun.agentVersion ?? 'UNKNOWN' }}</dd>
          <dt>模型</dt><dd>{{ activeRun.model || 'UNKNOWN' }}</dd>
          <dt>Trace</dt><dd>{{ activeRun.traceId || 'UNKNOWN' }}</dd>
        </dl>
      </aside>
    </div>
    <section class="failure-list" aria-label="节点诊断">
      <h2>节点诊断</h2>
      <p v-if="diagnosticError" role="alert">{{ diagnosticError }}</p>
      <table v-if="summaryOnly"><thead><tr><th>节点</th><th>Agent</th><th>状态</th><th>错误类型</th><th>时间</th><th>上游来源</th></tr></thead>
        <tbody><tr v-for="run in diagnostics" :key="run.nodeId"><td>{{ run.nodeId }}</td><td>{{ run.agentId ?? '—' }}</td><td><StatusBadge :status="run.status" /></td><td>{{ run.errorType || '—' }}</td><td>{{ run.timestamp || '未知' }}</td><td>{{ sources(run.upstreamInputSource) }}</td></tr></tbody>
      </table>
      <p v-else-if="!failedNodes.length">{{ diagnosticError ? '数据尚不可用' : executionId ? '当前没有失败节点记录' : '暂无执行记录' }}</p>
      <table v-else><thead><tr><th>节点</th><th>Agent</th><th>错误类型</th><th>时间</th><th>尝试</th><th>缺失字段</th><th>建议</th></tr></thead>
        <tbody><tr v-for="run in failedNodes" :key="String(run.nodeId) + run.attempt" @click="inspect(run.nodeId)">
          <td><button class="console-secondary" @click.stop="inspect(run.nodeId)">{{ run.nodeId }}</button></td><td>{{ run.agentId ?? '—' }}</td><td>{{ run.errorType || 'UNKNOWN' }}</td><td>{{ run.timestamp || 'UNKNOWN' }}</td><td>{{ run.attempt }}</td><td>{{ run.missingFields.join(', ') || '—' }}</td><td>{{ run.suggestedAction || '—' }}<small v-if="run.ruleId"> · {{ run.ruleId }}</small></td>
        </tr></tbody>
      </table>
    </section>
    <details v-if="executionId && !summaryOnly && (view==='timeline'||view==='graph')" class="execution-timeline" aria-label="执行时间线" :open="view==='timeline'||alerts.size > 0">
      <summary>执行时间线 · {{ events.length }} 条记录</summary>
      <p v-for="[id, raw] in alerts" :key="id" role="alert">状态异常 · 事件 {{ id }} · {{ raw }}</p>
      <p v-if="!events.length">UNKNOWN · 暂无事件记录</p>
      <ol v-else><li v-for="event in events" :key="event.id" :data-sequence="event.sequence"><strong>#{{ event.sequence ?? 'UNKNOWN' }} · {{ event.eventType || 'UNKNOWN' }}</strong><span>{{ event.nodeId || '流程' }} · {{ event.timestamp }} {{ event.errorType }}</span><small v-if="event.missingFields?.length">UNKNOWN · 缺失 {{ event.missingFields.join(', ') }}</small><small v-if="event.parentEventId || event.causationId">父事件 {{ event.parentEventId || '—' }} · 来源事件 {{ event.causationId || '—' }}</small></li></ol>
    </details>
  </div>
</template>

<style scoped>
.execution-actions, .approval-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.execution-actions { padding: 12px 0; }
.execution-actions label { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.execution-actions button { flex-shrink: 0; }
.workflow-summary { display: grid; grid-template-columns: 1.4fr repeat(3, .65fr); border: 1px solid var(--console-line); border-radius: 8px; background: white; overflow: hidden; }
.workflow-summary > div { min-height: 108px; padding: 18px; display: flex; flex-direction: column; border-right: 1px solid var(--console-line); }
.workflow-summary > div:last-child { border-right: 0; }
.workflow-summary > div:first-child { display: grid; grid-template-columns: 44px 1fr; align-content: center; gap: 0 12px; }
.summary-icon { grid-row: 1 / 3; width: 44px; height: 44px; display: grid; place-items: center; border-radius: 8px; background: var(--console-primary-soft); color: var(--console-primary-dark); font-size: 20px; }
.workflow-summary span:not(.summary-icon) { color: var(--console-muted); font-size: 12px; }
.workflow-summary strong { margin-top: auto; font-size: 18px; }
.workflow-summary > div:first-child strong { margin-top: 3px; font-size: 14px; }
.workflow-summary small { margin-top: 5px; color: #8b958f; font-size: 12px; }
.studio-shell { height: 610px; margin-top: 16px; display: grid; grid-template-columns: 220px minmax(650px, 1fr) 250px; border: 1px solid var(--console-line); border-radius: 8px; background: white; overflow: hidden; }
.node-palette, .property-panel { padding: 16px; background: #fbfcfa; }
.node-palette { border-right: 1px solid var(--console-line); }
.property-panel { border-left: 1px solid var(--console-line); }
.studio-title { min-height: 36px; display: flex; justify-content: space-between; align-items: start; }
.studio-title span { font-size: 12px; font-weight: 750; }
.studio-title small { color: #929c96; font-size: 12px; }
.node-palette > button { width: 100%; min-height: 64px; margin-top: 8px; padding: 10px; display: grid; grid-template-columns: 28px 1fr 18px; gap: 7px; align-items: center; border: 1px solid var(--console-line); border-radius: 7px; background: white; color: var(--console-ink); font: inherit; text-align: left; cursor: pointer; }
.node-palette > button:hover { border-color: #a9bbae; background: var(--console-primary-soft); }
.node-palette > button > .el-icon:first-child { color: var(--console-primary); font-size: 18px; }
.node-palette > button span { display: flex; flex-direction: column; gap: 4px; }
.node-palette > button strong { font-size: 12px; }
.node-palette > button small { color: var(--console-muted); font-size: 12px; line-height: 1.4; }
.template-note { margin-top: 22px; padding: 14px; border-radius: 7px; background: var(--console-blue-soft); color: #526c7d; }
.template-note strong { font-size: 12px; }
.template-note p { margin-top: 7px; font-size: 12px; line-height: 1.6; }
.flow-canvas { min-width: 0; display: flex; flex-direction: column; overflow-x: auto; }
.canvas-toolbar { height: 48px; flex: 0 0 48px; padding: 0 16px; display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid var(--console-line); color: var(--console-muted); font-size: 12px; }
.canvas-toolbar b { display: flex; align-items: center; gap: 6px; color: #849089; font-size: 12px; font-weight: 500; }
.canvas-toolbar i { width: 6px; height: 6px; border-radius: 50%; background: var(--console-green); }
.canvas-grid { position: relative; width: 900px; min-height: 560px; background-color: #f8faf7; background-image: radial-gradient(#d9e0da 1px, transparent 1px); background-size: 20px 20px; }
.flow-node-card { position: absolute; width: 174px; min-height: 82px; padding: 12px 14px; display: flex; flex-direction: column; align-items: flex-start; border: 1px solid var(--console-line-strong); border-radius: 8px; background: white; color: var(--console-ink); box-shadow: 0 7px 20px rgba(48,66,56,.07); font: inherit; text-align: left; cursor: pointer; }
.flow-node-card > span { color: var(--console-muted); font-size: 12px; }
.flow-node-card strong { margin-top: 8px; font-size: 12px; }
.flow-node-card small { margin-top: 4px; color: #89938d; font-size: 12px; }
.flow-node-card > i { position: absolute; right: 10px; top: 11px; width: 8px; height: 8px; border-radius: 50%; background: #b8c1bb; }
.flow-node-card.agent { border-top: 3px solid var(--console-blue); }
.flow-node-card.approval { border-top: 3px solid var(--console-yellow); }
.flow-node-card.tool { border-top: 3px solid var(--console-coral); }
.flow-node-card.output, .flow-node-card.entry { border-top: 3px solid var(--console-primary); }
.flow-node-card.selected { outline: 3px solid rgba(82,115,99,.14); border-color: var(--console-primary); }
.flow-node-card.completed > i { background: var(--console-green); }
.flow-node-card.failed { border-color: #b83c3c; }
.flow-node-card.failed > i { background: #b83c3c; }
.flow-node-card.skipped { opacity: .6; }
.flow-node-card.affected:not(.failed) { border-style: dashed; border-color: #b28226; }
.connector.input { background: repeating-linear-gradient(to right, #4182a7 0 5px, transparent 5px 9px); }
.connector.affected { background-color: #b83c3c; }
.property-panel fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
.trace-identity dd { margin: 0 0 8px; overflow-wrap: anywhere; font-size: 12px; }
.trace-identity dt { font-size: 12px; color: var(--console-muted); }
.snapshot-warning { margin: 24px; }
.execution-timeline { margin-top: 20px; border-top: 1px solid var(--console-line); padding-top: 16px; }
.execution-timeline h2 { font-size: 18px; }
.execution-timeline ol { padding-left: 24px; }
.execution-timeline li { padding: 8px 0; overflow-wrap: anywhere; }
.execution-timeline span, .execution-timeline small { display: block; font-size: 12px; color: var(--console-muted); }
.flow-node-card.waiting_for_approval > i { background: #a76b14; }
.execution-controls { display: flex; gap: 12px; margin-top: 16px; }
.execution-controls > * { min-width: 180px; flex: 1; }
.failure-list { margin-top: 20px; overflow-x: auto; }
.failure-list h2 { font-size: 16px; }
.failure-list table { width: 100%; border-collapse: collapse; font-size: 12px; }
.failure-list td, .failure-list th { padding: 12px 8px; text-align: left; border-bottom: 1px solid var(--console-line); }
.node-diagnosis { margin-top: 16px; font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 760px) { .execution-controls { flex-direction: column; } }
.connector { position: absolute; z-index: 0; height: 2px; background: #bfc9c1; transform-origin: left center; }
.property-panel label { display: block; margin-top: 16px; }
.property-panel label > span { display: block; margin-bottom: 7px; color: var(--console-muted); font-size: 12px; font-weight: 700; }
.property-panel input, .property-panel textarea, .property-panel select { width: 100%; padding: 10px; border: 1px solid var(--console-line); border-radius: 6px; outline: 0; background: white; color: var(--console-ink); font: inherit; font-size: 12px; resize: none; }
.property-panel input:focus, .property-panel textarea:focus { border-color: var(--console-primary); }
.policy-toggle { margin-top: 18px; padding: 12px 0; display: flex; justify-content: space-between; align-items: center; border-top: 1px solid var(--console-line); border-bottom: 1px solid var(--console-line); }
.policy-toggle > span { display: flex; flex-direction: column; gap: 4px; }
.policy-toggle strong { font-size: 12px; }
.policy-toggle small { color: var(--console-muted); font-size: 12px; }
.property-tip { margin-top: 18px; padding: 12px; display: flex; gap: 9px; border-radius: 7px; background: var(--console-primary-soft); color: var(--console-primary-dark); }
.property-tip p { display: flex; flex-direction: column; gap: 4px; }
.property-tip strong { font-size: 12px; }
.property-tip span { font-size: 12px; line-height: 1.5; }
@media (max-width: 1200px) { .studio-shell { height: auto; grid-template-columns: 190px minmax(0, 1fr); } .property-panel { grid-column: 1 / -1; border-top: 1px solid var(--console-line); } }
@media (max-width: 760px) { .workflow-summary { grid-template-columns: 1fr 1fr; } .workflow-summary > div { border-bottom: 1px solid var(--console-line); } .workflow-summary > div:first-child { grid-column: 1 / -1; } .studio-shell { height: auto; grid-template-columns: 1fr; overflow: visible; } .node-palette { border-right: 0; border-bottom: 1px solid var(--console-line); } .flow-canvas { min-height: 520px; overflow-x: auto; } }
.run-head,.run-tabs { display:flex;align-items:center;gap:14px;flex-wrap:wrap;font-size:13px;padding:14px 0;border-block:1px solid var(--border);color:var(--text-2);overflow-wrap:anywhere }
.run-head b,.execution-timeline [role=alert] {color:var(--status-error)}
.run-head button {margin-left:auto}
.run-tabs {display:none}
.connector.upstream {background:var(--status-running);height:3px}
.property-panel {overflow:auto}
.studio-shell.run-mode {grid-template-columns:minmax(0,1fr) minmax(300px,34%);background:var(--surface-1);height:540px;color:var(--text-1)}
.run-mode .property-panel {grid-column:auto;overflow:auto;overflow-wrap:anywhere;background:var(--surface-2);font-size:13px;line-height:1.6}
.run-mode .property-panel :is(h3,h4,p,details,.attempt) {margin-top:10px}
.run-mode .advice,.attempt {padding:10px;background:var(--surface-1);border-left:3px solid var(--border)}
.run-mode .advice {border-color:var(--status-warning)}
.attempt small {display:block;color:var(--text-3)}
.run-mode .flow-canvas {min-width:0;overflow:auto}
.run-mode .flow-node-card {background:var(--surface-1);color:var(--text-1);border-color:var(--border)}
.run-mode .flow-node-card.failed,.run-mode .flow-node-card.partial_failed {border-color:var(--status-error)}
.run-mode .flow-node-card.completed {border-top-color:var(--status-success)}
.run-mode .flow-node-card.affected:not(.failed) {border-color:var(--status-error);border-style:dashed}
.run-mode .flow-node-card i {display:none}
.run-mode .flow-node-card :is(strong,small) {white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
summary {cursor:pointer;font-weight:600}
@media(max-width:760px){
  .run-tabs {display:flex}.run-tabs button {background:none;border:0;border-bottom:2px solid transparent;padding:8px;color:var(--text-2)}
  .run-tabs [aria-pressed=true] {border-color:var(--status-running);color:var(--status-running)}
  .studio-shell.run-mode {display:block;height:auto;overflow:hidden}
  .run-mode.show-detail .flow-canvas,.run-mode:not(.show-detail) .property-panel {display:none}
  .run-mode .flow-canvas {min-height:360px;height:55vh}.run-head button {margin-left:0}
}
</style>
