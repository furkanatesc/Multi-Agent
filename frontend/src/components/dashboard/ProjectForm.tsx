import { useState, type FormEvent } from 'react'
import { Button } from '@ui-sdk/react/button'
import { Textarea } from '@ui-sdk/react/textarea'
import {
  Select, SelectTrigger, SelectValue, SelectContent, SelectList, SelectItem, SelectItemText,
} from '@ui-sdk/react/select'
import { Switch, SwitchThumb } from '@ui-sdk/react/switch'
import { Tooltip, TooltipTrigger, TooltipContent } from '@ui-sdk/react/tooltip'
import { useProjectsStore } from '@/stores/projects'
import { errMsg } from './status'

const PLATFORMS: { value: string; label: string }[] = [
  { value: 'react-native', label: 'React Native' },
  { value: 'flutter', label: 'Flutter' },
  { value: 'native-ios', label: 'Native iOS' },
  { value: 'native-android', label: 'Native Android' },
]

export default function ProjectForm() {
  const start = useProjectsStore((s) => s.start)
  const [prompt, setPrompt] = useState('')
  const [platform, setPlatform] = useState('react-native')
  const [demo, setDemo] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!prompt.trim()) return
    setSubmitting(true)
    setError(null)
    try {
      await start(prompt.trim(), platform, demo ? 'demo' : 'real')
      setPrompt('')
    } catch (err) {
      setError(errMsg(err))
    } finally {
      setSubmitting(false)
    }
  }

  const platformLabel = PLATFORMS.find((p) => p.value === platform)?.label ?? platform

  return (
    <form className="dash-panel dash-stack" onSubmit={submit}>
      <Textarea
        value={prompt}
        onValueChange={setPrompt}
        rows={3}
        placeholder="Describe the app to build…"
        aria-label="App description"
        className="eu-textarea dash-textarea"
      />
      <Select value={platform} onValueChange={(v) => v && setPlatform(v)}>
        <SelectTrigger className="eu-select-trigger" aria-label="Platform">
          <SelectValue>{platformLabel}</SelectValue>
        </SelectTrigger>
        <SelectContent className="eu-select-content">
          <SelectList className="eu-select-list">
            {PLATFORMS.map((p) => (
              <SelectItem key={p.value} value={p.value} className="eu-select-item">
                <SelectItemText>{p.label}</SelectItemText>
              </SelectItem>
            ))}
          </SelectList>
        </SelectContent>
      </Select>
      <div className="eu-switch-row">
        <Switch checked={demo} onCheckedChange={setDemo} className="eu-switch" aria-label="Demo mode (keyless)">
          <SwitchThumb className="eu-switch-thumb" />
        </Switch>
        <Tooltip>
          <TooltipTrigger render={<span />}>Demo mode (keyless)</TooltipTrigger>
          <TooltipContent className="eu-tooltip" sideOffset={8}>
            Runs the scripted pipeline without any LLM API keys.
          </TooltipContent>
        </Tooltip>
      </div>
      <Button type="submit" className="eu-btn" data-variant="primary" disabled={submitting || !prompt.trim()}>
        {submitting ? 'Starting…' : 'Build'}
      </Button>
      {error && <p className="dash-err">Could not start run: {error}</p>}
    </form>
  )
}
