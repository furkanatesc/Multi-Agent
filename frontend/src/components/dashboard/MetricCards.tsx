import { line, max, scaleLinear } from 'd3'
import { EvaStatTile } from '@/components/evangelion/sync/stat-tile'
import { EvaMeter } from '@/components/evangelion/meter'
import { useProjectsStore } from '@/stores/projects'

const W = 120
const H = 32

function sparkPath(data: number[]): string {
  if (data.length < 2) return ''
  const x = scaleLinear().domain([0, data.length - 1]).range([0, W])
  const y = scaleLinear().domain([0, max(data) || 1]).range([H - 1, 1])
  return line<number>().x((_, i) => x(i)).y((d) => y(d))(data) ?? ''
}

export default function MetricCards() {
  const m = useProjectsStore((s) => s.metrics)
  const costHistory = useProjectsStore((s) => s.costHistory)

  return (
    <div className="dash-metrics">
      <div>
        <EvaStatTile label="COST" value={m.total_cost_usd.toFixed(3)} unit="USD" caption="" />
        {/* d3 fallback: EVA's Line Chart is a full-size chart, too heavy for a 120px sparkline */}
        <svg width={W} height={H} aria-hidden="true">
          <path d={sparkPath(costHistory)} fill="none" stroke="var(--eu-accent)" strokeWidth={1.5} />
        </svg>
      </div>
      <EvaStatTile label="ITERATIONS" value={m.iteration_count} caption="" />
      <div>
        <EvaStatTile
          label="SECURITY"
          value={m.security_score ?? '—'}
          tone={m.security_score == null ? 'default' : m.security_score >= 80 ? 'ok' : m.security_score >= 50 ? 'warn' : 'alert'}
          caption=""
        />
        {m.security_score != null && (
          <EvaMeter value={m.security_score} min={0} max={100} low={50} high={80} optimum={100} aria-label="Security score" />
        )}
      </div>
      <EvaStatTile label="REVIEW" value={m.review_decision ?? '—'} caption="" />
    </div>
  )
}
