import { useEffect, useState } from 'react'
import { api, num, short, useApi } from '../api'
import { EvalResult } from '../components/ConceptPanel'
import { Card, Empty, ErrorBox, Loading } from '../components/ui'

const KIND = (x) => (x.ASSET_TYPE === 'SV_MEMBER' ? String(x.ASSET_KIND || 'member').toLowerCase() : { SEMANTIC_VIEW: 'semantic view', BASE_TABLE: 'table', VERIFIED_QUERY: 'verified query',
  ONTOLOGY_TERM: 'ontology term', SENSE: 'Cortex Sense', TOOL: 'tool', CHART: 'chart' }[x.ASSET_TYPE] || x.ASSET_TYPE)
const NAME = (x) => (x.ASSET_TYPE === 'SV_MEMBER' ? String(x.ASSET_NAME).split('.').slice(-1)[0] : x.ASSET_NAME)
const uniq = (xs) => Object.values(Object.fromEntries(xs.map((x) => [x.ASSET_ID, x])))

// Two loops on one ontology, described conceptually: what each step does and where it lives. Live numbers stay on the pages.
const EVALS = [
  { title: 'Who asks', line: 'Group the people asking into personas, known or inferred from how they ask', href: '#personas' },
  { title: 'What about', line: 'Map every question onto business concepts in a shared ontology', href: '#ontology' },
  { title: 'Trust the judges', line: 'Calibrate LLM judges against labels and ground truth before relying on them', href: '#judges' },
  { title: 'Judge production', line: 'Score real answers with the trusted judges, no expected answer needed', href: '#production' },
  { title: 'Review the gaps', line: 'Weak answers on concepts the evals barely cover become draft eval questions', href: '#review' },
  { title: 'Grow the eval set', line: 'Approved questions join the next eval set, so tests follow real traffic', href: '#heatmap' },
]
const BETTER = [
  { title: 'Where it fails', line: 'Evaluation results by concept and metric show what the agent gets wrong', href: '#heatmap' },
  { title: 'Suggest fixes', line: 'Cortex Code reads the failures and proposes instruction and semantic-view changes', href: '#improve' },
  { title: 'Test them', line: 'Each change and model choice runs the eval set as a new agent version', href: '#lab' },
  { title: 'Ship the winner', line: 'Promote the best cost / correctness trade-off to production, with rollback', href: '#lab' },
]

function Ring({ title, sub, steps }) {
  return (
    <div className="ring">
      <div className="ring-h"><b>{title}</b><span className="small muted"> · {sub}</span></div>
      <div className="ring-row">
        {steps.map((x, i) => (
          <a key={i} href={x.href} className="ring-step">
            <div className="k">{i + 1}</div><div className="t">{x.title}</div><div className="s">{x.line}</div>
          </a>))}
      </div>
      <div className="ring-back" aria-hidden="true"><span>↺ repeats with new traffic</span></div>
    </div>
  )
}

function Loop() {
  return (
    <div className="rings">
      <Ring title="Keep the evals honest" sub="production shows what to test" steps={EVALS} />
      <Ring title="Make the agent better" sub="the evals show what to fix" steps={BETTER} />
    </div>
  )
}

export default function HowItWorks() {
  const { data, error, loading } = useApi('/pipeline')
  const [rid, setRid] = useState(null)
  const [tr, setTr] = useState(null)
  const [busy, setBusy] = useState(false)
  const run = async (id) => {
    setRid(id); setBusy(true)
    try { setTr(await api(`/pipeline/trace?request_id=${encodeURIComponent(id)}`)) } catch (e) { setTr({ error: String(e.message || e) }) } finally { setBusy(false) }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (data?.examples?.[0]) run(data.examples[0].REQUEST_ID) }, [data])
  if (loading) return <Loading />
  if (error) return <ErrorBox error={error} />
  return (
    <>
      <div className="page-head">
        <div>
          <h1>How it works</h1>
          <p>The flywheel turns real agent traffic into two loops on one shared ontology. The first keeps the evals honest:
            it learns who asks what, judges production answers without needing expected answers, and turns what is answered badly
            and untested into new eval questions. The second makes the agent better: it finds where the agent fails, has Cortex Code
            suggest fixes, tests them as new agent versions, and ships the winner. Everything runs in Snowflake.
            {data.versions === 'prod' ? <> Numbers are for production (<b>{data.prod_alias}</b>).</> : null}</p>
        </div>
      </div>
      <Loop />

      <Card title="Follow one question end to end" style={{ marginTop: 16 }} sub="Pick a real production question and see what each layer of the flywheel makes of it"
        right={<div className="row" style={{ maxWidth: 820, justifyContent: 'flex-end' }}>{(data.examples || []).map((e) => (
          <button key={e.REQUEST_ID} className={`chip ${e.REQUEST_ID === rid ? 'on' : ''}`} onClick={() => run(e.REQUEST_ID)} title={e.QUESTION}>
            “{short(e.QUESTION, 46)}”</button>))}</div>}>
        {!data.examples?.length && <Empty>No production traces in this version yet. Use Simulate & refresh to send some.</Empty>}
        {busy && <Loading label="Tracing through Snowflake…" />}
        {tr?.error && !busy && <ErrorBox error={tr.error} />}
        {tr && !tr.error && !busy && <Trace tr={tr} />}
      </Card>

      <div className="grid g2" style={{ marginTop: 16 }}>
        <Card title="Gaps: asked about, never tested" sub="Business concepts with production questions and no eval question. Configure Evaluation drafts questions for these.">
          {data.gaps?.length ? <table className="t"><thead><tr><th>Concept</th><th>Production questions</th></tr></thead>
            <tbody>{data.gaps.map((g) => <tr key={g.CONCEPT_ID}><td><b>{g.NAME || g.CONCEPT_ID}</b></td><td>{num(g.PROD)}</td></tr>)}</tbody></table>
            : <Empty>Every concept users ask about has eval questions.</Empty>}
        </Card>
        <Card title="What answers most often" sub="Semantic-view members, verified queries and ontology terms the agent's tool calls used, by number of answers">
          <table className="t"><thead><tr><th>Item</th><th>Kind</th><th>Answers</th></tr></thead>
            <tbody>{!(data.top_assets || []).length && <tr><td colSpan={3} className="muted">No tool calls parsed yet.</td></tr>}{(data.top_assets || []).map((x) => (
              <tr key={x.ASSET_ID}><td><b>{NAME(x)}</b></td><td className="small muted">{KIND(x)}</td><td>{num(x.TRACES)}</td></tr>))}</tbody></table>
        </Card>
      </div>
    </>
  )
}

function Trace({ tr }) {
  const t = tr.trace
  const biz = tr.concepts.filter((c) => c.LAYER === 'business')
  const types = tr.concepts.filter((c) => c.LAYER === 'intent_type')
  const tools = uniq(tr.assets.filter((x) => x.ASSET_TYPE === 'TOOL'))
  const data = uniq(tr.assets.filter((x) => x.ASSET_TYPE !== 'TOOL' && x.ASSET_TYPE !== 'CHART'))
  const gaps = biz.filter((c) => c.PROD && !c.EVAL_ROWS)
  return (
    <div className="trace">
      <div className="tcard">
        <div className="k">1 · Who asked</div>
        {t.PERSONA && <div className="small" style={{ marginBottom: 4 }}><b>{t.PERSONA}</b>
          <span className="muted"> · {t.PERSONA_METHOD === 'INFERRED' ? 'inferred from the question' : t.PERSONA_METHOD === 'SIM' ? 'simulated' : 'mapped user'}</span></div>}
        <div className="quote">“{t.QUESTION}”</div>
        <div className="small muted">{t.ALIAS} · {String(t.START_TS).slice(0, 16).replace('T', ' ')}</div>
        <div className="small" style={{ marginTop: 6 }}>Tools called: {tools.length ? tools.map((x) => x.ASSET_NAME).join(', ') : '—'}{t.N_SQL ? ` · ${t.N_SQL} SQL quer${t.N_SQL === 1 ? 'y' : 'ies'}` : ''}</div>
        {t.FEEDBACK_POSITIVE != null && <div className="small" style={{ marginTop: 4 }}>User feedback: {t.FEEDBACK_POSITIVE ? '👍' : '👎'}</div>}
        <div className="small muted" style={{ marginTop: 6 }}>Answer: {short(String(t.ANSWER || '').replace(/\[(table|chart)\][\s\S]*?\[\/\1\]/g, '[$1]'), 180)}</div>
      </div>
      <div className="tcard">
        <div className="k">2 · What was asked</div>
        {tr.intents.length ? tr.intents.slice(0, 5).map((x, i) => (
          <div key={i} style={{ marginBottom: 6 }}><b>{short(x.INTENT_TEXT, 90)}</b>
            <div className="small muted">“{short(x.EVIDENCE_SPAN, 70)}”</div></div>)) : <div className="muted small">Not extracted yet (run the loop)</div>}
        <div className="small muted">AI_COMPLETE splits the question into separate intents.</div>
      </div>
      <div className="tcard">
        <div className="k">3 · Mapped to the ontology</div>
        {biz.map((c) => <div key={c.CONCEPT_ID}><span className="pill p-teal" style={{ marginBottom: 4 }}>{c.NAME}</span></div>)}
        {types.length > 0 && <div className="small muted" style={{ marginTop: 6 }}>Question type: {types.map((c) => c.NAME).join(', ')}</div>}
        <div className="small muted" style={{ marginTop: 6 }}>One question → {biz.length} business concept{biz.length === 1 ? '' : 's'}. AI_EMBED retrieval + LLM pick.</div>
      </div>
      <div className="tcard">
        <div className="k">4 · What actually answered</div>
        {data.length ? data.slice(0, 8).map((x) => (
          <div key={x.ASSET_ID} style={{ marginBottom: 4 }}><b>{NAME(x)}</b> <span className="small muted">{KIND(x)}</span></div>))
          : <div className="muted small">No data assets in the tool calls.</div>}
        {data.length > 8 && <div className="small muted">+{data.length - 8} more</div>}
        {tr.sql && <div className="mono small" style={{ marginTop: 6, background: '#f6f7fb', padding: 6, borderRadius: 6, maxHeight: 90, overflow: 'hidden' }}>{short(tr.sql, 220)}</div>}
        <div className="small muted" style={{ marginTop: 6 }}>Parsed from the tool spans, no LLM.</div>
      </div>
      <div className="tcard">
        <div className="k">5 · Checked against evals</div>
        {biz.map((c) => (
          <div key={c.CONCEPT_ID} style={{ marginBottom: 6 }}><b>{c.NAME}</b>
            <div className="small">{c.EVAL_ROWS ? <>{c.EVAL_ROWS} question{c.EVAL_ROWS === 1 ? '' : 's'} in eval set v{c.EVAL_SET} · {c.EVALS?.scored
              ? <><EvalResult {...c.EVALS} noun="correct" /> on production</> : <span className="muted">not run on production yet</span>}</>
              : <span style={{ color: 'var(--coral)' }}>not in eval set v{c.EVAL_SET}</span>}</div>
          </div>))}
        <div className="small muted">Passed = answer correctness ≥ {tr.pass_threshold}.</div>
      </div>
      <div className="tcard">
        <div className="k">6 · Gap → new eval question</div>
        {gaps.length ? <div className="small" style={{ marginBottom: 6 }}>Not tested: <b>{gaps.map((c) => c.NAME).join(', ')}</b></div>
          : <div className="small" style={{ marginBottom: 6 }}>Every concept in this question is covered by the eval set.</div>}
        {tr.suggestions.length ? tr.suggestions.map((s, i) => (
          <div key={i} style={{ marginBottom: 6 }}>
            <div className="small">→ “{short(s.QUESTION, 110)}”</div>
            <div className="small muted">{s.CONCEPT_NAME} · {s.STATUS === 'accepted' ? `added to eval set v${s.DATASET_VERSION}` : 'waiting for review'}</div>
          </div>)) : gaps.length ? <div className="small muted">No suggestion yet. Open the concept on the Ontology page and click “Suggest a question”.</div> : null}
        <div className="small muted">Written from real traces; expected answer from the governed SQL.</div>
      </div>
    </div>
  )
}
