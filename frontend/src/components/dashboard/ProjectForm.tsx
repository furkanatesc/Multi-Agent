import { useEffect, useState, type FormEvent } from 'react'
import { Button } from '@ui-sdk/react/button'
import { Textarea } from '@ui-sdk/react/textarea'
import {
  Select, SelectTrigger, SelectValue, SelectContent, SelectList, SelectItem, SelectItemText,
} from '@ui-sdk/react/select'
import { RadioGroup, Radio } from '@ui-sdk/react/radio'
import { Switch, SwitchThumb } from '@ui-sdk/react/switch'
import { Tooltip, TooltipTrigger, TooltipContent } from '@ui-sdk/react/tooltip'
import { useProjectsStore } from '@/stores/projects'
import { errMsg } from './status'

/** Select sentinel for "no preference" (sent to the API as `null`). */
const AUTO = '__auto__'

export default function ProjectForm() {
  const start = useProjectsStore((s) => s.start)
  const profiles = useProjectsStore((s) => s.profiles)
  const loadProfiles = useProjectsStore((s) => s.loadProfiles)
  const [prompt, setPrompt] = useState('')
  const [profileId, setProfileId] = useState<string | null>(null)
  const [platform, setPlatform] = useState<string | null>(null)
  const [demo, setDemo] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    loadProfiles().catch((err) => setError(`Could not load profiles: ${errMsg(err)}`))
  }, [loadProfiles])

  const profile = profiles.find((p) => p.id === profileId) ?? profiles[0]

  function pickProfile(id: string) {
    setProfileId(id)
    setPlatform(null)
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!prompt.trim() || !profile) return
    setSubmitting(true)
    setError(null)
    try {
      await start(prompt.trim(), profile.id, platform, demo ? 'demo' : 'real')
      setPrompt('')
    } catch (err) {
      setError(errMsg(err))
    } finally {
      setSubmitting(false)
    }
  }

  const platformLabel = platform
    ? (profile?.platforms.find((p) => p.id === platform)?.label ?? platform)
    : 'Let Architect choose'

  return (
    <form className="dash-panel dash-stack" onSubmit={submit}>
      <span className="dash-label">Target</span>
      <RadioGroup
        value={profile?.id ?? ''}
        onValueChange={(v) => v && pickProfile(v)}
        className="eu-seg"
        aria-label="Target profile"
      >
        {profiles.map((p) => (
          <Radio key={p.id} value={p.id} className="eu-seg-item">
            {p.display_name}
          </Radio>
        ))}
      </RadioGroup>
      {profile && <p className="dash-profile-desc">{profile.description}</p>}
      <Select value={platform ?? AUTO} onValueChange={(v) => v && setPlatform(v === AUTO ? null : v)}>
        <SelectTrigger className="eu-select-trigger" aria-label="Platform">
          <SelectValue>{platformLabel}</SelectValue>
        </SelectTrigger>
        <SelectContent className="eu-select-content">
          <SelectList className="eu-select-list">
            <SelectItem value={AUTO} className="eu-select-item">
              <SelectItemText>Let Architect choose</SelectItemText>
            </SelectItem>
            {(profile?.platforms ?? []).map((p) => (
              <SelectItem key={p.id} value={p.id} className="eu-select-item">
                <SelectItemText>{p.label}</SelectItemText>
              </SelectItem>
            ))}
          </SelectList>
        </SelectContent>
      </Select>
      <Textarea
        value={prompt}
        onValueChange={setPrompt}
        rows={3}
        placeholder="Describe the app to build…"
        aria-label="App description"
        className="eu-textarea dash-textarea"
      />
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
      <Button type="submit" className="eu-btn" data-variant="primary" disabled={submitting || !prompt.trim() || !profile}>
        {submitting ? 'Starting…' : 'Build'}
      </Button>
      {error && <p className="dash-err">Could not start run: {error}</p>}
    </form>
  )
}
