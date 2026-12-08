import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { num } from '../api'

// Result set returned by a SQL step (Snowflake jsonv2: column metadata + rows of strings).
export function ResultTable({ t, maxRows = 25 }) {
  const [all, setAll] = useState(false)
  if (!t) return null
  const numeric = t.columns.map((c) => ['fixed', 'real', 'number', 'float'].includes(String(c.type).toLowerCase()))
  const rows = all ? t.rows : t.rows.slice(0, maxRows)
  const fmt = (v, i) => (v == null ? <span className="muted">null</span> : numeric[i] && v !== '' && !Number.isNaN(Number(v)) ? num(Number(v)) : String(v))
  return (
    <div className="rtable">
      <div className="small muted" style={{ marginBottom: 4 }}>{num(t.num_rows)} row{t.num_rows === 1 ? '' : 's'} · {t.columns.length} columns</div>
      <div className="rtable-scroll">
        <table className="t plain small">
          <thead><tr>{t.columns.map((c) => <th key={c.name} style={{ textAlign: numeric[t.columns.indexOf(c)] ? 'right' : 'left' }}>{c.name}</th>)}</tr></thead>
          <tbody>{rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} title={v == null ? '' : String(v)} style={{ textAlign: numeric[j] ? 'right' : 'left' }}>{fmt(v, j)}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {t.rows.length > maxRows && <button className="btn" style={{ marginTop: 6 }} onClick={() => setAll(!all)}>{all ? 'Show fewer rows' : `Show all ${t.rows.length} rows`}</button>}
      {t.truncated && <div className="small muted">First {t.rows.length} rows of {num(t.num_rows)} shown.</div>}
    </div>
  )
}

// Vega-Lite spec returned by data_to_chart; vega-embed is loaded on demand so it stays out of the main bundle.
export function VegaChart({ spec }) {
  const el = useRef(null)
  const [err, setErr] = useState(null)
  useEffect(() => {
    let view
    let cancelled = false
    import('vega-embed').then(({ default: embed }) => {
      if (cancelled || !el.current) return
      const s = { ...spec, width: 'container', autosize: { type: 'fit', contains: 'padding' } }
      return embed(el.current, s, { actions: { export: true, source: false, compiled: false, editor: false }, renderer: 'svg' })
        .then((r) => { view = r.view })
    }).catch((e) => setErr(String(e)))
    return () => { cancelled = true; if (view) view.finalize() }
  }, [spec])
  if (err) return <div className="small" style={{ color: 'var(--coral)' }}>Chart failed to render: {err}</div>
  return <div ref={el} className="vchart" />
}

// Agent answers embed structured blocks inline: [table]{"columns":[...],"data":[[...]]}[/table] and
// [chart]{vega-lite spec}[/chart]. Split them out and render each as a real table / chart between markdown runs.
const BLOCK = /\[(table|chart)\]([\s\S]*?)\[\/\1\]/g

function parseBlock(kind, body) {
  try {
    // body may be wrapped in a ```json fence
    const raw = body.trim().replace(/^```[a-zA-Z]*\s*/, '').replace(/\s*```$/, '').trim()
    let v = JSON.parse(raw)
    if (typeof v === 'string') v = JSON.parse(v)
    if (kind === 'chart') return v && typeof v === 'object' ? { kind, spec: v } : null
    const cols = v.columns || v.headers || (v.resultSetMetaData?.rowType || []).map((c) => c.name)
    const rows = v.data || v.rows || []
    if (!cols?.length) return null
    const columns = cols.map((c) => (typeof c === 'string' ? { name: c } : { name: c.name, type: c.type }))
    // infer numeric columns when types are absent
    columns.forEach((c, i) => {
      if (!c.type) c.type = rows.length && rows.every((r) => r[i] == null || r[i] === '' || !Number.isNaN(Number(r[i]))) ? 'fixed' : 'text'
    })
    return { kind, table: { columns, rows: rows.map((r) => (Array.isArray(r) ? r : columns.map((c) => r[c.name]))), num_rows: rows.length } }
  } catch {
    return null
  }
}

export function AnswerView({ text }) {
  const parts = []
  let last = 0
  for (const m of (text || '').matchAll(BLOCK)) {
    if (m.index > last) parts.push({ kind: 'md', text: text.slice(last, m.index) })
    parts.push(parseBlock(m[1], m[2]) || { kind: 'md', text: m[2].trim().startsWith('```') ? m[2].trim() : '```\n' + m[2].trim() + '\n```' })
    last = m.index + m[0].length
  }
  if (last < (text || '').length) parts.push({ kind: 'md', text: text.slice(last) })
  if (!parts.length) return <span className="muted">(no answer)</span>
  return parts.map((p, i) => p.kind === 'md' ? <ReactMarkdown key={i} remarkPlugins={[remarkGfm]}>{p.text}</ReactMarkdown>
    : p.kind === 'table' ? <div key={i} style={{ margin: '8px 0', whiteSpace: 'normal' }}><ResultTable t={p.table} maxRows={15} /></div>
      : <VegaChart key={i} spec={p.spec} />)
}
