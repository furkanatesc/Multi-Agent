import { useEffect, useRef, useState } from 'react'
import { EvaShell } from '@/components/evangelion/shell'
import { EvaStatusPlate } from '@/components/evangelion/sync/status-plate'
import { EvaAlertFlash } from '@/components/evangelion/alert-flash'
import { Tabs, TabsList, TabsTab, TabsPanel } from '@ui-sdk/react/tabs'
import ProjectForm from './components/dashboard/ProjectForm'
import ProjectList from './components/dashboard/ProjectList'
import AgentGraph from './components/dashboard/AgentGraph'
import HITLPanel from './components/dashboard/HITLPanel'
import TerminalLogs from './components/dashboard/TerminalLogs'
import MetricCards from './components/dashboard/MetricCards'
import { useProjectsStore } from './stores/projects'
import { useRunStream } from './hooks/useRunStream'
import { statusTone } from './components/dashboard/status'

export default function App() {
  const activeId = useProjectsStore((s) => s.activeId)
  const streamKey = useProjectsStore((s) => s.streamKey)
  const runStatus = useProjectsStore((s) => s.runStatus)
  const runError = useProjectsStore((s) => s.runError)
  const gateSeq = useProjectsStore((s) => s.gateSeq)
  const [tab, setTab] = useState('pipeline')
  const [flash, setFlash] = useState(false)

  useRunStream(activeId, streamKey)

  // A gate that is genuinely pending and new to this view flashes the alert and
  // brings the approval panel forward. The backend replays history on every
  // connection (reconnect, re-selecting a run), so replayed gates are filtered:
  // wait for the burst to settle, require the gate to still be open, and flash
  // each (run, gate ordinal) only once.
  const flashed = useRef(new Set<string>())
  useEffect(() => {
    if (gateSeq === 0 || !activeId) return
    const key = `${activeId}:${gateSeq}`
    const t = setTimeout(() => {
      const s = useProjectsStore.getState()
      if (s.hitl === null || s.runStatus !== 'awaiting_hitl' || s.gateSeq !== gateSeq) return
      if (flashed.current.has(key)) return
      flashed.current.add(key)
      setTab('pipeline')
      setFlash(true)
    }, 400)
    return () => clearTimeout(t)
  }, [gateSeq, activeId])

  return (
    <EvaShell theme="modern" postProcessing={false}>
      <EvaAlertFlash
        variant="alert"
        word="APPROVAL"
        jp="承認待ち"
        tag="HITL GATE"
        open={flash}
        duration={1800}
        onDone={() => setFlash(false)}
      />
      <div className="dash">
        <aside className="dash-side">
          <h1 className="dash-title">◇ MULTI-AGENT</h1>
          <ProjectForm />
          <ProjectList />
        </aside>
        <main className="dash-main">
          {activeId ? (
            <Tabs value={tab} onValueChange={(v) => v && setTab(v)} className="eu-tabs">
              <TabsList className="eu-tablist">
                <TabsTab value="pipeline" className="eu-tab">01 PIPELINE</TabsTab>
                <TabsTab value="logs" className="eu-tab">02 LOGS</TabsTab>
              </TabsList>
              <TabsPanel value="pipeline" className="eu-tabpanel">
                <div className="dash-stack">
                  <div className="dash-row">
                    <EvaStatusPlate tone={statusTone(runStatus)} label={(runStatus ?? 'pending').toUpperCase()} />
                  </div>
                  {runError && (
                    <div className="eu-alert" data-variant="emergency" role="alert">
                      <div className="eu-alert-rail" aria-hidden />
                      <div className="eu-alert-body">
                        <div className="eu-alert-head">
                          <span className="eu-alert-jp">失敗</span>
                          <span className="eu-alert-title">RUN FAILED</span>
                        </div>
                        <p className="eu-alert-desc">{runError}</p>
                      </div>
                    </div>
                  )}
                  <AgentGraph />
                  <HITLPanel />
                  <MetricCards />
                </div>
              </TabsPanel>
              <TabsPanel value="logs" className="eu-tabpanel">
                <TerminalLogs />
              </TabsPanel>
            </Tabs>
          ) : (
            <div className="dash-empty">Start a build to watch the pipeline run.</div>
          )}
        </main>
      </div>
    </EvaShell>
  )
}
