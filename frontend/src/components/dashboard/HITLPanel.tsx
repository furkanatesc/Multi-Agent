import { useEffect, useState } from 'react'
import { Button } from '@ui-sdk/react/button'
import { Input } from '@ui-sdk/react/input'
import {
  AlertDialog, AlertDialogTrigger, AlertDialogBackdrop, AlertDialogContent,
  AlertDialogTitle, AlertDialogDescription, AlertDialogClose,
} from '@ui-sdk/react/alert-dialog'
import { useProjectsStore } from '@/stores/projects'
import { errMsg } from './status'

export default function HITLPanel() {
  const hitl = useProjectsStore((s) => s.hitl)
  const approve = useProjectsStore((s) => s.approve)
  const reject = useProjectsStore((s) => s.reject)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState<'approve' | 'reject' | null>(null)

  // A different gate (or none) must never inherit an open confirm dialog.
  useEffect(() => {
    setConfirm(null)
  }, [hitl])

  async function decide(kind: 'approve' | 'reject') {
    setBusy(true)
    setError(null)
    try {
      if (kind === 'approve') await approve(feedback || undefined)
      else await reject(feedback || undefined)
      setFeedback('')
    } catch (e) {
      setError(errMsg(e))
    } finally {
      setBusy(false)
      setConfirm(null)
    }
  }

  if (!hitl) return null

  return (
    <div className="eu-alert dash-hitl" data-variant="warning" role="alert">
      <div className="eu-alert-rail" aria-hidden />
      <div className="eu-alert-body dash-stack">
        <div className="eu-alert-head">
          <span className="eu-alert-jp">承認待ち</span>
          <span className="eu-alert-title">HUMAN APPROVAL — {hitl.gate_type.toUpperCase()} GATE</span>
        </div>
        {hitl.question && <p className="eu-alert-desc">{hitl.question}</p>}
        <ul className="eu-alert-desc" style={{ margin: 0, paddingLeft: 18 }}>
          {hitl.security_score != null && <li>Security score: {hitl.security_score}</li>}
          {hitl.security_critical && <li>⚠ Critical security finding</li>}
          {hitl.review_decision && <li>Review: {hitl.review_decision}</li>}
          {hitl.files != null && <li>Files: {hitl.files}</li>}
        </ul>
        <Input
          value={feedback}
          onValueChange={setFeedback}
          placeholder="Optional feedback…"
          aria-label="Optional feedback"
          className="eu-input"
        />
        <div className="dash-row">
          {(['approve', 'reject'] as const).map((kind) => (
            <AlertDialog
              key={kind}
              open={confirm === kind}
              onOpenChange={(o: boolean) => setConfirm(o ? kind : null)}
            >
              <AlertDialogTrigger
                className="eu-btn dash-grow"
                data-variant={kind === 'approve' ? 'primary' : 'emergency'}
                disabled={busy}
              >
                {kind === 'approve' ? 'Approve' : 'Reject'}
              </AlertDialogTrigger>
              <AlertDialogBackdrop className="eu-dialog-backdrop" />
              <AlertDialogContent className="eu-dialog" data-variant={kind === 'approve' ? 'default' : 'emergency'}>
                <AlertDialogTitle>{kind === 'approve' ? 'Approve this gate?' : 'Reject this gate?'}</AlertDialogTitle>
                <AlertDialogDescription>
                  {kind === 'approve'
                    ? 'The run will continue past the gate.'
                    : 'The run will be sent back / stopped at this gate.'}
                </AlertDialogDescription>
                <div className="dash-row">
                  <AlertDialogClose className="eu-btn">Cancel</AlertDialogClose>
                  <Button
                    className="eu-btn"
                    data-variant={kind === 'approve' ? 'primary' : 'emergency'}
                    disabled={busy}
                    onClick={() => void decide(kind)}
                  >
                    Confirm {kind}
                  </Button>
                </div>
              </AlertDialogContent>
            </AlertDialog>
          ))}
        </div>
        {error && <p className="dash-err">Could not submit decision: {error}</p>}
      </div>
    </div>
  )
}
