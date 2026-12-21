import type { NodeStatus } from '@/types'

export type Tone = 'neutral' | 'ok' | 'warn' | 'alert'

/** Run status → EVA tone (shared by the status plate and the run list badge). */
export function statusTone(status: string | null): Tone {
  if (status === 'completed') return 'ok'
  if (status === 'failed') return 'alert'
  if (status === 'awaiting_hitl') return 'warn'
  if (status === 'running') return 'neutral'
  return 'neutral'
}

export function nodeTone(s: NodeStatus): Tone {
  return s === 'complete' ? 'ok' : s === 'running' ? 'warn' : 'neutral'
}

export function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}
