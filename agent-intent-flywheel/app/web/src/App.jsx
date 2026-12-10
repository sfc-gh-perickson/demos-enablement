import { useEffect, useState } from 'react'
import { Activity, BookOpen, Check, ChevronsUpDown, Settings, ChartScatter, ClipboardCheck, FlaskConical, Gavel, Grid3x3, Network, Radar, ScrollText, Users, WandSparkles } from 'lucide-react'
import { api, getAgent, getVersions, setAgent, setVersions, useApi } from './api'
import AddAgent from './components/AddAgent'
import { Drawer } from './components/ui'
import HowItWorks from './pages/HowItWorks'
import Personas from './pages/Personas'
import Overview, { AgentSetup } from './pages/Overview'
import Ontology from './pages/Ontology'
import Heatmap from './pages/Heatmap'
import Production from './pages/Production'
import Review from './pages/Review'
import Judges from './pages/Judges'
import Traces from './pages/Traces'
import Improve from './pages/Improve'
import Lab from './pages/Lab'

// The story, in order: who asks -> simulate them -> what they ask about -> build and calibrate judges on that traffic
// -> judge production (no expected answer) -> review what we answer badly and do not test -> run the next eval set,
// scored by the Cortex built-ins and the same judges -> Cortex Code proposes fixes -> test them on a cost/quality frontier.
const PAGES = [
  { id: 'how', label: 'How it works', icon: BookOpen, el: HowItWorks },
  { sec: 'The loop' },
  { id: 'personas', n: 1, label: 'Personas', icon: Users, el: Personas },
  { id: 'simulate', n: 2, label: 'Simulate', icon: FlaskConical, el: Overview },
  { id: 'ontology', n: 3, label: 'Ontology', icon: Network, el: Ontology },
  { id: 'judges', n: 4, label: 'Judges', icon: Gavel, el: Judges },
  { id: 'production', n: 5, label: 'Production', icon: Radar, el: Production },
  { id: 'review', n: 6, label: 'Configure Evaluation', icon: ClipboardCheck, el: Review, badge: 'review' },
  { id: 'heatmap', n: 7, label: 'Evaluation Results', icon: Grid3x3, el: Heatmap },
  { id: 'improve', n: 8, label: 'Improve', icon: WandSparkles, el: Improve },
  { id: 'lab', n: 9, label: 'Experiments', icon: ChartScatter, el: Lab },
  { sec: 'Tools' },
  { id: 'traces', label: 'Traces', icon: ScrollText, el: Traces },
]
// old links keep working
const MOVED = { 'review-metrics': 'review', overview: 'simulate', suggestions: 'review', calibration: 'judges', context: 'personas', coverage: 'heatmap', monitor: 'production',
  experiments: 'lab', ask: 'how' }

function AgentSwitcher({ onChange }) {
  const ag = useApi('/agents')
  const inst = useApi('/install')
  const [adding, setAdding] = useState(false)
  const [settings, setSettings] = useState(false)
  const [open, setOpen] = useState(false)
  const list = ag.data?.agents || []
  const cur = getAgent() || ag.data?.default || ''
  const none = ag.data && !list.length          // fresh install: nothing onboarded yet
  const added = (id) => { ag.reload(); setAgent(id); setAdding(false); onChange() }
  const meta = list.find((a) => a.AGENT_ID === cur) || { AGENT_ID: cur }
  const nameOf = (a) => a.DISPLAY_NAME || String(a.AGENT_ID || '').split('.').pop()
  const pathOf = (a) => String(a.AGENT_ID || '').split('.').slice(0, -1).join('.')
  useEffect(() => {
    if (!open) return undefined
    const close = (e) => { if (!e.target.closest?.('.ag-pick')) setOpen(false) }
    const esc = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', close); document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', esc) }
  }, [open])
  return (
    <div style={{ padding: '6px 8px 14px' }}>
      <div className="nav-sec" style={{ padding: 0 }}>Agent</div>
      {inst.data && <div className="small muted" title="The flywheel schema this app serves" style={{ fontSize: 11, margin: '0 0 4px' }}>{inst.data.db}.{inst.data.schema}</div>}
      <div className="row ag-row">
        <div className="ag-pick">
          <button className="ag-btn" onClick={() => setOpen(!open)} aria-haspopup="listbox" aria-expanded={open} title={cur}>
            <span className="ag-txt"><span className="ag-name">{nameOf(meta)}</span><span className="ag-path">{pathOf(meta)}</span></span>
            <ChevronsUpDown size={14} />
          </button>
          {open && <div className="ag-menu" role="listbox">
            {list.map((a) => (
              <button key={a.AGENT_ID} role="option" aria-selected={a.AGENT_ID === cur} className={`ag-opt ${a.AGENT_ID === cur ? 'on' : ''}`}
                onClick={() => { setOpen(false); if (a.AGENT_ID !== cur) { setAgent(a.AGENT_ID); onChange() } }}>
                <span className="ag-txt"><span className="ag-name">{nameOf(a)}</span>
                  <span className="ag-path">{pathOf(a)}{a.PROD_ALIAS ? ` · production ${a.PROD_ALIAS}` : ''}</span></span>
                {a.AGENT_ID === cur && <Check size={14} />}
              </button>))}
            <button className="ag-opt ag-add" onClick={() => { setOpen(false); setAdding(true) }}>+ Add an agent…</button>
          </div>}
        </div>
        <button className="ag-gear" title="Agent settings: versions, tools, flywheel settings" onClick={() => setSettings(true)}><Settings size={15} /></button>
      </div>
      {(adding || none) && <Drawer onClose={() => (none ? null : setAdding(false))}><AddAgent first={none} onDone={added} /></Drawer>}
      {settings && <Drawer onClose={() => setSettings(false)}><AgentSetup key={cur} /></Drawer>}
    </div>
  )
}

// Tell open tabs when a new build is deployed (the built index.html names hashed bundles, so a changed name = new
// build). Never reload on its own: that would drop open drawers, selections and filters in the middle of a demo.
const bundleOf = (html) => (html.match(/assets\/index-[^"']+\.js/) || [])[0]
function useLiveBuild() {
  const [fresh, setFresh] = useState(false)
  useEffect(() => {
    if (import.meta.env.DEV) return undefined
    const mine = bundleOf(document.documentElement.innerHTML)
    if (!mine) return undefined
    const t = setInterval(() => {
      fetch('/', { cache: 'no-store' }).then((r) => r.text()).then((h) => { const b = bundleOf(h); if (b && b !== mine) { setFresh(true); clearInterval(t) } }).catch(() => {})
    }, 15000)
    return () => clearInterval(t)
  }, [])
  return fresh
}

const SCOPE_LABEL = { all: 'all traces', eval: 'evaluation runs only', eval_set: 'eval-set runs only' }   // 'eval' still accepted by the API

// Which traces every step and page reads (settings trace_scope / trace_since, applied in V_EVENTS)
function ScopePicker({ scope, onChange }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const cur = scope?.scope || 'all'
  const set = async (s) => {
    if (s === cur || busy) return
    setBusy(true); setErr(null)
    try { await api('/scope', { method: 'POST', body: { scope: s, since: scope?.since || null } }); onChange() }
    catch (e) { setErr(String(e.message || e)) } finally { setBusy(false) }
  }
  return (
    <div style={{ padding: '0 8px 12px' }}>
      <div className="nav-sec" style={{ padding: 0 }}>Traces analysed</div>
      <div className="seg side-seg" style={{ marginTop: 6 }} title="Eval set only: analyse just the runs that answered your eval-set questions; production traces are left out of every step and page">
        {[['all', 'Production + evals'], ['eval_set', 'Eval set only']].map(([k, l]) => (
          <button key={k} className={cur === k ? 'on' : ''} disabled={busy} onClick={() => set(k)}>{l}</button>))}
      </div>
      {err && <div className="small bad-text">{err}</div>}
    </div>)
}

export default function App() {
  const newBuild = useLiveBuild()
  const [page, setPage] = useState(() => { const h = window.location.hash.slice(1); return MOVED[h] || h || 'how' })
  const [epoch, setEpoch] = useState(0)
  const ov = useApi('/overview', [epoch])
  const inst = useApi('/install')
  const agents = useApi('/agents', [epoch])
  const rq = useApi('/review-queue', [epoch, page])
  const go = (id) => { setPage(id); window.location.hash = id; window.scrollTo(0, 0) }
  useEffect(() => {
    const onHash = () => { const h = window.location.hash.slice(1); setPage(MOVED[h] || h || 'how'); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])
  const P = PAGES.find((p) => p.id === page) || PAGES[0]
  const Page = P.el
  const badges = { review: (rq.data?.candidates?.length || 0) + (rq.data?.to_review?.length || 0) }
  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">
          <div className="brand-mark"><Activity size={18} /></div>
          <div>
            <div className="brand-name">Agent Flywheel</div>
            <div className="brand-sub">Evaluate and improve Cortex Agents</div>
          </div>
        </div>
        <AgentSwitcher onChange={() => setEpoch((e) => e + 1)} />
        <div style={{ padding: '0 8px 12px' }}>
          <div className="nav-sec" style={{ padding: 0 }}>Agent versions</div>
          <div className="seg side-seg" style={{ marginTop: 6 }}>
            <button className={getVersions() === 'prod' ? 'on' : ''} onClick={() => { setVersions('prod'); setEpoch((e) => e + 1) }}>
              Production{ov.data?.agent?.PROD_ALIAS ? ` (${ov.data.agent.PROD_ALIAS.replace(/_.*/, '')})` : ''}</button>
            <button className={getVersions() === 'all' ? 'on' : ''} onClick={() => { setVersions('all'); setEpoch((e) => e + 1) }}>All versions</button>
          </div>
        </div>
        <ScopePicker scope={ov.data?.scope} onChange={() => setEpoch((e) => e + 1)} />
        {PAGES.map((p, i) => p.sec ? <div key={i} className="nav-sec">{p.sec}</div> : (
          <button key={p.id} className={`nav ${page === p.id ? 'on' : ''}`} onClick={() => go(p.id)}>
            <p.icon size={16} /> {p.n ? <span className="nav-n">{p.n}</span> : null}{p.label}
            {p.badge && badges[p.badge] > 0 && <span className="badge">{badges[p.badge]}</span>}
          </button>
        ))}
        <div className="side-foot">
          Built on Snowflake, from your agent's own traces and evaluations.
        </div>
      </aside>
      {newBuild && <div className="build-banner">A new version of the app is available.
        <button className="btn sm primary" onClick={() => window.location.reload()}>Reload</button></div>}
      <main className="main">{inst.data?.redacted && (
        <div className="scope-banner small"><b>Question and answer text is hidden from this app.</b> Role {inst.data.role} can read
          the traces but not their content, so pages that list questions stay empty. As ACCOUNTADMIN run{' '}
          <code>GRANT READ UNREDACTED AI OBSERVABILITY EVENTS TABLE ON ACCOUNT TO ROLE {inst.data.role}</code>, then reload.</div>)}
        {ov.data?.scope && ov.data.scope.scope !== 'all' && (
        <div className="scope-banner small">Analysing <b>{SCOPE_LABEL[ov.data.scope.scope]}</b>{ov.data.scope.since ? ` since ${String(ov.data.scope.since).slice(0, 10)}` : ''}:
          production traces are excluded, and pages that normally show production show these runs instead.</div>)}{agents.data && !agents.data.agents?.length
        ? <div className="card" style={{ maxWidth: 640 }}><h3>Welcome to Agent Flywheel</h3><p className="small">Add a Cortex Agent to start: the panel on the right checks what this account allows and sets everything up.</p></div>
        : <Page key={`${page}-${epoch}`} go={go} overview={ov} />}</main>
    </div>
  )
}
