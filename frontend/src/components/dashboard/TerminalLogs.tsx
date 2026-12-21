import { useEffect, useRef } from 'react'
import { useProjectsStore } from '@/stores/projects'

export default function TerminalLogs() {
  const logs = useProjectsStore((s) => s.logs)
  const runError = useProjectsStore((s) => s.runError)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight
  }, [logs.length])

  return (
    <div className="dash-panel">
      <h2 className="dash-h">Logs</h2>
      <div ref={box} className="dash-logs">
        {logs.length === 0 && <p style={{ color: 'var(--eu-muted)', margin: 0 }}>Waiting for agent output…</p>}
        {logs.map((line, i) => (
          <div key={i}>
            <span className="dash-log-arrow">›</span> {line}
          </div>
        ))}
        {runError && (
          <div className="dash-err">
            <span>✗</span> {runError}
          </div>
        )}
      </div>
    </div>
  )
}
