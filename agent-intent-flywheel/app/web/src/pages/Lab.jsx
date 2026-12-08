import { useEffect, useMemo, useState } from 'react'
import { CartesianGrid, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis, LabelList } from 'recharts'
import { api, fmtTs, num, useApi, useJob } from '../api'
import { Card, Empty, Guard, Head, useSort } from '../components/ui'

// Step 9: test accepted suggestions, alone and together, on one or more orchestration models. Each cell = one new
// committed agent version (alias <batch>_<name>, production's tool warehouses) and one eval run on the current eval set;
// a batch's runs start together and the server checks them on its own. Results are pooled per eval-set version, and a
// winner can be exported or made production (with rollback).
const ROUND_STEPS = [['Creating versions', ['planned', 'creating', 'versions_created']], ['Running evals', ['piloting', 'running']], ['Results', ['done', 'torn_down']]]
const LIVE = ['creating', 'piloting', 'running']

export default function Lab() {
  const r = useApi('/lab')
  const [sel, setSel] = useState({})        // "bundleKey|model" -> true
  const [extraModel, setExtraModel] = useState('')
  const [models, setModels] = useState(null)
  const [busy, setBusy] = useState(null)
  const [err, setErr] = useState(null)
  const [launch, setLaunch] = useState({})  // round id -> launch job id
  const d = r.data
  useEffect(() => { if (d && !models) setModels([d.prod_model || 'auto']) }, [d]) // eslint-disable-line react-hooks/exhaustive-deps
  const live = (d?.rounds || []).some((x) => LIVE.includes(x.STATUS))
  useEffect(() => {
    if (!live) return undefined
    const t = setInterval(r.reload, 20000)
    return () => clearInterval(t)
  }, [live]) // eslint-disable-line react-hooks/exhaustive-deps
  const bundles = useMemo(() => {
    if (!d) return []
    const s = d.suggestions
    const out = [{ key: 'base', label: 'Production as is', ids: [] }, ...s.map((x) => ({ key: x.key, label: <><span className="pill p-teal">{x.key}</span> {x.title}</>, ids: [x.id], kind: x.kind }))]
    if (s.length > 1) out.push({ key: 'all', label: `All ${s.length} accepted together`, ids: s.map((x) => x.id) })
    return out
  }, [d])
  const cells = Object.keys(sel).filter((k) => sel[k]).map((k) => { const [bk, m] = k.split('|'); return { bundle: bundles.find((b) => b.key === bk)?.ids || [], model: m } })
  const plan = async () => {
    setBusy('plan'); setErr(null)
    try {
      const x = await api('/lab/round', { method: 'POST', body: { cells } })
      setLaunch({ ...launch, [x.round_id]: x.job_id }); setSel({}); r.reload()
    } catch (e) { setErr(String(e)) } finally { setBusy(null) }
  }
  return (
    <>
      <Head title="Experiments"
        sub="Test the accepted suggestions, alone and together, on the models you pick. Each configuration becomes a new agent version and runs the eval set once; all of them run at the same time. Compare cost and correctness, then export the winner or make it production." />
      {err && <div className="card bad-text" style={{ marginBottom: 12 }}>{err}</div>}
      <Guard res={r}>{(d) => {
        const live_ = d.rounds.filter((x) => LIVE.includes(x.STATUS) || x.STATUS === 'planned' || launch[x.ROUND_ID])
        const pools = pool(d.rounds)
        const cur = pools.find((pl) => pl.version === d.eval_set.version)
        if (!d.eval_set?.version || !d.eval_set.questions) return (
          <Card title="No eval set yet">
            <Empty>Experiments run each variant on the agent's eval set, and this agent does not have one yet.
              Create it on <a href="#review">Configure Evaluation</a>: add questions there (drafted from production traces or written
              by hand), then create eval set v1. Come back here to compare configurations on it.</Empty>
          </Card>)
        return (
        <>
          <Promotion d={d} onChange={r.reload} />
          {cur ? <Results pl={cur} d={d} current onChange={r.reload} />
            : <Card title="Results"><Empty>Nothing tested on eval set v{d.eval_set.version} yet. Pick configurations below.</Empty></Card>}
          <Card style={{ marginTop: 16 }} title="Choose what to test" sub={`Rows: what to change. Columns: orchestration model. Each ticked cell is one variant, run once on eval set v${d.eval_set.version} (${d.eval_set.questions} questions). Production today: ${d.prod_alias} on ${d.prod_model || 'auto'}.`}>
            {!d.suggestions.length && <div className="note-box small" style={{ marginBottom: 8 }}>No accepted suggestions yet. Accept some on the <a href="#improve">Improve</a> page, or compare models on production as is.</div>}
            <div className="row small" style={{ gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
              <span className="muted">Models:</span>
              {d.models.map((m) => <label key={m} className="row" style={{ gap: 4 }}><input type="checkbox" checked={(models || []).includes(m)}
                onChange={(e) => setModels(e.target.checked ? [...(models || []), m] : (models || []).filter((x) => x !== m))} />{m}{m === d.prod_model ? <span className="muted"> (prod)</span> : null}</label>)}
              {(models || []).filter((m) => !d.models.includes(m)).map((m) => <span key={m} className="chip">{m} <button className="linkish small" onClick={() => setModels(models.filter((x) => x !== m))}>×</button></span>)}
              <input placeholder="other model id" value={extraModel} onChange={(e) => setExtraModel(e.target.value)} style={{ width: 150 }} />
              <button className="btn sm" disabled={!extraModel.trim()} onClick={() => { setModels([...(models || []), extraModel.trim()]); setExtraModel('') }}>Add</button>
            </div>
            <table className="t plain small lab-matrix">
              <thead><tr><th>Change</th>{(models || []).map((m) => <th key={m} style={{ textAlign: 'center' }}>{m}</th>)}</tr></thead>
              <tbody>{bundles.map((b) => (
                <tr key={b.key}><td>{b.label}{b.kind && <span className="muted"> · {b.kind === 'semantic_view' ? 'semantic view' : 'instructions'}</span>}</td>
                  {(models || []).map((m) => {
                    const k = `${b.key}|${m}`
                    const isProd = b.key === 'base' && m === d.prod_model
                    return <td key={m} style={{ textAlign: 'center' }}>{isProd ? <span className="muted" title="This is production; its existing eval run is the baseline">baseline</span>
                      : <input type="checkbox" checked={!!sel[k]} onChange={(e) => setSel({ ...sel, [k]: e.target.checked })} />}</td>
                  })}</tr>))}</tbody>
            </table>
            <div className="row" style={{ justifyContent: 'space-between', marginTop: 10 }}>
              <span className="small muted">{cells.length ? `${cells.length} variant${cells.length === 1 ? '' : 's'} × ${d.eval_set.questions} questions = ${cells.length * d.eval_set.questions} agent answers, run together and scored automatically. Cost = the agent's billed credits per answer.` : 'Tick the cells to test.'}</span>
              <button className="btn primary" disabled={!cells.length || busy === 'plan'} onClick={plan}
                title="Creates one agent version per variant, then starts every eval run at once">{busy === 'plan' ? 'Starting…' : `Run ${cells.length || ''} variant${cells.length === 1 ? '' : 's'}`}</button>
            </div>
          </Card>
          {live_.map((rd) => <Running key={rd.ROUND_ID} rd={rd} onChange={r.reload} launchJob={launch[rd.ROUND_ID]} />)}
          {pools.filter((pl) => pl !== cur).map((pl) => <Results key={pl.version} pl={pl} d={d} current={false} onChange={r.reload} />)}
          <OldWarehouses rounds={d.rounds} onChange={r.reload} />
        </>)
      }}</Guard>
    </>
  )
}

// Every finished variant on the same eval-set version is comparable, whichever batch ran it: pool them.
function pool(rounds) {
  const by = {}
  for (const rd of rounds) {
    const p = (by[rd.DATASET_VERSION] ||= { version: rd.DATASET_VERSION, baseline: null, variants: [], concepts: {} })
    if (!p.baseline && rd.baseline) p.baseline = rd.baseline
    p.variants.push(...rd.variants.filter((v) => v.EVAL_RUN).map((v) => ({ ...v, batch: rd.ROUND_ID, started: rd.CREATED_AT })))
    for (const c of rd.concepts || []) {
      const t = (p.concepts[c.id] ||= { id: c.id, name: c.name, by: {} })
      for (const [k, x] of Object.entries(c.by)) if (!(k in t.by)) t.by[k] = x  // rounds arrive newest first
    }
  }
  return Object.values(by).filter((p) => p.variants.length).sort((a, b) => b.version - a.version)
    .map((p) => ({ ...p, concepts: Object.values(p.concepts).sort((a, b) => rateOf(a.by.baseline) - rateOf(b.by.baseline) || a.name.localeCompare(b.name)) }))
}
const rateOf = (x) => (x && x.scored ? x.passed / x.scored : 1)

function Running({ rd, onChange, launchJob }) {
  const [jobId, setJobId] = useState(null)
  const job = useJob(jobId || launchJob, 3000)
  const [err, setErr] = useState(null)
  useEffect(() => { if (job && job.status !== 'RUNNING') { setJobId(null); onChange() } }, [job?.status]) // eslint-disable-line react-hooks/exhaustive-deps
  const working = job?.status === 'RUNNING'
  const step = ROUND_STEPS.findIndex(([, ks]) => ks.includes(rd.STATUS))
  const finished = rd.variants.filter((v) => ['COMPLETED', 'FAILED'].includes(v.RUN_STATUS)).length
  // Setup runs on its own after "Run variants". Offer a retry only when it failed, or when an unfinished round has been
  // left with nothing working on it (e.g. the server restarted mid-setup).
  const incomplete = ['planned', 'creating', 'versions_created'].includes(rd.STATUS) || rd.variants.some((v) => v.ALIAS && !v.EVAL_RUN)
  const stale = Date.now() - new Date(rd.CREATED_AT).getTime() > 3 * 60 * 1000
  const stuck = incomplete && !working && (job?.status === 'FAILED' || (!job && !launchJob && stale))
  const retry = async () => { setErr(null); try { setJobId((await api(`/lab/${rd.ROUND_ID}/launch`, { method: 'POST', body: {} })).job_id) } catch (e) { setErr(String(e)) } }
  return (
    <Card title={`Running ${rd.variants.length} variant${rd.variants.length === 1 ? '' : 's'}`} style={{ marginTop: 16 }} sub={`Started ${fmtTs(rd.CREATED_AT)} on eval set v${rd.DATASET_VERSION}`}>
      <div className="lab-steps" style={{ marginBottom: 8 }}>{ROUND_STEPS.map(([l], i) => <span key={l} className={i < step ? 'done' : i === step ? 'on' : ''}>{l}</span>)}</div>
      <div className="lab-run-names">{rd.variants.map((v) => (
        <span key={v.VARIANT_ID} className={`chip ${['COMPLETED'].includes(v.RUN_STATUS) ? 'done' : v.RUN_STATUS === 'FAILED' ? 'fail' : ''}`}
          title={v.RUN_STATUS === 'COMPLETED' ? 'eval run finished' : v.RUN_STATUS === 'FAILED' ? 'eval run failed' : v.EVAL_RUN ? 'eval run in progress' : 'setting up'}>
          {v.RUN_STATUS === 'COMPLETED' ? '✓ ' : v.RUN_STATUS === 'FAILED' ? '✕ ' : ''}{v.NAME}</span>))}</div>
      <div className="small">
        {working || (incomplete && !stuck) ? <>Setting up: {(job?.log || []).slice(-1)[0] || 'creating agent versions…'} <span className="muted">All eval runs start together once the versions exist.</span></>
          : <>{finished} of {rd.variants.length} eval runs finished. Scores, judges and credits are picked up automatically every couple of minutes; this page refreshes on its own
            {rd.checked_at ? <span className="muted"> · last checked {new Date(rd.checked_at * 1000).toLocaleTimeString()}</span> : null}.</>}
        {stuck && <button className="btn sm primary" style={{ marginLeft: 8 }} onClick={retry}>Retry setup</button>}
      </div>
      {rd.variants.some((v) => v.STATUS === 'failed') && <div className="small bad-text" style={{ marginTop: 6 }}>{rd.variants.filter((v) => v.STATUS === 'failed').map((v) => `${v.NAME}: ${v.NOTE}`).join(' · ')}</div>}
      {(err || job?.status === 'FAILED') && <div className="small bad-text" style={{ marginTop: 6 }}>{err || job.error}</div>}
    </Card>
  )
}

function Results({ pl, d, current, onChange }) {
  const [act, setAct] = useState(null) // {kind: export|promote, v, data}
  const rd = { baseline: pl.baseline, variants: pl.variants, concepts: pl.concepts }
  const open = async (kind, v) => {
    setAct({ kind, v, data: null })
    try {
      const data = kind === 'export' ? await api(`/lab/variant/${v.VARIANT_ID}/export`) : await api(`/lab/variant/${v.VARIANT_ID}/promote`, { method: 'POST', body: {} })
      setAct({ kind, v, data })
    } catch (e) { setAct({ kind, v, error: String(e) }) }
  }
  return (
    <Card title={current ? `All experiments so far · eval set v${pl.version}` : `Older experiments · eval set v${pl.version}`} style={{ marginTop: current ? 0 : 16 }}
      sub={`${pl.variants.length} variant${pl.variants.length === 1 ? '' : 's'} tested${current ? '' : ' (an older eval set: not comparable with the current one)'}. One run each: gaps of a few points are within run-to-run noise.`}>
      <Frontier rd={rd} />
      <VariantTable pl={pl} d={d} current={current} onAct={open} />
      {act && <ActionPanel act={act} onClose={() => setAct(null)} onDone={() => { setAct(null); onChange() }} />}
      <Metrics rd={rd} d={d} />
      <Batches pl={pl} />
      <Concepts rd={rd} />
    </Card>
  )
}

function download(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }))
  const el = document.createElement('a'); el.href = url; el.download = name; el.click(); URL.revokeObjectURL(url)
}

function ActionPanel({ act, onClose, onDone }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const { kind, v, data } = act
  const promote = async () => {
    setBusy(true); setErr(null)
    try { await api(`/lab/variant/${v.VARIANT_ID}/promote?confirm=true`, { method: 'POST', body: {} }); onDone() } catch (e) { setErr(String(e)) } finally { setBusy(false) }
  }
  return (
    <div className="note-box small lab-act">
      <div className="row" style={{ justifyContent: 'space-between' }}><b>{kind === 'export' ? `Export ${v.NAME}` : `Make ${v.NAME} production`}</b><button className="linkish" onClick={onClose}>close</button></div>
      {act.error && <div className="bad-text">{act.error}</div>}
      {!data && !act.error && <div className="muted">Loading…</div>}
      {data && kind === 'export' && <>
        <div style={{ margin: '6px 0' }}>The agent spec as tested ({data.version}), with production's tool warehouses.
          {data.changed_views.length ? <> It uses the updated semantic view{data.changed_views.length === 1 ? '' : 's'} {data.changed_views.map((c) => <span key={c.view}><b>{c.view}</b> (edited copy of {c.replaces})</span>)}; the deploy SQL creates {data.changed_views.length === 1 ? 'it' : 'them'} first, from the DDL as tested.</>
            : <> It uses production's semantic view{data.semantic_views.length === 1 ? '' : 's'} unchanged ({data.semantic_views.join(', ')}).</>}</div>
        <div className="row" style={{ gap: 6 }}>
          <button className="btn sm" onClick={() => download(`${v.NAME.toLowerCase()}_spec.json`, JSON.stringify(data.spec, null, 2), 'application/json')}>Download spec (JSON)</button>
          <button className="btn sm" onClick={() => download(`${v.NAME.toLowerCase()}_deploy.sql`, data.sql, 'text/plain')}>Download deploy SQL</button>
          {data.views_sql && <button className="btn sm" onClick={() => download(`${v.NAME.toLowerCase()}_semantic_views.sql`, data.views_sql, 'text/plain')}>Download semantic view DDL</button>}
          <button className="btn sm" onClick={() => navigator.clipboard.writeText(data.sql)}>Copy SQL</button>
        </div>
        <pre className="mono small" style={{ maxHeight: 220, overflow: 'auto', marginTop: 8 }}>{data.sql}</pre>
      </>}
      {data && kind === 'promote' && <>
        <ul style={{ margin: '6px 0 8px 18px', padding: 0 }}>
          <li>{data.plan.note}</li>
          <li>The agent's default version moves from {data.plan.from_default || 'its current default'} to {data.plan.to_version || 'the new version'}: callers that don't name a version get this one.</li>
          <li>The flywheel treats it as production from now on (baseline, judging, simulation) instead of <b>{data.plan.from_alias}</b>.</li>
          <li>Nothing is deleted. Roll back from the banner at the top of this page.</li>
        </ul>
        <button className="btn primary sm" disabled={busy} onClick={promote}>{busy ? 'Promoting…' : `Yes, make ${v.NAME} production`}</button>
        {err && <div className="bad-text" style={{ marginTop: 6 }}>{err}</div>}
      </>}
    </div>
  )
}

function Promotion({ d, onChange }) {
  const [plan, setPlan] = useState(null)
  const [err, setErr] = useState(null)
  const p = d.promotion
  if (!p?.TO_ALIAS) return null
  const go = async (confirm) => {
    setErr(null)
    try { const x = await api(`/lab/rollback${confirm ? '?confirm=true' : ''}`, { method: 'POST', body: {} }); if (confirm) { setPlan(null); onChange() } else setPlan(x.plan) } catch (e) { setErr(String(e)) }
  }
  return (
    <div className="note-box small" style={{ marginBottom: 12 }}>
      <b>{p.VARIANT_NAME || p.TO_ALIAS}</b> is in production since {fmtTs(p.CREATED_AT)}: the agent's default version is {p.TO_VERSION} (alias {p.TO_ALIAS}).
      It replaced {p.FROM_ALIAS} ({p.FROM_DEFAULT}).
      {!plan ? <button className="btn sm" style={{ marginLeft: 8 }} onClick={() => go(false)}>Roll back to {p.FROM_ALIAS}…</button>
        : <> <b>Roll back to {plan.to_alias}?</b> <button className="btn sm primary" onClick={() => go(true)}>Yes, roll back</button> <button className="linkish" onClick={() => setPlan(null)}>cancel</button></>}
      {err && <span className="bad-text"> {err}</span>}
    </div>
  )
}

function OldWarehouses({ rounds, onChange }) {
  const old = rounds.filter((x) => (x.WAREHOUSES || []).length && x.STATUS !== 'torn_down' && !LIVE.includes(x.STATUS))
  const [busy, setBusy] = useState(false)
  if (!old.length) return null
  const drop = async () => {
    setBusy(true)
    try { for (const x of old) await api(`/lab/${x.ROUND_ID}/teardown?confirm=true`, { method: 'POST', body: {} }) } finally { setBusy(false); onChange() }
  }
  return (
    <div className="small muted" style={{ marginTop: 16 }}>
      Earlier experiments created their own tool warehouses ({old.flatMap((x) => x.WAREHOUSES).join(', ')}). New ones use production's. Those versions can't run once these are gone; results are kept.
      <button className="btn sm" style={{ marginLeft: 8 }} disabled={busy} onClick={drop}>{busy ? 'Dropping…' : `Drop ${old.flatMap((x) => x.WAREHOUSES).length} warehouses`}</button>
    </div>
  )
}

function Concepts({ rd }) {
  const [changed, setChanged] = useState(false)
  const [q, setQ] = useState('')
  const [frontier, setFrontier] = useState(true)
  const { by, Th } = useSort('baseline', 'asc')
  if (!rd.concepts?.length) return null
  const pareto = new Set(rd.variants.filter((v) => v.IS_PARETO).map((v) => v.NAME))
  const allCols = [...(rd.baseline ? ['baseline'] : []), ...rd.variants.map((v) => v.NAME)].filter((k) => rd.concepts.some((c) => c.by[k]))
  if (!allCols.length) return null
  const cols = allCols.filter((k) => k === 'baseline' || !frontier || pareto.has(k))
  const rate = (x) => (x && x.scored ? x.passed / x.scored : null)
  const needle = q.trim().toLowerCase()
  const keep = rd.concepts.filter((c) => (!needle || c.name.toLowerCase().includes(needle))
    && (!changed || cols.some((k) => k !== 'baseline' && c.by.baseline && c.by[k] && c.by[k].passed !== c.by.baseline.passed)))
  const rows = by(keep, (c, k) => (k === 'name' ? c.name : rate(c.by[k])))
  return (
    <Fold title="By business concept" count={rd.concepts.length}>
      <div className="small muted">Eval questions about each concept answered correctly (answer correctness). Blue / pink = more / fewer correct than the baseline. Click a column to sort by it.</div>
      <div className="row lab-tools">
        <input placeholder="filter concepts" value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="seg lab-seg" role="group" aria-label="Which variants">
          <button className={frontier ? 'on' : ''} onClick={() => setFrontier(true)} title="Variants nothing else beats on both cost and correctness">On the frontier</button>
          <button className={!frontier ? 'on' : ''} onClick={() => setFrontier(false)}>All variants</button>
        </div>
        <div className="seg lab-seg" role="group" aria-label="Which concepts">
          <button className={!changed ? 'on' : ''} onClick={() => setChanged(false)}>All concepts</button>
          <button className={changed ? 'on' : ''} onClick={() => setChanged(true)}>Only those that moved</button>
        </div>
        <span className="small muted">{rows.length} of {rd.concepts.length} shown</span>
      </div>
      <table className="t plain small lab-concepts">
        <thead><tr><Th k="name">Concept</Th>{cols.map((k) => <Th key={k} k={k} style={{ textAlign: 'center' }}>{k}</Th>)}</tr></thead>
        <tbody>{rows.map((c) => (
          <tr key={c.id}><td>{c.name}</td>
            {cols.map((k) => {
              const x = c.by[k], b = c.by.baseline
              const dlt = k !== 'baseline' && x && b ? x.passed - b.passed : 0
              return <td key={k} style={{ textAlign: 'center' }} className={dlt > 0 ? 'ok-text' : dlt < 0 ? 'bad-text' : ''}>
                {x ? <>{x.passed}/{x.scored} <span className="muted">{Math.round(100 * rate(x))}%</span>{dlt ? <b> {dlt > 0 ? '+' : ''}{dlt}</b> : null}</> : <span className="muted">–</span>}</td>
            })}</tr>))}
          {!rows.length && <tr><td colSpan={cols.length + 1} className="muted">{changed ? 'No concept moved between the baseline and these variants.' : 'Nothing matches the filter.'}</td></tr>}
        </tbody>
      </table>
    </Fold>
  )
}

const pct = (v) => (v == null ? '–' : `${Math.round(100 * v)}%`)
const sec = (ms) => (ms == null ? '–' : `${num(ms / 1000, 1)}s`)
const cr = (v) => (v.CREDITS_PER_REQUEST == null ? '–' : <>{num(v.CREDITS_PER_REQUEST, 4)}{v.N_BILLED != null && v.N_RECORDS && v.N_BILLED < v.N_RECORDS ? <span className="muted" title="Billing lags hours; cost is partial"> · {v.N_BILLED}/{v.N_RECORDS} billed</span> : null}</>)

function Frontier({ rd }) {
  const pts = [...(rd.baseline ? [{ ...rd.baseline, NAME: 'baseline', base: true }] : []), ...rd.variants].filter((v) => v.CORRECT_RATE != null && v.CREDITS_PER_REQUEST != null)
    .map((v) => ({ name: v.NAME, x: v.CREDITS_PER_REQUEST, y: Math.round(1000 * v.CORRECT_RATE) / 10, pareto: v.IS_PARETO, base: v.base }))
  const partial = [...rd.variants, rd.baseline].some((v) => v && v.N_BILLED != null && v.N_RECORDS && v.N_BILLED < v.N_RECORDS)
  if (!pts.length) return <div className="small muted" style={{ marginTop: 10 }}>The frontier appears once runs finish and are billed.</div>
  return (
    <div style={{ marginTop: 14 }}>
      {pts.length > 0 && <>
        <div className="small"><b>Cost vs correctness</b><span className="muted"> · up and to the left is better · blue line = the frontier (nothing is both cheaper and more correct than a point on it){partial ? ' · cost still partial: billing lags hours' : ''}</span></div>
        <ResponsiveContainer width="100%" height={260}>
          <ScatterChart margin={{ top: 16, right: 24, bottom: 8, left: 0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke="#eef1f5" />
            <XAxis type="number" dataKey="x" name="credits / answer" fontSize={11} tickFormatter={(v) => v.toFixed(3)} label={{ value: 'credits per answer', position: 'insideBottom', offset: -2, fontSize: 11 }} />
            <YAxis type="number" dataKey="y" name="correct %" unit="%" fontSize={11} domain={['auto', 'auto']} />
            <ZAxis range={[90, 90]} />
            <Tooltip formatter={(v, n) => (n === 'credits / answer' ? Number(v).toFixed(4) : `${v}%`)} labelFormatter={() => ''} />
            {[['frontier', '#29B5E8', (p) => p.pareto], ['dominated', '#94a3b8', (p) => !p.pareto && !p.base], ['baseline', '#11567F', (p) => p.base && !p.pareto]].map(([k, c, f]) => (
              <Scatter key={k} name={k} data={pts.filter(f).sort((a, b) => a.x - b.x)} fill={c} isAnimationActive={false}
                line={k === 'frontier' ? { stroke: c, strokeWidth: 2 } : false} lineType="joint">
                <LabelList dataKey="name" position="top" fontSize={10} fill="#334155" />
              </Scatter>))}
          </ScatterChart>
        </ResponsiveContainer>
      </>}
    </div>
  )
}

// One row per batch of variants run together: what it tried and its best result, so batches read as a history.
function Batches({ pl }) {
  const by = {}
  for (const v of pl.variants) (by[v.batch] ||= { batch: v.batch, started: v.started, vs: [] }).vs.push(v)
  const rows = Object.values(by).sort((a, b) => String(b.started).localeCompare(String(a.started)))
  if (rows.length < 2) return null
  const b = pl.baseline?.CORRECT_RATE
  return (
    <Fold title="By batch" count={rows.length}>
      <div className="small muted">Each set of variants started together, newest first.</div>
      <table className="t plain small">
        <thead><tr><th>Started</th><th>Variants</th><th>Best correct</th><th>Cheapest</th><th>On the frontier</th></tr></thead>
        <tbody>{rows.map((r) => {
          const done = r.vs.filter((v) => v.CORRECT_RATE != null)
          const best = done.reduce((m, v) => (!m || v.CORRECT_RATE > m.CORRECT_RATE ? v : m), null)
          const cheap = done.filter((v) => v.CREDITS_PER_REQUEST != null).reduce((m, v) => (!m || v.CREDITS_PER_REQUEST < m.CREDITS_PER_REQUEST ? v : m), null)
          return (
            <tr key={r.batch}><td>{fmtTs(r.started)}</td><td>{r.vs.map((v) => v.NAME).join(', ')}</td>
              <td>{best ? <>{pct(best.CORRECT_RATE)} <span className="muted">{best.NAME}</span>{b != null && <span className={best.CORRECT_RATE >= b ? 'ok-text' : 'bad-text'}> {best.CORRECT_RATE >= b ? '+' : ''}{Math.round(100 * (best.CORRECT_RATE - b))} pts</span>}</> : '–'}</td>
              <td>{cheap ? <>{num(cheap.CREDITS_PER_REQUEST, 4)} <span className="muted">{cheap.NAME}</span></> : '–'}</td>
              <td>{r.vs.filter((v) => v.IS_PARETO).map((v) => v.NAME).join(', ') || <span className="muted">none</span>}</td></tr>)
        })}</tbody>
      </table>
    </Fold>
  )
}

function Fold({ title, count, children }) {
  const [open, setOpen] = useState(false)
  return (
    <div style={{ marginTop: 14 }}>
      <button className="linkish lab-fold" onClick={() => setOpen(!open)}>{open ? '▾' : '▸'} <b>{title}</b>{count != null && <span className="muted"> ({count})</span>}</button>
      {open && <div style={{ marginTop: 4 }}>{children}</div>}
    </div>
  )
}

// Click a header to sort (again to reverse); nulls always last.
function TableTools({ q, setQ, frontier, setFrontier, placeholder, shown, total }) {
  return (
    <div className="row lab-tools">
      <input placeholder={placeholder} value={q} onChange={(e) => setQ(e.target.value)} />
      <div className="seg lab-seg" role="group" aria-label="Which variants">
        <button className={frontier ? 'on' : ''} onClick={() => setFrontier(true)} title="Variants nothing else beats on both cost and correctness">On the frontier</button>
        <button className={!frontier ? 'on' : ''} onClick={() => setFrontier(false)}>All variants</button>
      </div>
      <span className="small muted">{shown} of {total} shown</span>
    </div>
  )
}

// What a variant changed, by suggestion tag (stable across accept / reject), with the full titles for search and hover.
const changeList = (v, d) => (v.BUNDLE || []).map((id) => (d.changes || {})[id] || { tag: 'unknown change', title: id })
const changesOf = (v, d) => (changeList(v, d).length ? changeList(v, d).map((c) => `${c.tag} ${c.title}`).join(' + ') : 'none')
function Changes({ v, d }) {
  const cs = changeList(v, d)
  if (!cs.length) return <span className="muted">none (production spec)</span>
  return <div className="lab-chg">{cs.map((c, i) => (
    <span key={i} className="pill p-teal" title={`${c.title}${c.status && c.status !== 'accepted' ? ` (now ${c.status})` : ''}`}>{c.tag}</span>))}</div>
}

function VariantTable({ pl, d, current, onAct }) {
  const [q, setQ] = useState('')
  const [frontier, setFrontier] = useState(true)
  const { by, Th } = useSort('CORRECT_RATE')
  const get = (v, k) => (k === 'CHANGES' ? changesOf(v, d) : k === 'IS_PARETO' ? (v.IS_PARETO ? 1 : v.IS_PARETO === false ? 0 : null) : v[k])
  const needle = q.trim().toLowerCase()
  const keep = pl.variants.filter((v) => (!frontier || v.IS_PARETO) && (!needle || `${v.NAME} ${v.ALIAS} ${v.MODEL} ${changesOf(v, d)}`.toLowerCase().includes(needle)))
  const rows = by(keep, get)
  return (
    <div style={{ marginTop: 12 }}>
      <TableTools q={q} setQ={setQ} frontier={frontier} setFrontier={setFrontier} placeholder="filter variants, models, changes" shown={rows.length} total={pl.variants.length} />
      <table className="t plain small">
        <thead><tr><Th k="NAME">Variant</Th><Th k="MODEL">Model</Th><Th k="CHANGES">Changes</Th><Th k="CORRECT_RATE">Correct</Th><Th k="CREDITS_PER_REQUEST">Credits / answer</Th><Th k="P95_MS">p95</Th><Th k="IS_PARETO">Frontier</Th><th /></tr></thead>
        <tbody>
          {pl.baseline && <tr className="muted"><td><b>baseline</b> · {d.prod_alias} (production, always shown)</td><td>{d.prod_model}</td><td>none</td>
            <td>{pct(pl.baseline.CORRECT_RATE)}</td><td>{cr(pl.baseline)}</td><td>{sec(pl.baseline.P95_MS)}</td><td>{pl.baseline.IS_PARETO ? 'on frontier' : pl.baseline.IS_PARETO === false ? 'dominated' : '–'}</td><td /></tr>}
          {rows.map((v) => (
            <tr key={v.VARIANT_ID}>
              <td><b>{v.NAME}</b> <span className="muted">{v.ALIAS} · {fmtTs(v.started)}</span>{v.RUN_STATUS !== 'COMPLETED' && <span className="muted"> · {v.RUN_STATUS === 'FAILED' ? <span className="bad-text">run failed</span> : 'running'}</span>}</td>
              <td>{v.MODEL}</td><td><Changes v={v} d={d} /></td>
              <td>{pct(v.CORRECT_RATE)}</td><td>{cr(v)}</td><td>{sec(v.P95_MS)}</td>
              <td>{v.IS_PARETO ? <b className="ok-text">on frontier</b> : v.IS_PARETO === false ? <span className="muted">dominated</span> : '–'}</td>
              <td style={{ whiteSpace: 'nowrap' }}>{v.RUN_STATUS === 'COMPLETED' && <>
                <button className="btn sm" onClick={() => onAct('export', v)}>Export</button>{' '}
                {current && v.ALIAS !== d.prod_alias && <button className="btn sm" onClick={() => onAct('promote', v)}>Make production…</button>}</>}</td>
            </tr>))}
          {!rows.length && <tr><td colSpan={8} className="muted">{frontier ? 'No variant is on the frontier yet. Switch to “All variants” to see them all.' : 'Nothing matches the filter.'}</td></tr>}
        </tbody>
      </table>
    </div>
  )
}

function Metrics({ rd, d }) {
  const [q, setQ] = useState('')
  const [frontier, setFrontier] = useState(true)
  const { by, Th } = useSort('metric', 'asc')
  const all = [...(rd.baseline ? [{ ...rd.baseline, NAME: 'baseline', base: true }] : []), ...rd.variants].filter((v) => v.metrics?.length)
  if (!all.length) return null
  const cols = all.filter((v) => v.base || !frontier || v.IS_PARETO)
  const metricKeys = [...new Map(all.flatMap((v) => v.metrics.map((m) => [m.metric, m]))).values()]
  const needle = q.trim().toLowerCase()
  const cell = (v, metric) => v.metrics.find((y) => y.metric === metric)
  const rate = (x) => (x && x.scored ? x.passed / x.scored : null)
  const rows = by(metricKeys.filter((m) => !needle || `${m.label} ${m.metric} ${m.kind === 'builtin' ? 'cortex' : 'judge'}`.toLowerCase().includes(needle)),
    (m, k) => (k === 'metric' ? m.label : rate(cell(all.find((v) => v.NAME === k) || { metrics: [] }, m.metric))))
  return (
    <Fold title="Every metric" count={metricKeys.length}>
      <div className="small muted">Passed / scored at the pass threshold ({d.threshold}). Click a column to sort by it. One run per variant: gaps of a few points are within run-to-run noise.</div>
      <TableTools q={q} setQ={setQ} frontier={frontier} setFrontier={setFrontier} placeholder="filter metrics (name, cortex, judge)" shown={rows.length} total={metricKeys.length} />
      <table className="t plain small"><thead><tr><Th k="metric">Metric</Th>{cols.map((v) => <Th key={v.NAME} k={v.NAME} style={{ textAlign: 'center' }}>{v.NAME}</Th>)}</tr></thead>
        <tbody>{rows.map((m) => (
          <tr key={m.metric}><td>{m.label}{m.version ? <span className="muted"> v{m.version}</span> : ''}<span className="muted"> · {m.kind === 'builtin' ? 'Cortex' : 'judge'}</span></td>
            {cols.map((v) => { const x = cell(v, m.metric); return <td key={v.NAME} style={{ textAlign: 'center' }} className={x && x.scored && x.passed / x.scored < 0.6 ? 'bad-cell' : ''}>{x ? `${x.passed}/${x.scored}` : '–'}</td> })}</tr>))}
          {!rows.length && <tr><td colSpan={cols.length + 1} className="muted">Nothing matches the filter.</td></tr>}</tbody></table>
    </Fold>
  )
}
