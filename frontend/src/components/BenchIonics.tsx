import { useState } from 'react'

const card = 'rounded-lg border border-slate-700 bg-slate-800/50 p-4'
const pct = (x?: number) => x == null ? '—' : (100*x).toFixed(2) + '%'
const names: Record<string, string> = {
  composition: '化学式', temperature: '测温', conductivity: '电导率',
  measured: '实测', extrapolated: '外推', fitted: '拟合', interpolated: '插值',
  reported_unspecified: '性质未注明', excluded: '误收排除项', duplicate: '重复',
  review: '待核', invalid: '格式异常', auxiliary: '辅助', 'same unit, distinct documented sample': '同一单位的不同试样',
}
const label = (name: string) => names[name] || name

export function IonicMetrics({ s }: { s: any }) {
  return <section className={card}>
    <p className={s.official ? 'text-teal-300' : 'text-amber-300'}>
      {s.official ? '完整评测' : '暂定结果，存在待核或失败项'} · {s.scored_papers}/{s.papers} 篇 · {s.raw_count} 条 GT · {s.gold_count} 个核心单位
    </p>
    <div className="my-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
      {[['Macro-F1', pct(s.macro_f1)], ['Micro-F1', pct(s.f1)], ['Precision', pct(s.precision)], ['Recall', pct(s.recall)],
        ['核心全命中率', pct(s.full_hit_rate)], ['论文完全正确率', pct(s.exact_accuracy)],
        ['TP / FP / FN', [s.tp,s.fp,s.fn].join(' / ')], ['空题正确处理', s.empty_correct+' / '+s.empty_papers]]
        .map(([k,v]) => <div key={k}><p className="text-sm text-slate-400">{k}</p><b className="font-mono text-xl">{v}</b></div>)}
    </div>
    <p className="text-xs leading-relaxed text-slate-400">有核心答案的 {s.positive_papers} 篇按论文等权计算 Macro-F1，合并计数计算 Micro-F1。核心全命中要求无漏提，完全正确还要求无误报，两者均要求运行成功且无待核项。空题单列，额外输出 {s.empty_fp} 条计入空题误报。待核 {s.unresolved} 条，提取失败 {s.inference_failed_papers} 篇。</p>
    <div className="mt-4 grid gap-4 text-sm xl:grid-cols-3">
      <div><h4 className="mb-2 font-medium">字段 · P / R / F1</h4>
        {Object.entries(s.fields).map(([k,v]: [string, any]) => <p key={k} className="flex justify-between gap-3 py-1"><span>{label(k)}</span><span className="font-mono">{[v.precision,v.recall,v.f1].map(pct).join(' / ')}</span></p>)}</div>
      {(['sources','bases'] as const).map(group => <div key={group}>
        <h4 className="mb-2 font-medium">{group === 'sources' ? '证据来源' : '结果性质'} · 召回率</h4>
        {Object.entries(s[group]).map(([k,v]: [string, any]) => <div key={k} className="mb-2">
          <p className="flex justify-between"><span>{label(k)}</span><span>{v.hit}/{v.total} · {pct(v.recall)}</span></p>
          <div className="mt-1 h-1 rounded bg-slate-700"><div className="h-1 rounded bg-teal-400" style={{width:pct(v.recall)}} /></div>
        </div>)}</div>)}
    </div>
  </section>
}

function Sample({ row }: {row: any}) {
  if (!row) return <span className="text-slate-500">—</span>
  return <div className="break-words">
    <div className="font-mono text-slate-100">{String(row.composition ?? '—')}</div>
    <div>{String(row.temperature ?? '—')} · {String(row.conductivity ?? '—')}</div>
    <div className="text-xs text-slate-400">{String(row.sample_condition || '')}</div>
    <details><summary className="cursor-pointer text-xs text-teal-300">来源与字段</summary>
      <pre className="whitespace-pre-wrap break-all text-xs">{JSON.stringify(row,null,2)}</pre>
    </details>
  </div>
}

export function IonicRows({ paper, result }: {paper: any; result?: any}) {
  const [errorsOnly, setErrorsOnly] = useState(false)
  const targets = new Map<string, any>(paper.targets.map((t: any) => [t.target_id,t]))
  const lines: { ids: string[]; index: number; result: string; wrong: string[] }[] = result?.score ? [
    ...result.score.alignment,
    ...result.score.ignored.map((r: any) => ({...r, result:r.reason, ids:[], wrong:[]})),
  ] : paper.targets.map((t:any) => ({ids:[t.target_id], wrong:[], result:t.source_type}))
  const visible = lines.filter(r => !errorsOnly || !['TP','auxiliary','same unit, distinct documented sample'].includes(r.result))
  return <div className="mt-2">
    {paper.empty_reason && <p className="my-2 text-amber-200">无核心 GT · {paper.empty_reason}</p>}
    {result?.score && <label className="text-sm text-slate-300"><input type="checkbox" checked={errorsOnly} onChange={e=>setErrorsOnly(e.target.checked)} /> 仅看差异与待核 · {visible.length} 行</label>}
    {!!visible.length && <div className="mt-2 max-h-[32rem] overflow-auto rounded border border-slate-700">
      <table className="w-full table-fixed text-left text-sm"><thead className="sticky top-0 bg-slate-800"><tr>
        <th className="p-2">GT · ℃ 或 RT · S/cm</th>{result && <th className="p-2">Agent 原始输出</th>}<th className="w-36 p-2">{result ? '判断' : '值来源'}</th>
      </tr></thead><tbody>{visible.map((line,i) => <tr key={i} className="border-t border-slate-700 align-top">
        <td className="p-2">{line.ids.map((id:string) => {
          const t = targets.get(id)
          return t && <div key={id} className="mb-2"><small className="text-slate-400">{id}</small><Sample row={t.measurement} />
            {t.lower !== t.upper && <small className="text-slate-400">区间 {t.lower} – {t.upper}</small>}</div>
        })}</td>
        {result && <td className="p-2"><Sample row={result.prediction.measurements[line.index]} /></td>}
        <td className={'p-2 '+(!result || line.result === 'TP' ? 'text-teal-300' : 'text-amber-300')}>
          {label(line.result)}<br/>{line.wrong.map(label).join('、')}</td>
      </tr>)}</tbody></table></div>}
    <details className="mt-2"><summary className="cursor-pointer text-xs text-slate-400">辅助与排除依据 · {paper.noncore.length} 条</summary>
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(paper.noncore,null,2)}</pre></details>
  </div>
}

export function IonicOverview({definitions, results}: {definitions:any[]; results:any[]}) {
  const [open, setOpen] = useState<string[]>([])
  return <section className={card}><h3 className="mb-3 font-medium">实验记录对照 · GT 与 Agent</h3>
    {results.map(r => {
      const paper = definitions.find(c => c.case_id === r.case_id)
      return paper && <details key={r.case_id} onToggle={event => {
        const expanded = event.currentTarget.open
        setOpen(previous => expanded ? [...previous,r.case_id] : previous.filter(id => id !== r.case_id))
      }} className="border-t border-slate-700 py-2">
        <summary className="cursor-pointer text-sm text-teal-200">{r.case_id} · {paper.title} · {r.score?.gold_count ?? '—'} 个单位</summary>
        {open.includes(r.case_id) && <IonicRows paper={paper} result={r}/>}
      </details>
    })}
  </section>
}
