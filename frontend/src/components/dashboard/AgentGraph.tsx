import { useMemo } from 'react'
import { EvaFlow, type EvaFlowGraph } from '@/components/evangelion/flow'
import { EvaStatusPlate } from '@/components/evangelion/sync/status-plate'
import { NODE_ORDER, useProjectsStore } from '@/stores/projects'
import type { NodeName, NodeStatus } from '@/types'
import { nodeTone } from './status'

// Two-row constellation (same shape as the old SVG graph), pipeline order.
const POS: Record<NodeName, [number, number]> = {
  supervisor: [0, 0], architect: [200, 0], coder: [400, 0],
  inner_loop_check: [600, 0], security_scan: [800, 0], hitl_gate: [1000, 0],
  test_generator: [1000, 150], reviewer: [800, 150], deploy_gate: [600, 150],
  deployer: [400, 150],
}

const label = (n: NodeName): string => n.replace(/_/g, ' ')

const STATE_LABEL: Record<NodeStatus, string> = { idle: '', running: 'RUN', complete: 'DONE' }

function buildGraph(nodes: Record<NodeName, NodeStatus>): EvaFlowGraph {
  return {
  nodes: NODE_ORDER.map((n) => ({
    id: n,
    type: 'stack' as const,
    position: { x: POS[n][0], y: POS[n][1] },
    name: label(n),
    namePosition: 'bottom' as const,
    cells: [{ id: `${n}_c`, label: STATE_LABEL[nodes[n]] }],
  })),
  links: NODE_ORDER.slice(0, -1).map((a, i) => {
    const b = NODE_ORDER[i + 1]
    return { id: `${a}-${b}`, from: `${a}.${a}_c`, to: `${b}.${b}_c`, weight: 2 as const }
  }),
  }
}

export default function AgentGraph() {
  const nodes = useProjectsStore((s) => s.nodes)
  const runStatus = useProjectsStore((s) => s.runStatus)

  // EvaFlow only knows ok/breach per cell: a node is lit ("breached") while it
  // is running (waiting on a gate); each cell's label shows RUN / DONE, and the
  // plates below carry the full status.
  const graph = useMemo(() => buildGraph(nodes), [nodes])
  const breached = useMemo(
    () => NODE_ORDER.filter((n) => nodes[n] === 'running').map((n) => `${n}_c`),
    [nodes],
  )

  return (
    <div className="dash-panel">
      <div className="dash-row" style={{ justifyContent: 'space-between' }}>
        <h2 className="dash-h" style={{ margin: 0 }}>Agent Graph</h2>
        {runStatus && <span style={{ color: 'var(--eu-muted)', fontSize: 12 }}>status: {runStatus}</span>}
      </div>
      <div role="img" aria-label="Pipeline agent graph">
        <EvaFlow graph={graph} breached={breached} edgeBreach="either" interactive={false} controls={false} height={300} />
      </div>
      <div className="dash-nodes">
        {NODE_ORDER.map((n) => (
          <EvaStatusPlate key={n} tone={nodeTone(nodes[n])} label={label(n)} labelJp={nodes[n]} />
        ))}
      </div>
    </div>
  )
}
