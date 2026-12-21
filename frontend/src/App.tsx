import { useEffect, useState } from 'react'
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
  const gateSeq = useProjectsStore((s) => s.gateSeq)
  const [tab, setTab] = useState('pipeline')
  const [flash, setFlash] = useState(false)

  useRunStream(activeId, streamKey)

  // A new gate flashes the alert and brings the approval panel into view.
  useEffect(() => {
    if (gateSeq > 0) {
      setTab('pipeline')
      setFlash(true)
    }
  }, [gateSeq])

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
