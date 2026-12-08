import { useEffect, useMemo, useState } from 'react'
import { api, commit, fmtTs, num, short, useApi, useJob } from '../api'
import { Card, Empty, Guard, Head } from '../components/ui'
import { TraceDrawer } from './Traces'
import Calibration from '../components/Calibration'

// Live rubric editor for the reference-free judges. Every save is a new CANDIDATE version (JUDGE_VERSIONS);
// "Try" scores the unsaved draft on real traces with PREVIEW_JUDGE, which writes nothing.
const BAND_KEYS = ['1', '0.67', '0.33', '0']
const BAND_HINT = { 1: 'fully right', 0.67: 'minor gap', 0.33: 'major gap', 0: 'wrong' }
const EMPTY = { metric: '', label: '', description: '', applies_to: 'ALL', intent: "You grade a data agent's answer WITHOUT a reference answer.",
  context: ['instructions', 'rules', 'tool_info'], criteria: [''], anchors: {}, notes: '', prompt: '', calibrates_to: '' }

// Plain reading of quadratic-weighted kappa (Landis & Koch bands) and of the mean signed gap judge - labels.
export const kappaWords = (k) => (k == null ? '' : k < 0 ? 'agrees less than chance' : k < 0.2 ? 'barely better than chance'
  : k < 0.4 ? 'weak agreement' : k < 0.6 ? 'moderate agreement' : k < 0.8 ? 'good agreement' : 'very good agreement')
export const biasWords = (b) => (b == null || Math.abs(b) < 0.08 ? '' : `scores ${Math.abs(b).toFixed(2)} ${b > 0 ? 'higher' : 'lower'} than the labels on average (${b > 0 ? 'too lenient' : 'too strict'})`)

export const Band = ({ v, title }) => (v == null ? <span className="muted small">–</span>
  : <span className={`judge ${v < 0.5 ? 'bad' : v < 0.9 ? 'mid' : 'ok'}`} title={title}>{Number(v).toFixed(2).replace(/\.00$/, '')}</span>)

function fromJudge(j) {
  const r = j.RUBRIC || {}
  return { ...EMPTY, metric: j.METRIC, label: j.LABEL || '', description: j.DESCRIPTION || '', applies_to: j.APPLIES_TO || 'ALL',
    intent: r.intent || '', context: r.context || [], criteria: r.criteria?.length ? r.criteria : [''], anchors: r.anchors || {},
    notes: r.notes || '', prompt: '', parsed: !!r.parsed, calibrates_to: j.CALIBRATES_TO || '' }
}

// Built-in judge templates the agent was not given by default (setting default_judges); add one with a click.
function Library({ onAdded }) {
  const r = useApi('/judges/library')
  const [busy, setBusy] = useState(null)
  const [err, setErr] = useState(null)
  const rows = r.data?.templates || []
  if (!rows.length) return null
  const add = async (m) => {
    setBusy(m); setErr(null)
    try { await api('/judges/library', { method: 'POST', body: { metric: m } }); r.reload(); onAdded() }
    catch (e) { setErr(String(e.message || e)) } finally { setBusy(null) }
  }
  return (
    <div className="small" style={{ marginTop: 10 }}>
      <div className="muted">Add from library</div>
      <div className="row" style={{ gap: 4, flexWrap: 'wrap', marginTop: 4 }}>{rows.map((t) => (
        <button key={t.METRIC} className="btn sm" disabled={!!busy} onClick={() => add(t.METRIC)}>{busy === t.METRIC ? 'Adding…' : `+ ${t.METRIC}`}</button>))}</div>
      {err && <div className="bad-text">{err}</div>}
    </div>)
}

export default function Judges() {
  const [tab, setTab] = useState('rubrics')
  return (
    <>
      <Head title="Judges" sub="Reference-free judges score every answer without an expected answer. Write the rubric, align it with ground truth or your own labels, and trust it once it agrees."
        right={<span className="seg">{[['rubrics', 'Rubrics'], ['label', 'Label traces']].map(([k, l]) => <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{l}</button>)}</span>} />
      {tab === 'rubrics' ? <Rubrics /> : <Calibration />}
    </>
  )
}

function Rubrics() {
  const r = useApi('/judges')
  const conf = useApi('/judges/confidence')
  const cfg = useApi('/eval-metrics')   // which judge versions eval runs use
  const promoted = cfg.data?.promoted ?? []
  const [sel, setSel] = useState(null)          // metric name, or '__new'
  const [form, setForm] = useState(EMPTY)
  const [raw, setRaw] = useState(false)
  const [rendered, setRendered] = useState('')
  const [note, setNote] = useState('')
  const [msg, setMsg] = useState(null)
  const [busy, setBusy] = useState(null)
  const judges = r.data?.judges || []
  const cur = judges.find((j) => j.METRIC === sel)

  useEffect(() => { if (!sel && judges.length) pick(judges[0]) }, [judges.length]) // eslint-disable-line react-hooks/exhaustive-deps
  // prompts written by the optimizer (or by hand) that don't fit the form open as the prompt itself, not as 50 "checks"
  const longPrompt = (j) => !!(j?.RUBRIC?.parsed && (j.RUBRIC.fits_form === false || (j.RUBRIC.criteria || []).length > 12 || /AI Function Studio/.test(j.ACTIVE?.NOTE || '')))
  const formLoses = cur && longPrompt(cur)   // the form would drop sections, separators or rule lists of this prompt
  function pick(j) {
    const asPrompt = longPrompt(j)
    setSel(j ? j.METRIC : '__new'); setForm(j ? { ...fromJudge(j), prompt: asPrompt ? j.ACTIVE.PROMPT : '' } : EMPTY)
    setRaw(asPrompt); setMsg(null); setNote('')
  }

  // rendered prompt (server renders the same way it saves)
  useEffect(() => {
    if (raw) return undefined
    const t = setTimeout(() => api('/judges/render', { method: 'POST', body: { ...form, prompt: '' } })
      .then((x) => setRendered(x.prompt)).catch((e) => setRendered(String(e))), 350)
    return () => clearTimeout(t)
  }, [form, raw])

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const body = () => ({ ...form, prompt: raw ? form.prompt : '', note: note || undefined })
  async function save() {
    setBusy('save'); setMsg(null)
    try {
      const x = sel === '__new' ? await api('/judges', { method: 'POST', body: body() })
        : await api(`/judges/${sel}/versions`, { method: 'POST', body: body() })
      setMsg(`Saved ${x.judge_version_id}. Score traces with it, then label a few in Calibration.`)
      if (sel === '__new') setSel(form.metric.trim().toLowerCase())
      setNote(''); r.reload()
    } catch (e) { setMsg(String(e)) }
    setBusy(null)
  }
  async function scoreProd() {
    setBusy('score'); setMsg(null)
    try { const x = await api(`/judges/${sel}/score`, { method: 'POST', body: { max_traces: 50 } }); setMsg(`Scored ${x.result?.total ?? 0} traces with ${cur.ACTIVE.JUDGE_VERSION_ID}.`); r.reload() } catch (e) { setMsg(String(e)) }
    setBusy(null)
  }
  function status(b) {
    r.patch((d) => ({ ...d, judges: d.judges.map((j) => (j.METRIC !== sel ? j : {
      ...j, ...(b.enabled != null ? { ENABLED: b.enabled } : {}),
      VERSIONS: b.status ? (j.VERSIONS || []).map((v) => (v.JUDGE_VERSION_ID === b.judge_version_id ? { ...v, STATUS: b.status } : v)) : j.VERSIONS })) }))
    commit(r, () => api(`/judges/${sel}/status`, { method: 'POST', body: b }), setMsg)
  }

  const next = cur ? (cur.VERSIONS?.[0]?.VERSION_NO || 0) + 1 : 1
  return (
    <>
      <Guard res={r}>{(d) => (
        <div className="jd-grid">
          <div>
            <Card title="Judges" right={<button className="btn primary" onClick={() => pick(null)}>+ New judge</button>}>
              {judges.map((j) => (
                <button key={j.METRIC} className={`jd-item ${sel === j.METRIC ? 'on' : ''} ${j.ENABLED ? '' : 'off'}`} onClick={() => pick(j)}>
                  <div className="jd-name">{j.LABEL} <span className="muted small">{j.METRIC}</span>
                    {promoted.some((id) => id.startsWith(`${j.METRIC}@`)) && <span className="pill p-teal jd-inrun" title={`Scored inside every eval run (${promoted.find((id) => id.startsWith(`${j.METRIC}@`))})`}>in eval runs</span>}</div>
                  <div className="small muted">{j.ACTIVE ? `${j.ACTIVE.JUDGE_VERSION_ID.split('@')[1]} · ${j.ACTIVE.STATUS.toLowerCase()}` : 'no version'}
                    {' · '}{num(j.ACTIVE?.SCORED || 0)} scored{j.CALIBRATES_TO ? ` · ground truth: ${j.CALIBRATES_TO.replace(/_/g, ' ')}` : ''}{j.LABELS?.HUMAN ? ` · ${j.LABELS.HUMAN} labels` : ''}{j.ENABLED ? '' : ' · disabled'}</div>
                </button>))}
              {sel === '__new' && <div className="jd-item on"><div className="jd-name">New judge</div></div>}
              <Deleted rows={d.deleted || []} onChange={r.reload} />
              <Library onAdded={r.reload} />
            </Card>
            <div className="small muted" style={{ marginTop: 8 }}>Model {d.gate?.judge_model || 'claude-sonnet-4-6'} · scale 0 / 0.33 / 0.67 / 1 ·
              freezes at κ ≥ {d.gate?.freeze_kappa ?? 0.6} and exact-band agreement ≥ {Math.round((d.gate?.freeze_band_agreement ?? 0.8) * 100)}%</div>
          </div>

          <Card title={sel === '__new' ? 'New judge' : `Rubric · ${form.label || form.metric}`}
            sub={cur?.ACTIVE ? `Editing from ${cur.ACTIVE.JUDGE_VERSION_ID}${form.parsed ? ' (read from its prompt)' : ''}; saving creates v${next}.` : 'Saving creates v1.'}
            right={<div className="small row jd-head-r" style={{ gap: 6, whiteSpace: 'nowrap', flexWrap: 'nowrap' }}><label className="row" style={{ gap: 6 }}><input type="checkbox" checked={raw} onChange={(e) => {
              if (!e.target.checked && formLoses && !window.confirm('This prompt has sections and rule lists the form cannot hold. Editing it as a form and saving will rewrite the prompt from the form fields only. Continue?')) return
              setRaw(e.target.checked); if (e.target.checked) set('prompt', rendered) }} /> Edit raw prompt</label>
            {cur && <button className="btn sm jd-del" title="Stop using this judge" onClick={async () => {
              if (!window.confirm(`Delete the ${cur.LABEL || cur.METRIC} judge? It stops scoring and leaves eval runs. Its past scores and labels are kept, so earlier results still read correctly, and you can restore it from "Deleted judges".`)) return
              const m = cur.METRIC
              setSel(null)
              r.patch((d) => ({ ...d, judges: d.judges.filter((j) => j.METRIC !== m), deleted: [{ metric: m, label: cur.LABEL || m, seeded: true, scores: null, labels: null }, ...(d.deleted || [])] }))
              commit(r, () => api(`/judges/${m}/delete`, { method: 'POST', body: {} }), setMsg)
            }}>Delete…</button>}</div>}>
            <div className="jd-form">
              {sel === '__new' && <label>Name<input value={form.metric} placeholder="e.g. desk_terminology" onChange={(e) => set('metric', e.target.value)} /></label>}
              <div className="jd-row2">
                <label>Short label<input value={form.label} placeholder="shown on traces" onChange={(e) => set('label', e.target.value)} /></label>
                <label>Scores<span className="seg">{['ALL', 'DATA'].map((x) => <button key={x} className={form.applies_to === x ? 'on' : ''} onClick={() => set('applies_to', x)}>{x === 'ALL' ? 'every trace' : 'traces with data calls'}</button>)}</span></label>
              </div>
              <label>What it measures<input value={form.description} onChange={(e) => set('description', e.target.value)} /></label>
              <label>Check it against ground truth
                <select value={form.calibrates_to} onChange={(e) => set('calibrates_to', e.target.value)}>
                  <option value="">no built-in metric (calibrate with your own labels only)</option>
                  {d.builtins.map((b) => <option key={b.metric} value={b.metric} disabled={!b.traces}>
                    built-in {b.label}: compares with {b.compares_with} · {b.traces ? `${num(b.traces)} eval answers scored` : 'no eval scores yet'}</option>)}
                </select>
                <span className="small muted">Eval runs already scored by this built-in metric become reference labels, so you can calibrate without labeling by hand.</span>
              </label>
              {raw ? <div className="small muted" style={{ marginBottom: 6 }}>Showing the judge's prompt as written{formLoses ? '. It has sections and rule lists (or was optimized), so the form would not show it faithfully' : ''}. Untick "Edit raw prompt" to edit it as a form.</div> : <fieldset>
                {form.parsed && <div className="small muted" style={{ marginBottom: 6 }}>Read from the judge's prompt: check the fields before saving.</div>}
                <label>Role of the judge<textarea rows={2} value={form.intent} onChange={(e) => set('intent', e.target.value)} /></label>
                <div className="jd-lbl">The judge sees</div>
                <div className="jd-ctx">{d.context_blocks.map((c) => (
                  <label key={c.key} className="chip"><input type="checkbox" checked={form.context.includes(c.key)}
                    onChange={(e) => set('context', e.target.checked ? [...form.context, c.key] : form.context.filter((x) => x !== c.key))} /> {c.label}</label>))}
                  <span className="chip muted">question + answer (always)</span></div>
                <div className="jd-lbl">Checks</div>
                {form.criteria.filter((c) => c.trim()).length === 0 && <div className="small muted" style={{ marginBottom: 4 }}>
                  No separate checks: this judge grades with the score anchors below. Add a check to spell out a rule it must apply.</div>}
                {form.criteria.map((c, i) => (
                  <div key={i} className="jd-crit"><span className="muted">{i + 1}.</span>
                    <textarea rows={Math.min(4, Math.max(1, Math.ceil((c || '').length / 95)))} value={c} placeholder="e.g. every number in the answer appears in a tool result"
                      onChange={(e) => set('criteria', form.criteria.map((x, k) => (k === i ? e.target.value : x)))} />
                    <button className="btn" title="Remove" onClick={() => set('criteria', form.criteria.filter((_, k) => k !== i))}>✕</button></div>))}
                <button className="btn" onClick={() => set('criteria', [...form.criteria, ''])}>+ Add check</button>
                <div className="jd-lbl">Score anchors</div>
                {BAND_KEYS.map((b) => (
                  <div key={b} className="jd-anchor"><Band v={Number(b)} /><span className="small muted" style={{ width: 70 }}>{BAND_HINT[b]}</span>
                    <textarea rows={1} value={form.anchors[b] || ''} placeholder={`when does an answer get ${b}?`}
                      onChange={(e) => set('anchors', { ...form.anchors, [b]: e.target.value })} /></div>))}
                <label>Extra instructions<textarea rows={2} value={form.notes} onChange={(e) => set('notes', e.target.value)} /></label>
              </fieldset>}
              {raw ? <label>Prompt (placeholders: {['{{input}}', '{{output}}', ...d.context_blocks.map((c) => c.placeholder)].join(' ')}, as in native agent eval metrics)
                <textarea className="mono small" rows={18} value={form.prompt} onChange={(e) => set('prompt', e.target.value)} /></label>
                : <details><summary className="small">Prompt the judge gets</summary><pre className="mono small jd-pre">{rendered}</pre></details>}
              <div className="jd-save">
                <input value={note} placeholder="what changed (version note)" onChange={(e) => setNote(e.target.value)} />
                <button className="btn primary" disabled={!!busy} onClick={save}>{busy === 'save' ? 'Saving…' : sel === '__new' ? 'Create judge' : `Save as v${next}`}</button>
              </div>
              {msg && <div className="small" style={{ marginTop: 6 }}>{msg}</div>}
            </div>
            {cur && <AlignCard cur={cur} gate={d.gate} builtins={d.builtins} dirty={(cur.CALIBRATES_TO || '') !== form.calibrates_to} onChange={r.reload} />}
            {cur && <TrustCard cur={cur} c={conf.data?.judges?.[cur.METRIC]} thr={conf.data?.threshold} promoted={promoted}
              onPin={(id) => {
                cfg.patch((d) => ({ ...d, promoted: [...(d.promoted || []).filter((x) => !x.startsWith(`${cur.METRIC}@`)), id] }))
                commit(cfg, () => api('/judges/promote', { method: 'POST', body: { judge_version_id: id, on: true } }).then(() => conf.reload()), setMsg)
              }} />}
            {cur && <Versions cur={cur} busy={busy} onScore={scoreProd} onStatus={status} onLoad={(v) => { setForm(v.RUBRIC ? fromJudge({ ...cur, RUBRIC: v.RUBRIC }) : { ...fromJudge(cur), prompt: v.PROMPT }); setRaw(!v.RUBRIC) }} />}
          </Card>

          <TryPanel form={form} raw={raw} metric={sel !== '__new' ? sel : null} />
        </div>
      )}</Guard>
    </>
  )
}

// Align with labels, top to bottom: how well the version in use agrees now -> let AI Function Studio rewrite the prompt
// -> every rewrite it tried -> use one (saved as a new version and measured right away, so before/after are comparable).
const pct = (x) => (x == null ? '–' : `${Math.round(x * 100)}%`)

// Bias = average (judge score - label): + means the judge scores higher than the labels, - lower.
const biasText = (b) => (b == null ? '–' : `${b > 0.005 ? '+' : b < -0.005 ? '−' : ''}${Math.abs(b).toFixed(2)} (${Math.abs(b) < 0.08 ? 'none' : b > 0 ? 'too generous' : 'too harsh'})`)

function Agreement({ c, gate }) {
  if (!c || c.kappa == null) return <span className="muted">not measured yet</span>
  return (
    <span>off by <b>{num(c.mae, 2)}</b> on average · exact on <b>{pct(c.band_agreement)}</b>
      <span className="muted"> (needs {pct(gate?.freeze_band_agreement ?? 0.8)})</span> · κ <b>{num(c.kappa, 2)}</b>
      <span className="muted"> (needs {gate?.freeze_kappa ?? 0.6})</span> · bias <b>{biasText(c.bias)}</b>
      <span className="muted"> · {c.n_holdout} held-out labels</span>
      {c.pass && <span className="ok-text"> · good enough, frozen</span>}</span>)
}

function AlignCard({ cur, gate, builtins, dirty, onChange }) {
  const [measureJob, setMeasureJob] = useState(null)
  const [optJob, setOptJob] = useState(null)
  const [budget, setBudget] = useState('light')
  const [nTrain, setNTrain] = useState(60)
  const [nHold, setNHold] = useState(0)          // 0 = all available
  const [err, setErr] = useState(null)
  const [view, setView] = useState(null)
  const inv = useApi(`/judges/${cur.METRIC}/labels`, [cur.LABELS?.HUMAN, cur.LABELS?.TIER_A])
  const [older, setOlder] = useState(false)
  const mj = useJob(measureJob)
  const oj = useJob(optJob)
  const opts = useApi(`/judges/${cur.METRIC}/optimizations`, [oj?.status, mj?.status])
  const rows = opts.data || []
  const optRunning = oj?.status === 'RUNNING' || rows.some((o) => o.STATUS === 'RUNNING')
  useEffect(() => { if (mj && mj.status !== 'RUNNING') onChange() }, [mj?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!rows.some((o) => o.STATUS === 'RUNNING')) return undefined
    const t = setInterval(opts.reload, 20000)
    return () => clearInterval(t)
  }, [rows.map((o) => o.STATUS).join()]) // eslint-disable-line react-hooks/exhaustive-deps
  const gt = builtins.find((b) => b.metric === cur.CALIBRATES_TO)
  const nLabels = (cur.LABELS?.HUMAN || 0) + (cur.LABELS?.TIER_A || 0)
  const ver = cur.ACTIVE?.JUDGE_VERSION_ID.split('@')[1]
  const verOf = (id) => cur.VERSIONS.find((v) => v.JUDGE_VERSION_ID === id)
  const call = async (fn) => { setErr(null); try { await fn() } catch (e) { setErr(String(e)) } }
  const measure = () => call(async () => setMeasureJob((await api(`/judges/${cur.METRIC}/calibrate`, { method: 'POST', body: { max_traces: 60 } })).job_id))
  const optimize = () => call(async () => setOptJob((await api(`/judges/${cur.METRIC}/optimize`, { method: 'POST', body: { budget, train: nTrain, holdout: nHold } })).job_id))
  const [applying, setApplying] = useState(false)
  const use = (o, run, promptOnly = false) => call(async () => {
    if (applying) return
    setApplying(true)
    try {
      const x = await api(`/judges/${cur.METRIC}/optimizations/apply`, { method: 'POST', body: { experiment: o.EXPERIMENT, run, prompt_only: promptOnly } })
      setMeasureJob(x.measure_job_id); opts.reload(); onChange()
    } finally { setApplying(false) }
  })
  const measuring = mj?.status === 'RUNNING'
  const last = rows[0]
  const sp = inv.data?.splits
  const canOpt = sp && sp.TRAIN.n >= 16 && sp.HOLDOUT.n >= 8
  return (
    <div className="jd-cal">
      <div className="jd-lbl" style={{ margin: 0 }}>Align with labels</div>
      <div className="small muted" style={{ marginTop: 2 }}>
        Labels: {gt ? <>{num(cur.LABELS?.TIER_A || 0)} from built-in <b>{gt.label}</b> ({gt.compares_with})</> : 'no ground-truth metric picked'}
        {' · '}{cur.LABELS?.HUMAN || 0} yours (Label traces tab).{dirty && <span className="bad-text"> Save first: the ground-truth choice changes on save.</span>}</div>

      <div className="jd-step">
        <div><b>1. Agreement of {ver}</b><div className="small"><Agreement c={cur.ACTIVE?.CALIBRATION} gate={gate} /></div></div>
        <button className="btn" disabled={measuring || dirty || !nLabels} onClick={measure} title="Scores up to 60 held-out labeled answers with this version and compares (does not change the prompt)">
          {measuring ? `Measuring ${mj.progress ? `${mj.progress.scored} of ${mj.progress.of}` : '…'}` : 'Measure'}</button>
      </div>

      <div className="jd-step">
        <div><b>2. Improve the prompt</b><div className="small muted">AI Function Studio rewrites {ver}'s wording to agree with the labels. Same judge model.</div></div>
        <span className="row" style={{ gap: 6, flexWrap: 'nowrap' }}>
          <select value={budget} onChange={(e) => setBudget(e.target.value)} title="How many rewrites it tries: more cost more credits and time">
            <option value="ultra-light">quick</option><option value="light">light</option><option value="medium">thorough</option></select>
          <button className="btn primary" style={{ whiteSpace: 'nowrap' }} disabled={optRunning || dirty || !canOpt} onClick={optimize}>
            {oj?.status === 'RUNNING' ? 'Preparing…' : optRunning ? 'Optimizing…' : 'Optimize'}</button></span>
      </div>
      <OptSizes inv={inv.data} nTrain={nTrain} setNTrain={setNTrain} nHold={nHold} setNHold={setNHold} gt={gt} />
      {oj?.status === 'FAILED' && <div className="small bad-text">{oj.error}</div>}
      {err && <div className="small bad-text">{err}</div>}

      {last && <OptRun o={last} view={view} setView={setView} onUse={use} verOf={verOf} gate={gate} measuring={measuring} applying={applying} />}
      {rows.length > 1 && <button className="linkish small muted" style={{ marginTop: 6 }} onClick={() => setOlder(!older)}>{older ? 'Hide' : 'Show'} {rows.length - 1} earlier optimization{rows.length > 2 ? 's' : ''}</button>}
      {older && rows.slice(1).map((o) => <OptRun key={o.EXPERIMENT} o={o} view={view} setView={setView} onUse={use} verOf={verOf} gate={gate} />)}
    </div>
  )
}

// How many labels the optimizer gets. Training: balanced over the bands as far as thin bands allow (the optimizer itself
// learns from half and validates rewrites on the other half). Held-out: the natural mix, all of it by default.
function OptSizes({ inv, nTrain, setNTrain, nHold, setNHold, gt }) {
  if (!inv) return null
  const tr = inv.splits.TRAIN; const ho = inv.splits.HOLDOUT
  const useTrain = Math.min(nTrain, tr.n); const useHold = Math.min(nHold || inv.max_rows, ho.n, inv.max_rows)
  const bands = (x) => ['0', '0.33', '0.67', '1'].map((b) => `${x.bands[b] || 0}×${b}`).join(' · ')
  if (tr.n < 16 || ho.n < 8) {
    return (
      <div className="small jd-need">Not enough labels to optimize yet: {tr.n} training and {ho.n} held-out (needs 16 and 8).
        {gt ? ' ' : ' This judge has no built-in ground-truth metric, so its labels come from you. '}
        Label traces in the <b>Label traces</b> tab above: each trace you label goes to training or held-out at random, so about 50 labels is enough to start.</div>)
  }
  return (
    <div className="jd-sizes small">
      <label>Training labels <input type="number" min={16} max={Math.min(tr.n, 500)} value={nTrain} onChange={(e) => setNTrain(Number(e.target.value) || 16)} />
        <span className="muted"> of {tr.n} ({bands(tr)})</span></label>
      <label>Held-out labels <select value={nHold} onChange={(e) => setNHold(Number(e.target.value))}>
          <option value={0}>all ({Math.min(ho.n, inv.max_rows)})</option>{[20, 50, 100, 200].filter((x) => x < ho.n).map((x) => <option key={x} value={x}>{x}</option>)}</select>
        <span className="muted"> of {ho.n} ({bands(ho)})</span></label>
      <div className="muted">About {num(inv.avg_tokens)} tokens per example: every rewrite the optimizer tries is scored on part of the {useTrain} training labels;
        the {useHold} held-out labels are scored for the current prompt and the best rewrites only.{tr.human + ho.human ? ` Includes ${tr.human + ho.human} of your labels.` : ''}</div>
    </div>)
}

// One optimization run in plain words. Rows that were tested on the held-out labels come first; rewrites the optimizer
// discarded early (worse on its training sample, or broken) are folded away.
function OptRun({ o, view, setView, onUse, verOf, gate, measuring, applying }) {
  const [showAll, setShowAll] = useState(false)
  const runs = o.RESULT?.runs || []
  const seed = runs.find((r) => r.run === 'SEED')
  const tested = runs.filter((r) => r.stats)
  const best = tested.filter((r) => r.run !== 'SEED').sort((x, y) => x.stats.mae - y.stats.mae)[0]
  const better = best && seed?.stats && best.stats.mae < seed.stats.mae
  const name = (r) => (r.run === 'SEED' ? 'Current prompt' : `Rewrite ${r.run.replace('ITER_', '')}`)
  const outcome = (r) => (r.run === 'SEED' ? ['starting point', 'muted']
    : r.error ? ['broken, skipped', 'muted']
    : r === best && better ? ['best', 'ok-text']
    : r.stats ? ['tested', 'muted']
    : r.run_type === 'rejected' ? ['worse, discarded', 'muted']
    : ['not tested on held-out', 'muted'])
  const shown = showAll ? runs : runs.filter((r) => r.stats)
  const hidden = runs.length - shown.length
  const key = (r) => `${o.EXPERIMENT}/${r.run}`
  const after = o.NEW_VERSION && verOf(o.NEW_VERSION)
  return (
    <div className="jd-opt">
      <div className="small"><b>3. Rewrites</b> <span className="muted">· {fmtTs(o.STARTED_AT)} · started from {o.JUDGE_VERSION_ID.split('@')[1]} ·{' '}
        {o.STATUS === 'RUNNING' ? `still running, ${Math.max(runs.length - 1, 0)} tried so far` : `${Math.max(runs.length - 1, 0)} tried`}
        {' · '}<a href={o.URL} target="_blank" rel="noreferrer">open in Snowsight</a></span></div>
      {seed?.stats && (
        <div className="small" style={{ marginTop: 4 }}>
          {better ? <>Best rewrite is off by <b>{num(best.stats.mae, 2)}</b> on average, against <b>{num(seed.stats.mae, 2)}</b> for the current prompt</>
            : <>No rewrite beat the current prompt (off by <b>{num(seed.stats.mae, 2)}</b> on average)</>}
          <span className="muted"> · tested on {seed.stats.n} held-out labels · lower is better</span></div>)}
      <table className="t plain small jd-runs">
        <thead><tr><th /><th title="Average distance between the judge's score and the label, on a 0–1 scale">Off by (avg)</th>
          <th title="Share of held-out labels the judge scored exactly">Exact</th>
          <th title="Agreement beyond chance, weighting big misses more (quadratic-weighted kappa); 0 = chance, 1 = perfect">κ</th>
          <th title="Average of (judge score − label): + scores higher than the labels, − lower">Bias</th><th /></tr></thead>
        <tbody>{shown.map((r) => {
          const [txt, cls] = outcome(r)
          return (
            <tr key={r.run} className={r === best && better ? 'jd-active' : ''}>
              <td>{name(r)} <span className={cls}>· {txt}</span></td>
              <td>{r.stats ? num(r.stats.mae, 2) : '–'}</td>
              <td>{r.stats ? pct(r.stats.band_agreement) : '–'}</td>
              <td>{r.stats ? num(r.stats.kappa, 2) : '–'}</td>
              <td className="muted">{r.stats ? biasText(r.stats.bias) : '–'}</td>
              <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                {r.prompt && <button className="btn sm" onClick={() => setView(view === key(r) ? null : key(r))}>{view === key(r) ? 'Hide' : 'View'}</button>}
                {' '}{r.run !== 'SEED' && r.prompt && !r.error && o.STATUS === 'FINISHED' && (
                  <button className={`btn sm ${r === best && better ? 'primary' : ''}`} disabled={applying} onClick={() => onUse(o, r.run, r.prompt_only === false)}
                    title={r.prompt_only === false ? 'The optimizer also added extra SQL around this prompt; only the prompt wording is kept, then measured again' : 'Saves it as a new version and measures it'}>
                    {applying ? '…' : 'Use'}</button>)}
              </td></tr>)
        })}</tbody>
      </table>
      {hidden > 0 && <button className="linkish small muted" style={{ marginTop: 4 }} onClick={() => setShowAll(!showAll)}>
        {showAll ? 'Show only tested rewrites' : `Show ${hidden} more (discarded early, broken, or not yet tested)`}</button>}
      {runs.map((r) => view === key(r) && (
        <div key={r.run}><div className="small muted" style={{ marginTop: 6 }}>{r.run === 'SEED' ? 'Current prompt' : `What ${name(r).toLowerCase()} changes`}
          {r.prompt_only === false && ' (it also added extra SQL; only the wording would be kept)'}</div>
          {r.run === 'SEED' ? <pre className="mono small jd-pre">{r.prompt}</pre> : <PromptDiff a={seed?.prompt || ''} b={r.prompt || ''} />}</div>))}
      {o.STATUS === 'APPLIED' && (
        <div className="jd-after small">
          <b>4. After:</b> saved as {o.NEW_VERSION?.split('@')[1]} (now in use) · {after?.CALIBRATION?.kappa != null ? <Agreement c={after.CALIBRATION} gate={gate} />
            : measuring ? 'measuring…' : <span className="muted">not measured yet; press Measure</span>}
          <div className="muted">Before: <Agreement c={verOf(o.JUDGE_VERSION_ID)?.CALIBRATION} gate={gate} /></div></div>)}
    </div>
  )
}

// Line diff of two prompts: removed lines red, added green, unchanged plain.
function PromptDiff({ a, b }) {
  const A = a.split('\n'); const B = b.split('\n')
  const m = A.length; const n = B.length
  const L = Array.from({ length: m + 1 }, () => Array.from({ length: n + 1 }, () => 0))
  for (let i = m - 1; i >= 0; i--) for (let j = n - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1])
  const out = []
  let i = 0; let j = 0
  while (i < m || j < n) {
    if (i < m && j < n && A[i] === B[j]) { out.push([' ', A[i]]); i++; j++ }
    else if (j < n && (i >= m || L[i][j + 1] >= L[i + 1][j])) { out.push(['+', B[j]]); j++ }
    else { out.push(['-', A[i]]); i++ }
  }
  return <pre className="mono small jd-pre jd-diff">{out.map(([k, t], x) => <div key={x} className={k === '+' ? 'add' : k === '-' ? 'del' : ''}>{k} {t}</div>)}</pre>
}

function Versions({ cur, busy, onScore, onStatus, onLoad }) {
  return (
    <div style={{ marginTop: 16 }}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div className="jd-lbl" style={{ margin: 0 }}>Versions</div>
        <div className="row" style={{ gap: 6 }}>
          <button className="btn" disabled={!!busy} onClick={onScore} title="Scores the newest traces the active version has not scored yet (up to 50)">
            {busy === 'score' ? 'Scoring…' : `Score traces with ${cur.ACTIVE?.JUDGE_VERSION_ID.split('@')[1] || ''}`}</button>
          <button className="btn" onClick={() => onStatus({ enabled: !cur.ENABLED })}>{cur.ENABLED ? 'Disable judge' : 'Enable judge'}</button>
        </div>
      </div>
      {cur.VERSIONS.map((v) => {
        const inUse = v.JUDGE_VERSION_ID === cur.ACTIVE?.JUDGE_VERSION_ID
        return (
          <div key={v.JUDGE_VERSION_ID} className={`jd-ver ${inUse ? 'on' : ''}`}>
            <div style={{ minWidth: 0, flex: 1 }}>
              <div className="small"><b>{v.JUDGE_VERSION_ID.split('@')[1]}</b>{inUse && <span className="ok-text"> · in use</span>} · {v.STATUS.toLowerCase()} ·{' '}
                {num(v.SCORED)} traces scored · {num(v.N_LOW)} below 0.5
                {v.CALIBRATION?.kappa != null && <> · κ {num(v.CALIBRATION.kappa, 2)}, {Math.round((v.CALIBRATION.band_agreement || 0) * 100)}% exact</>}</div>
              <div className="small muted">{v.NOTE} · {fmtTs(v.CREATED_AT)}</div>
            </div>
            <div className="jd-ver-act">
              <button className="btn sm" onClick={() => onLoad(v)} title="Open this version in the editor above">Load</button>
              {v.STATUS === 'CANDIDATE' ? <button className="btn sm" onClick={() => onStatus({ judge_version_id: v.JUDGE_VERSION_ID, status: 'RETIRED' })}>Retire</button>
                : v.STATUS === 'RETIRED' ? <button className="btn sm" onClick={() => onStatus({ judge_version_id: v.JUDGE_VERSION_ID, status: 'CANDIDATE' })}>Restore</button>
                : <span className="jd-ver-slot" />}
            </div>
          </div>)
      })}
      <div className="small muted" style={{ marginTop: 4 }}>The newest version that is not retired scores traces. Retire a version to fall back to the one before it.</div>
    </div>
  )
}

function TryPanel({ form, raw, metric }) {
  const [source, setSource] = useState(form.calibrates_to ? 'GT' : 'PROD')
  const [seed, setSeed] = useState(0)
  const [n, setN] = useState(5)
  const [sample, setSample] = useState(null)
  const [picked, setPicked] = useState({})
  const [res, setRes] = useState(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const [open, setOpen] = useState(null)
  async function load() {
    setErr(null)
    try {
      const s = await api(`/judges/sample?n=${n}&source=${source}&seed=${seed}${metric ? `&metric=${metric}` : ''}${form.applies_to === 'DATA' ? '&data_only=true' : ''}${source === 'GT' ? `&gt=${form.calibrates_to}` : ''}`)
      setSample(s); setPicked(Object.fromEntries(s.map((x) => [x.REQUEST_ID, true]))); setRes(null)
    } catch (e) { setErr(String(e)) }
  }
  useEffect(() => { setSource(form.calibrates_to ? 'GT' : 'PROD') }, [metric, form.calibrates_to])
  useEffect(() => { load() }, [metric, source, n, seed, form.calibrates_to]) // eslint-disable-line react-hooks/exhaustive-deps
  async function run() {
    setBusy(true); setErr(null)
    try {
      setRes(await api('/judges/preview', { method: 'POST', body: { rubric: { ...form, prompt: raw ? form.prompt : '' }, metric,
        request_ids: Object.keys(picked).filter((k) => picked[k]) } }))
    } catch (e) { setErr(String(e)) }
    setBusy(false)
  }
  const byId = useMemo(() => Object.fromEntries((res?.results || []).map((x) => [x.request_id, x])), [res])
  const withHuman = (res?.results || []).filter((x) => x.human)
  const agreeHuman = withHuman.filter((x) => Math.abs(x.score - x.human.LABEL_SCORE) < 0.01).length
  const withSaved = (res?.results || []).filter((x) => x.saved)
  const sameSaved = withSaved.filter((x) => Math.abs(x.score - x.saved.SCORE) < 0.01).length
  const withGt = (res?.results || []).filter((x) => x.ground_truth)
  const agreeGt = withGt.filter((x) => Math.abs(x.score - x.ground_truth.score) < 0.01).length
  const nearGt = withGt.filter((x) => Math.abs(x.score - x.ground_truth.score) < 0.4).length
  const nPicked = Object.values(picked).filter(Boolean).length
  return (
    <Card title="Try the draft" sub="Scores the unsaved rubric on real traces. Nothing is written."
      right={<button className="btn primary" style={{ whiteSpace: 'nowrap' }} disabled={busy || !nPicked} onClick={run}>{busy ? 'Judging…' : `Try on ${nPicked} traces`}</button>}>
      <div className="row" style={{ gap: 8, marginBottom: 8 }}>
        <span className="seg">{[['GT', 'with ground truth'], ['PROD', 'production'], ['EVAL', 'eval runs']].filter(([x]) => x !== 'GT' || form.calibrates_to).map(([x, l]) =>
          <button key={x} className={source === x ? 'on' : ''} onClick={() => setSource(x)}>{l}</button>)}</span>
        <select value={n} onChange={(e) => setN(Number(e.target.value))}>{[3, 5, 8, 12, 20].map((x) => <option key={x} value={x}>{x} traces</option>)}</select>
        <button className="btn" onClick={() => setSeed(seed + 1)}>New sample</button>
      </div>
      <div className="small muted" style={{ marginBottom: 8 }}>{source === 'GT' ? 'Eval answers with a ground-truth score, spread from wrong to right, so you see where the draft agrees.'
        : metric ? 'Lowest scores from the saved judge first, so the draft is tried where it matters.' : 'Most recent traces.'}</div>
      {err && <div className="small bad-text">{err}</div>}
      {res && (withHuman.length > 0 || withSaved.length > 0 || withGt.length > 0) && (
        <div className="jd-summary">
          {withGt.length > 0 && <div>Same score as ground truth on <b>{agreeGt} of {withGt.length}</b> (within one band on {nearGt})</div>}
          {withHuman.length > 0 && <div>Same score as your label on <b>{agreeHuman} of {withHuman.length}</b></div>}
          {withSaved.length > 0 && <div>Same score as the saved judge on <b>{sameSaved} of {withSaved.length}</b></div>}
        </div>)}
      {!sample ? <Empty>Loading traces…</Empty> : !sample.length ? <Empty>No traces.</Empty> : sample.map((t) => {
        const x = byId[t.REQUEST_ID]
        return (
          <div key={t.REQUEST_ID} className="jd-trace">
            <div className="row" style={{ gap: 8, alignItems: 'flex-start', flexWrap: 'nowrap' }}>
              <input type="checkbox" checked={!!picked[t.REQUEST_ID]} onChange={(e) => setPicked({ ...picked, [t.REQUEST_ID]: e.target.checked })} />
              <button className="linkish" onClick={() => setOpen(t.REQUEST_ID)} title="Open the full trace">{short(t.QUESTION, 140)}</button>
              {t.GT_SCORE != null && !x && <span className="small muted" style={{ whiteSpace: 'nowrap' }}>ground truth {num(t.GT_SCORE, 2)}</span>}
            </div>
            {x && (
              <div className="jd-res">
                <div className="row" style={{ gap: 10 }}>
                  <span className="small">draft <Band v={x.score} /></span>
                  {metric && <span className="small muted">saved <Band v={x.saved?.SCORE} title={x.saved?.REASON} /></span>}
                  {x.ground_truth && <span className="small muted">ground truth <Band v={x.ground_truth.score} title={`built-in ${x.ground_truth.metric}: ${x.ground_truth.raw}`} /></span>}
                  {metric && x.human && <span className="small muted">your label <Band v={x.human.LABEL_SCORE} title={x.human.NOTE} /></span>}
                </div>
                <div className="small" style={{ marginTop: 4 }}>{x.reason}</div>
                {x.saved && Math.abs(x.saved.SCORE - x.score) >= 0.01 && <div className="small muted" style={{ marginTop: 2 }}>Saved judge: {x.saved.REASON}</div>}
                {x.ground_truth && Math.abs(x.ground_truth.score - x.score) >= 0.01 && <details className="small muted" style={{ marginTop: 2 }}>
                  <summary>Why ground truth says {x.ground_truth.score}</summary><div style={{ whiteSpace: 'pre-wrap' }}>{x.ground_truth.explanation}</div></details>}
              </div>)}
          </div>)
      })}
      {res?.prompt_example && <details style={{ marginTop: 10 }}><summary className="small">Filled prompt for the first trace</summary><pre className="mono small jd-pre">{res.prompt_example}</pre></details>}
      {open && <TraceDrawer id={open} onClose={() => setOpen(null)} />}
    </Card>
  )
}

// ------------------------------------------------------------------ trust: how often its grades are right
const pc = (v) => (v == null ? '–' : `${Math.round(100 * v)}%`)
const range = (ci) => (ci ? ` (likely ${Math.round(100 * ci[0])}–${Math.round(100 * ci[1])}%)` : '')
const rangeK = (ci) => (ci ? ` (likely ${ci[0].toFixed(2)} to ${ci[1].toFixed(2)})` : '')

function TrustCard({ cur, c, thr, promoted, onPin }) {
  const newest = c?.judge_version_id || cur.ACTIVE?.JUDGE_VERSION_ID
  const pinned = promoted.find((id) => id.startsWith(`${cur.METRIC}@`))
  const on = !!pinned
  const stale = on && newest && pinned !== newest
  const p = c?.pinned
  const k = (x) => (x?.kappa == null ? '–' : x.kappa.toFixed(2))
  return (
    <Card title={`How far to trust its grades${newest ? ` · ${newest}` : ''}`} style={{ marginTop: 16 }}
      sub={`From the traces you or the ground truth labelled, at the pass threshold (${thr ?? '–'}). Ranges are 95% bootstrap intervals; kappa measures agreement beyond chance, not how often a grade is right.`}>
      {!c ? <div className="small muted">Loading…</div> : c.n < 5 ? <div className="small muted">{c.note || 'Not enough labels yet.'} Label traces on the <b>Label traces</b> tab.</div> : (
        <div className="trust">
          <div><div className="trust-k">When it says pass</div><div className="trust-v">{pc(c.ppv)}<span> right</span></div><div className="small muted">{range(c.ppv_ci)}</div></div>
          <div><div className="trust-k">When it says fail</div><div className="trust-v">{pc(c.npv)}<span> right</span></div><div className="small muted">{range(c.npv_ci)}</div></div>
          <div><div className="trust-k">Agreement beyond chance</div><div className="trust-v">κ {c.kappa == null ? '–' : c.kappa.toFixed(2)}</div><div className="small muted">{rangeK(c.kappa_ci)}</div></div>
          <div><div className="trust-k">Production pass rate</div>
            <div className="trust-v">{c.corrected != null ? pc(c.corrected) : pc(c.observed)}</div>
            <div className="small muted">{c.corrected != null ? <>judged {pc(c.observed)}; corrected for its error rate{range(c.corrected_ci)}</>
              : c.observed != null ? 'as judged; it cannot be corrected: the judge never or always fails in the labelled sample' : 'not scored on production yet'}</div></div>
        </div>)}
      {c && c.n >= 5 && <div className="small muted" style={{ marginTop: 8 }}>
        {c.n} labelled traces ({c.labels_pass} labelled pass). Catches {pc(c.sens)} of truly good answers and {pc(c.spec)} of truly bad ones.{c.note ? ` ${c.note}.` : ''}</div>}
      <div className="trust-promote small">
        {!on ? <span className="muted">Not used in eval runs.</span>
          : !stale ? <>Eval runs use this version (<b>{pinned}</b>).</>
            : <>Eval runs still use <b>{pinned}</b>{p && p.n >= 5 ? <>: κ {k(p)} on {p.n} labels, against κ {k(c)} on {c.n} for {newest}</> : null}.
              {' '}<button className="btn sm primary" onClick={() => onPin(newest)}>Use {newest} in eval runs</button>
              {c?.n < 30 && <span className="muted"> ({newest} has only {c.n} labelled traces so far; its κ is less certain.)</span>}</>}
        {' '}<a href="#review-metrics">Change in Configure Evaluation →</a>
      </div>
    </Card>
  )
}

// ------------------------------------------------------------------ export a full eval config
export function ExportConfig() {
  const r = useApi('/judges')
  const ver = useApi('/context')
  const [picked, setPicked] = useState(null)
  const [alias, setAlias] = useState('')
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const judges = (r.data?.judges || []).filter((j) => j.ACTIVE)
  const sel = picked ?? []
  const aliases = [...new Set((ver.data?.versions || []).map((v) => v.ALIAS).filter(Boolean))]
  useEffect(() => {
    const t = setTimeout(() => {
      setErr(null)
      api(`/eval-config?judges=${encodeURIComponent(sel.join(','))}${alias ? `&alias=${encodeURIComponent(alias)}` : ''}`)
        .then(setRes).catch((e) => setErr(String(e)))
    }, 250)
    return () => clearTimeout(t)
  }, [sel.join(','), alias]) // eslint-disable-line react-hooks/exhaustive-deps
  const dl = () => {
    const url = URL.createObjectURL(new Blob([res.yaml], { type: 'text/yaml' }))
    const el = document.createElement('a'); el.href = url; el.download = `eval_config_${(res.alias || 'agent').toLowerCase()}_d${res.dataset_version}.yaml`; el.click(); URL.revokeObjectURL(url)
  }
  const toggle = (id) => setPicked(sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id])
  return (
    <>
      <div className="small muted" style={{ margin: '0 0 12px' }}>A complete Cortex Agent Evaluation config: the eval set, the agent version, the built-in metrics and the judges you pick as custom metrics.
        Each judge's agent context (instructions, semantic view outline, rules) is written into its prompt for the version you choose. Run it with <span className="mono">EXECUTE_AI_EVALUATION</span> or upload it in Snowsight.</div>
      <Guard res={r}>{() => (
        <>
          <div className="row" style={{ gap: 10, marginBottom: 8 }}>
            <label className="small row" style={{ gap: 6 }}>Agent version
              <select value={alias} onChange={(e) => setAlias(e.target.value)}><option value="">production</option>{aliases.map((a) => <option key={a}>{a}</option>)}</select></label>
            {res && <span className="small muted">{res.alias} ({res.version_name}) · eval set v{res.dataset_version}</span>}
          </div>
          <table className="t plain small">
            <thead><tr><th /><th>Judge</th><th>Version</th><th>Status</th><th>Agreement</th></tr></thead>
            <tbody>{judges.map((j) => {
              const id = j.ACTIVE.JUDGE_VERSION_ID
              const k = j.ACTIVE.CALIBRATION?.kappa
              return (
                <tr key={id} className="clickable" onClick={() => toggle(id)}>
                  <td><input type="checkbox" readOnly checked={sel.includes(id)} /></td>
                  <td>{j.LABEL} <span className="muted">{j.METRIC}</span></td><td>{id.split('@')[1]}</td>
                  <td>{j.ACTIVE.STATUS === 'FROZEN' ? <span className="ok-text">frozen</span> : <span className="muted">candidate</span>}</td>
                  <td>{k != null ? `κ ${num(k, 2)}` : <span className="muted">not measured</span>}</td></tr>)
            })}</tbody>
          </table>
          {res?.warnings?.length > 0 && <div className="note-box small" style={{ marginTop: 10 }}>{res.warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}</div>}
          {err && <div className="small bad-text" style={{ marginTop: 8 }}>{err}</div>}
          <div className="row" style={{ gap: 6, margin: '12px 0 6px' }}>
            <button className="btn primary" disabled={!res} onClick={dl}>Download YAML</button>
            <button className="btn" disabled={!res} onClick={() => navigator.clipboard.writeText(res.yaml)}>Copy</button>
            <span className="small muted">{sel.length} judge{sel.length === 1 ? '' : 's'} included</span>
          </div>
          {res && <pre className="mono small" style={{ maxHeight: 420, overflow: 'auto', background: '#f6f8fb', padding: 10, borderRadius: 8 }}>{res.yaml.length > 20000 ? res.yaml.slice(0, 20000) + `\n… (${(res.yaml.length - 20000).toLocaleString()} more characters in the download)` : res.yaml}</pre>}
        </>)}</Guard>
    </>
  )
}

// Deleted judges: hidden and unused, history kept. Restore, or remove for good when there is nothing to keep.
function Deleted({ rows, onChange }) {
  const [open, setOpen] = useState(false)
  const [err, setErr] = useState(null)
  const [gone, setGone] = useState([])    // restored / removed here, hidden before the server answers
  const shown = rows.filter((j) => !gone.includes(j.metric))
  if (!shown.length) return null
  const act = async (metric, fn) => {
    setErr(null); setGone((g) => [...g, metric])
    try { await fn() } catch (e) { setErr(String(e)); setGone((g) => g.filter((x) => x !== metric)) }
    onChange()
  }
  return (
    <div className="jd-deleted">
      <button className="linkish small" onClick={() => setOpen(!open)}>{open ? '▾' : '▸'} Deleted judges ({shown.length})</button>
      {open && shown.map((j) => {
        const purgeable = !j.seeded && !j.scores && !j.labels
        return (
          <div key={j.metric} className="jd-del-row small">
            <span><b>{j.label}</b> <span className="muted">{j.metric} · {num(j.scores)} scores, {num(j.labels)} labels kept</span></span>
            <span className="row" style={{ gap: 4 }}>
              <button className="btn sm" onClick={() => act(j.metric, () => api(`/judges/${j.metric}/restore`, { method: 'POST', body: {} }))}>Restore</button>
              {purgeable && <button className="btn sm" title="Nothing scored or labelled with it: remove every version"
                onClick={() => window.confirm(`Remove ${j.metric} permanently? This cannot be undone.`) && act(j.metric, () => api(`/judges/${j.metric}?confirm=true`, { method: 'DELETE' }))}>Remove permanently</button>}
            </span>
          </div>)
      })}
      {err && <div className="small bad-text">{err}</div>}
    </div>
  )
}
