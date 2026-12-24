import { useState } from 'react'
import type { BenchRow } from '../api/benchmarks'
import CostSummary from './CostSummary'

const panel = 'rounded-lg border border-slate-700 bg-slate-800/50 p-4'
const button = 'rounded bg-teal-700 px-3 py-2 text-sm hover:bg-teal-600 disabled:opacity-40 disabled:cursor-not-allowed'
const isActive = (row: BenchRow) => ['QUEUED', 'RUNNING', 'EVALUATING'].includes(row.state)
const stageName = (stage: string) => stage === 'initial' ? '初提取' : stage === 'final' ? '最终' : stage.startsWith('post:') ? `后处理 ${stage.slice(5)}` : stage
export const inferLabel = (row: BenchRow) => row.display_label || `${row.space_snapshot?.definition?.version != null ? `Space v${row.space_snapshot.definition.version}` : '提取运行'} · ${row.id.slice(0, 8)}`
const dateLabel = (value?: string) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'

function Raw({ title, value }: { title: string; value: unknown }) {
  return <details className="my-2 rounded border border-slate-700 p-3">
    <summary className="cursor-pointer text-sm text-slate-300">{title}</summary>
    <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-300">{JSON.stringify(value, null, 2)}</pre>
  </details>
}

function RunDetail({ run, definitions, busy, readOnly, onCancel, onRetry }: {
  run: BenchRow; definitions: any[]; busy: boolean; readOnly: boolean
  onCancel: (id: string) => void; onRetry: (id: string) => void
}) {
  const [caseId, setCaseId] = useState(definitions[0]?.case_id || '')
  const [attemptId, setAttemptId] = useState('')
  const attempts = (run.cases || []).filter((c: any) => c.case_id === caseId).sort((a: any, b: any) => b.attempt_no - a.attempt_no)
  const attempt = attempts.find((c: any) => c.id === attemptId) || attempts[0]
  const definition = definitions.find(c => c.case_id === caseId)
  return <section className={`${panel} space-y-4 border-teal-700`} aria-label="当前选中的推理运行">
    <header className="space-y-2 border-b border-slate-700 pb-4">
      <p className="text-sm text-teal-300">当前选中的运行详情 · 以下费用、论文及阶段快照均属于此运行</p>
      <h2 className="text-lg font-medium">{inferLabel(run)}</h2>
      <p className="break-all font-mono text-xs text-slate-400">运行 ID：{run.id}</p>
      <p className="text-sm">{run.agent.model} · {run.state} · 已完成 {run.completed_cases ?? 0}/{definitions.length} 篇 · 提取 Space v{run.space_snapshot?.definition?.version ?? '未知'}</p>
      <p className="text-xs text-slate-400">创建：{dateLabel(run.created_at)} · {run.agent.mode === 'initial_only' ? '只跑初提取' : '初提取＋后处理'}。切换查看仅加载已有记录，不会启动新任务。</p>
      <div className="flex flex-wrap gap-3">
        {isActive(run) && <button className={`${button} !bg-red-900 hover:!bg-red-800`} disabled={busy || readOnly} onClick={() => onCancel(run.id)}>停止此运行（{run.id.slice(0, 8)}）</button>}
        {['PARTIAL', 'FAILED', 'INTERRUPTED', 'CANCELLED'].includes(run.state) && <button className={button} disabled={busy || readOnly} onClick={() => onRetry(run.id)}>仅重试此运行未完成的题目</button>}
      </div>
    </header>
    <CostSummary benchRunId={run.id} />
    <Raw title="此运行的配置与冻结的 Agent 版本" value={{ ...run, cases: undefined }} />
    <div>
      <h3 className="font-medium">此运行的论文列表</h3>
      <p className="my-2 text-xs text-slate-400">每次只查看一篇论文；表中状态取此运行内的最近一次尝试。历史尝试可在下方切换，不与其他运行混合。</p>
      <div className="max-h-72 overflow-auto rounded border border-slate-700">
        <table className="w-full text-left text-sm"><thead className="sticky top-0 bg-slate-900 text-slate-400"><tr><th className="p-2">论文</th><th className="p-2">状态</th><th className="p-2">已保存阶段</th></tr></thead>
          <tbody>{definitions.map(c => {
            const latest = (run.cases || []).filter((a: any) => a.case_id === c.case_id).sort((a: any, b: any) => b.attempt_no - a.attempt_no)[0]
            return <tr key={c.case_id} className={`border-t border-slate-700 align-top ${caseId === c.case_id ? 'bg-teal-950/60' : ''}`}>
              <td className="p-2"><button aria-pressed={caseId === c.case_id} className="text-left text-teal-300 underline" onClick={() => { setCaseId(c.case_id); setAttemptId('') }}>{c.case_id} · {c.title}</button></td>
              <td className="whitespace-nowrap p-2">{latest?.state || '尚无运行记录'}</td>
              <td className="p-2 text-xs text-slate-400">{latest?.snapshots?.map((s: any) => stageName(s.stage)).join(' → ') || '暂无快照'}</td>
            </tr>
          })}</tbody></table>
      </div>
    </div>
    <section aria-label="选中论文的阶段结果" className="space-y-3 rounded border border-slate-600 p-4">
      <h3 className="font-medium">{caseId} · {definition?.title}</h3>
      {attempt ? <>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span>第 {attempt.attempt_no} 次尝试 · {attempt.state}</span>
          {attempts.length > 1 && <select aria-label="论文历史尝试" className="rounded border border-slate-600 bg-slate-900 p-2" value={attempt.id} onChange={e => setAttemptId(e.target.value)}>{attempts.map((a: any) => <option key={a.id} value={a.id}>第 {a.attempt_no} 次 · {a.state}</option>)}</select>}
          {attempt.project_id && <a className="text-teal-300 underline" href={`?page=traces&project_id=${attempt.project_id}`} target="_blank" rel="noreferrer">查看此篇此次尝试的 Trace</a>}
        </div>
        {attempt.error && <p className="text-sm text-red-300">{attempt.error}</p>}
        {!attempt.snapshots?.length && <p className="text-sm text-slate-400">尚未保存阶段结果。</p>}
        {attempt.snapshots?.map((s: any, i: number) => <Raw key={`${attempt.id}:${s.stage}:${i}`} title={`${stageName(s.stage)} · ${(s.data.measurements ?? s.data.templates).length} 条 ${s.data.measurements ? "measurements" : "templates"}`} value={s.data} />)}
      </> : <p className="text-sm text-slate-400">此运行中该篇尚无尝试记录；不会用其他运行的结果补入。</p>}
    </section>
  </section>
}

export default function BenchInferencePanel({ runs, selected, definitions, busy, readOnly, onSelect, onCancel, onRetry }: {
  runs: BenchRow[]; selected?: BenchRow; definitions: any[]; busy: boolean; readOnly: boolean
  onSelect: (id: string) => void; onCancel: (id: string) => void; onRetry: (id: string) => void
}) {
  return <div className="space-y-5">
    <section className={panel} aria-label="推理运行列表">
      <h2 className="mb-2 font-medium">推理运行记录</h2>
      <p className="mb-3 text-xs text-slate-400">每行是一次独立运行。点击“查看详情”切换下方详情；只读查看，不会调用模型。</p>
      {!runs.length ? <p className="text-sm text-slate-400">当前版本尚无推理运行。</p> : <div className="overflow-auto"><table className="w-full text-left text-sm">
        <thead className="text-slate-400"><tr>{['运行／提取版本', '模型', '状态', '完成篇数', '创建时间', '查看'].map(t => <th key={t} className="p-2">{t}</th>)}</tr></thead>
        <tbody>{runs.map(r => <tr key={r.id} className={`border-t border-slate-700 align-top ${selected?.id === r.id ? 'bg-teal-950/60' : ''}`}>
          <td className="p-2"><p>{inferLabel(r)}</p><p className="mt-1 text-xs text-slate-400">ID：{r.id.slice(0, 8)}{r.display_version_id && r.version_id !== r.display_version_id ? ' · 保留原始提取题集版本' : ''}{r.archived ? ' · 已归档' : ''}</p></td>
          <td className="p-2">{r.agent.model}</td><td className="p-2">{r.state}</td><td className="p-2">{r.completed_cases ?? 0}/{definitions.length}</td><td className="whitespace-nowrap p-2">{dateLabel(r.created_at)}</td>
          <td className="p-2"><button className={button} aria-pressed={selected?.id === r.id} disabled={busy} onClick={() => onSelect(r.id)}>{selected?.id === r.id ? '已选中' : '查看详情'}</button></td>
        </tr>)}</tbody>
      </table></div>}
    </section>
    {selected ? <RunDetail key={selected.id} run={selected} definitions={definitions} busy={busy} readOnly={readOnly || !!selected.archived} onCancel={onCancel} onRetry={onRetry} /> : <p className={`${panel} text-sm text-slate-400`}>请从运行列表选择一条记录，查看其费用和逐篇结果。</p>}
  </div>
}
