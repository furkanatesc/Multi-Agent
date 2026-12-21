import { useEffect } from 'react'
import { EvaStatusPlate } from '@/components/evangelion/sync/status-plate'
import { useProjectsStore } from '@/stores/projects'
import { statusTone } from './status'

export default function ProjectList() {
  const runs = useProjectsStore((s) => s.runs)
  const activeId = useProjectsStore((s) => s.activeId)
  const select = useProjectsStore((s) => s.select)
  const refreshList = useProjectsStore((s) => s.refreshList)

  useEffect(() => {
    refreshList().catch(() => {
      /* backend not up yet — list stays empty */
    })
  }, [refreshList])

  return (
    <div className="dash-panel">
      <h2 className="dash-h">Runs</h2>
      {runs.length === 0 ? (
        <p className="dash-err" style={{ color: 'var(--eu-muted)' }}>No runs yet.</p>
      ) : (
        <div className="eu-table-wrap">
          <table className="eu-table dash-runs">
            <thead>
              <tr><th>Run</th><th>Profile</th><th>Status</th></tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.project_id}>
                  <td>
                    <button
                      type="button"
                      className="dash-run"
                      data-active={r.project_id === activeId}
                      onClick={() => select(r.project_id)}
                    >
                      <span className="dash-run-text">{r.prompt || r.project_id}</span>
                    </button>
                  </td>
                  <td>
                    {r.profile ? <span className="eu-badge">{r.profile}</span> : null}
                  </td>
                  <td>
                    <EvaStatusPlate tone={statusTone(r.status)} label={r.status} live={false} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
