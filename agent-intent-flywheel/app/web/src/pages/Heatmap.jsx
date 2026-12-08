import { useState } from 'react'
import { isAssetId, num, useApi } from '../api'
import AssetPanel from '../components/AssetPanel'
import ConceptPanel from '../components/ConceptPanel'
import EvalSetBar from '../components/EvalSetBar'
import { Card, Drawer, Guard, Head } from '../components/ui'

const SORTS = { gap: 'Missing evals first', worst: 'Failing first', traffic: 'Most asked' }
const rate = (p) => (p && p.scored ? p.passed / p.scored : null)
// share of answers that failed -> red intensity; passing cells stay near white so only problems stand out
const cellBg = (p) => {
  const v = rate(p)
  if (v == null) return 'var(--panel-2, #f3f4f6)'
  return `rgba(220, 38, 38, ${(0.08 + 0.82 * (1 - v)).toFixed(2)})`
}
const short = (al) => al.replace(/^VERSION\$/, 'v')

export default function Heatmap() {
  const [persona, setPersona] = useState('')
  const ps = useApi('/personas')
  const r = useApi(`/heatmap${persona ? `?persona=${encodeURIComponent(persona)}` : ''}`)
  const [sort, setSort] = useState('gap')
  const [open, setOpen] = useState(null)
  return (
    <>
      <Head title="Evaluation Results"
        sub="Every metric on the latest complete run of the eval set, then, for each business concept, the eval questions about it and how many each agent version got right. Click a concept for details." />
      <EvalSetBar showMetrics onChange={() => r.reload()} />
      <div className="row small" style={{ gap: 8, marginBottom: 10 }}>
        <span className="muted">Questions from</span>
        <select value={persona} onChange={(e) => setPersona(e.target.value)}>
          <option value="">all personas</option>{(ps.data?.personas || []).map((p) => <option key={p.PERSONA_ID} value={p.PERSONA_ID}>{p.NAME}</option>)}</select>
        {persona && <span className="muted">· asked, in-eval-set and results columns count only this persona's questions</span>}
      </div>
      <Guard res={r}>{(d) => {
        const all = (x) => Object.values(x.PASS || {}).reduce((a, p) => ({ passed: a.passed + (p?.passed || 0), scored: a.scored + (p?.scored || 0) }), { passed: 0, scored: 0 })
        const rows = d.rows.filter((x) => x.LAYER === 'business')
          .sort((a, b) =>
            sort === 'gap' ? ((b.COVERAGE_STATUS === 'UNCOVERED') - (a.COVERAGE_STATUS === 'UNCOVERED')) || (b.PROD_TRACES || 0) - (a.PROD_TRACES || 0)
              : sort === 'worst' ? (rate(all(a)) ?? 2) - (rate(all(b)) ?? 2) : (b.PROD_TRACES || 0) - (a.PROD_TRACES || 0))
        const maxProd = Math.max(1, ...rows.map((x) => x.PROD_TRACES || 0))
        const thr = d.pass_threshold ?? 0.6
        return (
          <Card>
            {!d.aliases.length && <div className="note-box small" style={{ marginBottom: 10 }}>No agent version has a complete run of eval set v{d.eval_set?.version} yet{d.versions === 'prod' ? ` on ${d.prod_alias}` : ''}. Run it from the bar above.</div>}
            {(d.not_run || []).length > 0 && d.aliases.length > 0 && <div className="small muted" style={{ marginBottom: 8 }}>Not shown (no complete run of the eval set): {d.not_run.join(', ')}.</div>}
            <div className="row" style={{ justifyContent: 'space-between', marginBottom: 10 }}>
              <div className="small muted">Business concepts from the ontology</div>
              <div className="seg">{Object.entries(SORTS).map(([k, v]) => <button key={k} className={sort === k ? 'on' : ''} onClick={() => setSort(k)}>{v}</button>)}</div>
            </div>
            {d.versions === 'prod' && <div className="small muted" style={{ marginBottom: 8 }}>Production version <b>{d.prod_alias}</b> only. Choose <b>All versions</b> in the sidebar to compare versions side by side.</div>}

            <div style={{ overflowX: 'auto' }}>
                <div className="hm" style={{ gridTemplateColumns: `minmax(180px, 260px) 90px 70px repeat(${d.aliases.length}, minmax(64px, 1fr))` }}>
                  <div className="hm-h" /><div className="hm-h">Asked in production</div><div className="hm-h">In eval set</div>
                  {d.aliases.map((al) => {
                    const run = (d.runs || []).find((x) => x.alias === al)
                    return <div key={al} className="hm-h" title={run ? `${al}: latest complete run of eval set v${run.dataset_version} (${run.run_name})` : al}>{short(al)}
                      <div className={run?.stale ? 'bad-text' : 'muted'}>{al === d.prod_alias ? 'prod · ' : ''}ran v{run?.dataset_version}</div></div>
                  })}
                  {rows.map((x) => (
                    <div key={x.CONCEPT_ID} className="hm-row" onClick={() => setOpen(x.CONCEPT_ID)}>
                      <div className="hm-name" title={x.CONCEPT_ID}>{x.NAME}{x.COVERAGE_STATUS === 'UNCOVERED' && <span className="bad-text small"> · no eval questions</span>}</div>
                      <div className="hm-cell" style={{ background: `rgba(100,116,139,${(0.06 + 0.5 * (x.PROD_TRACES || 0) / maxProd).toFixed(2)})` }}>{num(x.PROD_TRACES || 0)}</div>
                      <div className="hm-cell" style={{ background: x.EVAL_SET_QUESTIONS ? '#f8fafc' : 'transparent' }}>{x.EVAL_SET_QUESTIONS || <span className="bad-text">0</span>}</div>
                      {d.aliases.map((al) => {
                        const p = x.PASS?.[al]
                        const v = rate(p)
                        return <div key={al} className="hm-cell" style={{ background: cellBg(p), color: v != null && v < 0.4 ? '#fff' : undefined }}
                          title={p?.scored ? `${x.NAME} · ${al}: ${p.passed} of ${p.scored} eval-set questions correct` : `${x.NAME} · ${al}: no eval-set questions about it`}>
                          {p?.scored ? `${p.passed}/${p.scored}` : ''}</div>
                      })}
                    </div>))}
                </div>
                <div className="row small muted" style={{ marginTop: 10, gap: 14 }}>
                  <span>Cell = questions about the concept answered correctly / questions about it in the eval set (answer correctness ≥ {thr}), from that version's latest complete run.</span>
                  <span className="row" style={{ gap: 4 }}>all passed{[1, 0.75, 0.5, 0.25, 0].map((v) => <span key={v} className="hm-key" style={{ background: cellBg({ passed: v * 4, scored: 4 }) }} />)}all failed</span>
                  <span className="row" style={{ gap: 4 }}><span className="hm-key" style={{ background: cellBg(null) }} />no questions in the eval set</span>
                </div>
              </div>
            <div className="small muted" style={{ marginTop: 8 }}>An eval question can be about several concepts, so it can count in several rows.</div>
          </Card>
        )
      }}</Guard>
      {open && <Drawer onClose={() => setOpen(null)}>{isAssetId(open) ? <AssetPanel key={open} id={open} onSelect={setOpen} />
        : <ConceptPanel key={open} id={open} onSelectAsset={setOpen} />}</Drawer>}
    </>
  )
}
