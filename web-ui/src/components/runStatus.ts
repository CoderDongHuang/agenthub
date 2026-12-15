import { CircleCheck, CircleClose, Clock, Loading, QuestionFilled, Refresh, Remove, Warning } from '@element-plus/icons-vue'
import type { Component } from 'vue'

// Wire aliases and event semantics: docs/status-contract.md
const states: Record<string, [string, string, Component]> = {
  queued: ['排队中', 'muted', Clock], running: ['运行中', 'running', Loading],
  waiting_for_approval: ['等待审批', 'warning', Clock], retrying: ['重试中', 'warning', Refresh],
  completed: ['已完成', 'success', CircleCheck], failed: ['失败', 'error', CircleClose],
  cancelled: ['已取消', 'muted', Remove], partial_failed: ['部分失败', 'error', Warning],
  skipped: ['已跳过', 'muted', Remove], upstream_blocked: ['被上游阻塞', 'warning', Warning],
  unknown: ['未知状态', 'muted', QuestionFilled],
}
export function canonical(raw?: string) {
  const key = String(raw ?? '').toLowerCase()
  if (key === 'pending_approval') return 'waiting_for_approval'
  if (key === 'canceled') return 'cancelled'
  return Object.hasOwn(states, key) ? key : 'unknown'
}
export const statusInfo = (raw?: string) => states[canonical(raw)]!

export function anomalies(events: Array<{ id: number; nodeId?: string | number; eventType: string; status?: string }>) {
  const completed = new Map<string, string>()
  const alerts = new Map<number, string>()
  for (const e of events) {
    const key = e.nodeId == null ? 'execution' : `node:${e.nodeId}`
    const raw = e.status || e.eventType || ''
    const value = raw.toLowerCase().replace(/^(node|execution)_/, '')
    if (completed.has(key) && ['started', 'running', 'queued', 'retrying', 'waiting_for_approval', 'pending_approval', 'failed'].includes(value))
      alerts.set(e.id, `${completed.get(key)} → ${raw}`)
    if (['completed','cancelled','canceled'].includes(value)) completed.set(key, raw)
  }
  return alerts
}
