import { useState } from 'react'
import { fmtTs, num, short, useApi } from '../api'
import { TraceDrawer } from '../pages/Traces'
import { Mark } from './ConceptPanel'
import { Empty, ErrorBox, Loading } from './ui'

const TYPE_LABEL = { SEMANTIC_VIEW: 'Semantic view', VERIFIED_QUERY: 'Verified query', ONTOLOGY_TERM: 'Business Ontology term', SENSE: 'Cortex Sense lookup',
  BASE_TABLE: 'Physical table', PHYSICAL_TABLE: 'Physical table', LOGICAL_TABLE: 'Logical table', CHART: 'Chart', TOOL: 'Tool', SEARCH: 'Search' }
const STRUCT_TITLE = { LOGICAL_TABLE: 'Members used from this table', PHYSICAL_TABLE: 'Members used from this table', SEMANTIC_VIEW: 'Logical tables used', TOOL: 'Semantic views it queried' }

const Frac = ({ v }) => (!v?.scored ? <span className="muted">–</span>
  : <span style={{ color: v.passed / v.scored < 0.6 ? 'var(--coral)' : undefined, fontWeight: 600 }}>{v.passed} of {v.scored}</span>)

// Any ontology node that is not a concept (tool, semantic view, member, logical / physical table, verified query, ...),
// laid out like the concept panel: how it performs, every metric, which concepts it served, where it sits, the questions.
export default function AssetPanel({ id, onSelect }) {
  const r = useApi(`/assets/360?asset_id=${encodeURIComponent(id)}`, [id])
  const [traceId, setTraceId] = useState(null)
  if (r.loading && !r.data) return <Loading />
  if (r.error) return <ErrorBox error={r.error} />
  const d = r.data
  const a = d.asset || {}
  const type = a.ASSET_TYPE || (id.startsWith('m:') ? 'SV_MEMBER' : undefined)
  if (!a.ASSET_NAME && id.startsWith('m:')) a.ASSET_NAME = id.split(':').slice(-1)[0]
  const kind = type === 'SV_MEMBER' ? `Semantic view ${(a.ASSET_KIND || 'member').toLowerCase()}` : TYPE_LABEL[type] || type
  const name = type === 'SV_MEMBER' ? String(a.ASSET_NAME).split('.').slice(-1)[0] : type === 'PHYSICAL_TABLE' ? String(a.ASSET_NAME).split('.').slice(-1)[0] : a.ASSET_NAME
  const t = d.totals || {}
  const go = (x) => onSelect?.(x)
  return (
    <div className="c360">
      <div className="small muted">{kind}</div>
      <h2 style={{ fontSize: 19 }}>{name || id}</h2>
      {type === 'PHYSICAL_TABLE' && <div className="small mono muted">{a.ASSET_NAME}</div>}
      {d.parents?.length > 0 && <div className="row small" style={{ gap: 6, marginTop: 4, flexWrap: 'wrap' }}><span className="muted">in</span>
        {d.parents.map((p) => <span key={p.id} className="chip click" onClick={() => go(p.id)}>{p.name} <span className="muted">{p.kind}</span></span>)}</div>}
      {d.member?.COMMENT && <p style={{ lineHeight: 1.5, margin: '6px 0' }}>{d.member.COMMENT}</p>}
      {d.member?.EXPRESSION && <div className="mono small" style={{ background: '#f6f7fb', padding: 8, borderRadius: 8, marginTop: 6, whiteSpace: 'pre-wrap' }}>{d.member.EXPRESSION}</div>}

      {!t.N && <div className="note-box small" style={{ marginTop: 10 }}>No answer used this {kind ? kind.toLowerCase() : 'item'} in the selected version(s), so there is nothing to score yet.{d.member ? '' : ' It may be declared in the ontology but never queried.'}</div>}
      <div className="c360-sec">
        <h3>How it performs</h3>
        <div className="small muted" style={{ marginBottom: 6 }}>{num(t.N)} answers used it: {num(t.N_PROD)} production, {num(t.N_EVAL)} eval-run</div>
        <div className="perf">
          <div className="perf-box" title={`Eval-run answers that used it, graded against the expected answer (score ≥ ${d.pass_threshold})`}>
            <div className="perf-k">Eval runs</div>
            {d.performance.eval.scored ? <div className="perf-v"><Frac v={d.performance.eval} /> <span className="perf-u">correct</span></div> : <div className="perf-v muted">No eval answers</div>}
            <div className="small muted">vs the expected answer</div>
          </div>
          <div className="perf-box" title={`Production answers that used it, graded by the reference-free correctness judge (score ≥ ${d.pass_threshold})`}>
            <div className="perf-k">Production</div>
            {d.performance.prod.scored ? <div className="perf-v"><Frac v={d.performance.prod} /> <span className="perf-u">judged correct</span></div> : <div className="perf-v muted">Not judged yet</div>}
            <div className="small muted">by the correctness judge</div>
          </div>
        </div>
        {d.metrics?.length > 0 && (
          <table className="t plain small" style={{ marginTop: 8 }}>
            <thead><tr><th>Metric</th><th>Eval runs</th><th>Production</th></tr></thead>
            <tbody>{d.metrics.map((m) => (
              <tr key={m.metric}><td>{m.label}{m.kind === 'builtin' && <span className="muted"> · Cortex</span>}</td>
                <td><Frac v={m.eval} /></td><td>{m.kind === 'builtin' ? <span className="muted">eval only</span> : <Frac v={m.prod} />}</td></tr>))}</tbody>
          </table>)}
      </div>

      <div className="c360-sec">
        <h3>Concepts the questions were about</h3>
        <div className="small muted" style={{ marginBottom: 6 }}>Share of the {num(t.N)} answers that used it. A question can be about several concepts, so shares add up to more than 100%.</div>
        {d.concepts?.length ? d.concepts.map((c) => (
          <div key={c.CONCEPT_ID} className="cov-row click" style={{ gridTemplateColumns: 'minmax(120px, 1fr) 1fr 90px', cursor: 'pointer' }} onClick={() => go(c.CONCEPT_ID)}>
            <span className="sd-name"><b>{c.NAME}</b></span>
            <span className="cov-bar"><span style={{ width: `${Math.min(100, 100 * c.SHARE)}%`, minWidth: c.SHARE > 0 ? 3 : 0 }} /></span>
            <span className="cov-n">{num(c.N)} · {Math.round(100 * c.SHARE)}%</span>
          </div>)) : <Empty>No concept resolved for these questions yet.</Empty>}
      </div>

      {d.structure?.length > 0 && (
        <div className="c360-sec">
          <h3>{STRUCT_TITLE[type] || 'Contains'}</h3>
          {d.structure.map((x) => (
            <div key={x.id} className="line" onClick={() => go(x.id)} style={{ cursor: 'pointer' }}>
              <b>{x.name}</b> <span className="small muted">{x.kind} · used in {num(x.n)} answers</span>
            </div>))}
        </div>)}

      <div className="c360-sec">
        <h3>Questions that used it</h3>
        {d.traces?.length ? d.traces.slice(0, 12).map((x) => (
          <div key={x.REQUEST_ID} className="line" onClick={() => setTraceId(x.REQUEST_ID)} style={{ cursor: 'pointer' }} title="Open the trace">
            <div>“{short(x.QUESTION, 150)}”{' '}
              {x.SOURCE === 'EVAL' ? x.AC != null && <Mark v={x.AC} thr={d.pass_threshold} /> : x.JC != null && <Mark v={x.JC} thr={d.pass_threshold} />}</div>
            <div className="small muted">{fmtTs(x.START_TS)} · {x.ALIAS} · {x.SOURCE === 'EVAL' ? 'eval run (vs expected answer)' : 'production (judge)'}</div>
          </div>)) : <Empty />}
        {d.traces?.length >= 30 && <div className="small muted">Latest 30 shown.</div>}
      </div>
      {traceId && <TraceDrawer id={traceId} onClose={() => setTraceId(null)} />}
    </div>
  )
}
