import { useEffect, useMemo, useState } from 'react'
import { api, useApi } from '../api'

// Controls for the shape of a simulated batch. Every dimension is allocated exactly by the server (n x share),
// so the preview counts are what will be sent.
const share = (w, all) => {
  const t = Object.values(all).reduce((a, b) => a + (Number(b) || 0), 0)
  return t > 0 ? Math.round((100 * (Number(w) || 0)) / t) : 0
}
const PRESET_LABELS = { realistic: 'Realistic', clean: 'Clean only', stress: 'Stress test', ambiguity: 'Ambiguity' }

function Weights({ title, hint, items, value, onChange, right }) {
  return (
    <div className="sd-sec">
      <div className="sd-head"><b>{title}</b>{hint && <span className="muted"> · {hint}</span>}<span style={{ marginLeft: 'auto' }}>{right}</span></div>
      {items.map((it) => {
        const w = value[it.id] ?? 0
        return (
          <div key={it.id} className={`sd-row ${it.disabled ? 'off' : ''}`} title={it.title}>
            <span className="sd-name">{it.name}{it.tag && <span className="sd-tag">{it.tag}</span>}</span>
            <input type="range" min={0} max={10} step={0.5} value={w} disabled={it.disabled}
              onChange={(e) => onChange({ ...value, [it.id]: Number(e.target.value) })} />
            <span className="sd-pct">{it.disabled ? 'n/a' : `${share(w, value)}%`}</span>
          </div>)
      })}
    </div>
  )
}

function Counts({ title, data }) {
  const rows = Object.entries(data || {})
  if (!rows.length) return null
  const max = Math.max(...rows.map(([, v]) => v))
  return (
    <div className="sd-count">
      <div className="sd-ctitle">{title}</div>
      {rows.slice(0, 8).map(([k, v]) => (
        <div key={k} className="sd-crow"><span className="sd-cname" title={k}>{k}</span>
          <span className="sd-cbar"><span style={{ width: `${(100 * v) / max}%` }} /></span><span className="sd-cn">{v}</span></div>))}
      {rows.length > 8 && <div className="small muted">+{rows.length - 8} more</div>}
    </div>
  )
}

export default function SimDistribution({ n, seed, onChange }) {
  const o = useApi('/simulate/options')
  const d = o.data
  const [personas, setPersonas] = useState(null)
  const [mix, setMix] = useState(null)
  const [types, setTypes] = useState(null)
  const [split, setSplit] = useState(null)
  const [focus, setFocus] = useState({ mode: 'all', ids: [] })
  const [fb, setFb] = useState(null)
  const [prev, setPrev] = useState(null)
  const [perr, setPerr] = useState(null)
  const [open, setOpen] = useState(true)

  // defaults from the server once options arrive
  useEffect(() => {
    if (!d) return
    setPersonas(Object.fromEntries(d.personas.map((p) => [p.id, p.weight])))
    setMix(Object.fromEntries(d.failures.map((f) => [f.id, f.available ? f.weight * 10 : 0])))
    setTypes(Object.fromEntries(d.types.map((t) => [t.id, 1])))
    setSplit(Object.fromEntries(d.versions.map((v) => [v.id, v.weight * 10])))
    setFb(Math.round(d.feedback_share * 100))
  }, [d])

  const body = useMemo(() => personas && {
    n, seed: seed === '' || seed == null ? null : Number(seed), personas, mix, types, split,
    concepts: focus.mode === 'pick' ? focus : { mode: focus.mode }, feedback_share: fb / 100,
  }, [n, seed, personas, mix, types, split, focus, fb])

  useEffect(() => { if (body) onChange(body) }, [body]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!body) return undefined
    const t = setTimeout(() => {
      setPerr(null)
      api('/simulate/preview', { method: 'POST', body: { ...body, seed: body.seed ?? 1 } }).then(setPrev).catch((e) => { setPrev(null); setPerr(String(e)) })
    }, 350)
    return () => clearTimeout(t)
  }, [body])

  if (!d || !personas) return <div className="small muted">Loading distribution…</div>
  const setPreset = (k) => setMix(Object.fromEntries(d.failures.map((f) => [f.id, f.available ? (d.presets[k][f.id] || 0) * 10 : 0])))
  const togglePick = (id) => setFocus((f) => ({ mode: 'pick', ids: f.ids.includes(id) ? f.ids.filter((x) => x !== id) : [...f.ids, id] }))

  return (
    <div className="sd">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <b>Distribution</b>
        <button className="linkish small muted" onClick={() => setOpen(!open)}>{open ? 'Hide controls' : 'Show controls'}</button>
      </div>
      {open && <div className="sd-grid">
        <Weights title="Who asks" hint="persona traffic" items={d.personas} value={personas} onChange={setPersonas} />
        <Weights title="Kind of question" hint="planted failure" value={mix} onChange={setMix}
          items={d.failures.map((f) => ({ ...f, disabled: !f.available, title: f.examples?.length ? `e.g. ${f.examples.join('; ')}` : undefined }))}
          right={<span className="seg sm">{Object.keys(d.presets).map((k) => <button key={k} onClick={() => setPreset(k)}>{PRESET_LABELS[k] || k}</button>)}</span>} />
        <Weights title="Question shape" hint="question type" items={d.types} value={types} onChange={setTypes}
          right={<button className="linkish small muted" onClick={() => setTypes(Object.fromEntries(d.types.map((t) => [t.id, 1])))}>even</button>} />
        <div className="sd-sec">
          <div className="sd-head"><b>About</b><span className="muted"> · business concepts</span></div>
          <div className="seg sm" style={{ marginBottom: 6 }}>
            {[['all', 'All, evenly'], ['gaps', 'Favour under-tested'], ['pick', 'Pick concepts']].map(([k, v]) => (
              <button key={k} className={focus.mode === k ? 'on' : ''} onClick={() => setFocus((f) => ({ ...f, mode: k }))}>{v}</button>))}
          </div>
          {focus.mode === 'gaps' && <div className="small muted">Weighted toward concepts production asks about and the eval set tests least.</div>}
          {focus.mode === 'pick' && <div className="sd-pick">{d.concepts.map((c) => (
            <label key={c.id} className="sd-prow">
              <input type="checkbox" checked={focus.ids.includes(c.id)} onChange={() => togglePick(c.id)} />
              <span className="sd-name">{c.name}</span><span className="small muted">{c.prod} asked · {c.eval} in eval</span>
            </label>))}
            {!focus.ids.length && <div className="small muted">None picked: all concepts are used.</div>}</div>}
        </div>
        <Weights title="Agent versions" hint="where the questions are sent" value={split} onChange={setSplit}
          items={d.versions.map((v) => ({ ...v, name: v.id, tag: v.prod ? 'prod' : null }))} />
        <div className="sd-sec">
          <div className="sd-head"><b>Feedback</b><span className="muted"> · share of turns that get a thumbs up or down</span></div>
          <div className="sd-row"><span className="sd-name">Feedback on</span>
            <input type="range" min={0} max={100} step={5} value={fb} onChange={(e) => setFb(Number(e.target.value))} /><span className="sd-pct">{fb}%</span></div>
          <div className="small muted">Thumbs-down is more likely on planted failures (e.g. rephrase 75%, clean 12%).</div>
        </div>
      </div>}
      <div className="sd-preview">
        <div className="sd-head"><b>This batch</b><span className="muted"> · {prev ? `${prev.n} conversations, ${prev.turns} turns` : '…'}{seed === '' || seed == null ? ' · preview uses seed 1; set a seed to send exactly this' : ''}</span></div>
        {perr && <div className="small bad-text">{perr}</div>}
        {prev && <div className="sd-counts">
          <Counts title="Who asks" data={prev.personas} />
          <Counts title="Kind of question" data={prev.failures} />
          <Counts title="Question shape" data={prev.types} />
          <Counts title="About" data={prev.concepts} />
          <Counts title="Agent versions" data={prev.versions} />
        </div>}
      </div>
    </div>
  )
}
