import { create } from 'zustand'
import type {
  HitlPayload, Metrics, NodeName, NodeStatus, Profile, RunSummary, StreamEvent,
} from '../types'
import * as api from '../services/api'

export const NODE_ORDER: NodeName[] = [
  'supervisor', 'architect', 'coder', 'inner_loop_check', 'security_scan',
  'hitl_gate', 'test_generator', 'reviewer', 'deploy_gate', 'deployer',
]

interface ProjectsState {
  runs: RunSummary[]
  profiles: Profile[]
  activeId: string | null
  runStatus: string | null
  runError: string | null
  logs: string[]
  nodes: Record<NodeName, NodeStatus>
  hitl: HitlPayload | null
  metrics: Metrics
  costHistory: number[]
  /** Ordinal of the latest `hitl_request` in this view; reset with the view, so a replay reproduces the same ordinals. */
  gateSeq: number
  /** Bumped on every select(), so re-selecting the same run reopens (and replays) its stream. */
  streamKey: number

  refreshList: () => Promise<void>
  loadProfiles: () => Promise<void>
  start: (prompt: string, profile: string, platform: string | null, mode: api.RunMode) => Promise<void>
  resetRunView: () => void
  select: (id: string) => void
  applyEvent: (ev: StreamEvent) => void
  approve: (feedback?: string) => Promise<void>
  reject: (feedback?: string) => Promise<void>
}

function emptyNodes(): Record<NodeName, NodeStatus> {
  return Object.fromEntries(NODE_ORDER.map((n) => [n, 'idle'])) as Record<NodeName, NodeStatus>
}

function emptyMetrics(): Metrics {
  return { total_cost_usd: 0, iteration_count: 0, security_score: null, review_decision: null }
}

export const useProjectsStore = create<ProjectsState>()((set, get) => ({
  runs: [],
  profiles: [],
  activeId: null,
  runStatus: null,
  runError: null,
  logs: [],
  nodes: emptyNodes(),
  hitl: null,
  metrics: emptyMetrics(),
  costHistory: [],
  gateSeq: 0,
  streamKey: 0,

  async refreshList() {
    set({ runs: (await api.listProjects()).runs })
  },
  async loadProfiles() {
    set({ profiles: (await api.listProfiles()).profiles })
  },
  async start(prompt, profile, platform, mode) {
    const { project_id } = await api.startProject(prompt, profile, platform, mode)
    await get().refreshList()
    get().select(project_id)
  },
  /** Clear everything derived from the event stream. */
  resetRunView() {
    set({
      runStatus: 'pending',
      runError: null,
      logs: [],
      nodes: emptyNodes(),
      hitl: null,
      metrics: emptyMetrics(),
      costHistory: [],
      gateSeq: 0,
    })
  },
  /** Select a run; `useRunStream` (re)connects the stream whenever `streamKey` changes. */
  select(id) {
    get().resetRunView()
    set((s) => ({ activeId: id, streamKey: s.streamKey + 1 }))
  },
  applyEvent(ev) {
    switch (ev.type) {
      case 'run_started':
        set({ runStatus: 'running' })
        break
      case 'log':
        set((s) => ({ logs: [...s.logs, ev.line] }))
        break
      case 'node':
        set((s) => {
          const d = ev.state_delta
          const metrics = { ...s.metrics }
          let costHistory = s.costHistory
          // Cost/iterations are additive reducers server-side: deltas are increments.
          if (typeof d.total_cost_usd === 'number') {
            metrics.total_cost_usd += d.total_cost_usd
            costHistory = [...costHistory, metrics.total_cost_usd]
          }
          if (typeof d.iteration_count === 'number') metrics.iteration_count += d.iteration_count
          if (typeof d.security_score === 'number') metrics.security_score = d.security_score
          if (typeof d.review_decision === 'string') metrics.review_decision = d.review_decision
          return { nodes: { ...s.nodes, [ev.node]: 'complete' }, metrics, costHistory }
        })
        break
      case 'hitl_request':
        set((s) => ({
          hitl: ev.payload,
          runStatus: 'awaiting_hitl',
          nodes: { ...s.nodes, [ev.gate_type === 'security' ? 'hitl_gate' : 'deploy_gate']: 'running' },
          gateSeq: s.gateSeq + 1,
        }))
        void get().refreshList()
        break
      case 'hitl_resolved':
        set({ hitl: null, runStatus: 'running' })
        void get().refreshList()
        break
      case 'completed':
        set({ hitl: null, runStatus: ev.status, runError: ev.error ?? null })
        void get().refreshList()
        break
    }
  },
  async approve(feedback) {
    const id = get().activeId
    if (id) await api.approveHitl(id, 'approve', feedback)
  },
  async reject(feedback) {
    const id = get().activeId
    if (id) await api.approveHitl(id, 'reject', feedback)
  },
}))
