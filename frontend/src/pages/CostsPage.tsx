import { useEffect, useState } from 'react'
import client from '../api/client'
import { CostMetrics, costRange } from '../components/CostSummary'

const input = 'rounded border border-slate-600 bg-slate-900 p-2 text-sm'
const status: Record<string, string> = { known: '用量完整', missing_usage: '用量未知', cache_not_reported: '缓存量未报告', unpriced_model: '模型未定价' }

export default function CostsPage() {
  const query = new URLSearchParams(location.search)
  const [projectId, setProjectId] = useState(query.get('project_id') || '')
  const [benchId, setBenchId] = useState(query.get('bench_run_id') || '')
  const [evalId, setEvalId] = useState(query.get('eval_run_id') || '')
  const [scope, setScope] = useState('')
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState('')
  const [offset, setOffset] = useState(0)
  const [filters, setFilters] = useState({ project_id: projectId, bench_run_id: benchId, eval_run_id: evalId, scope: '' })
  useEffect(() => {
    let ignore = false
    const params = Object.fromEntries(Object.entries(filters).filter(([, v]) => v))
    void client.get('/costs', { params: { ...params, offset, limit: 100 } }).then(r => { if (!ignore) { setData(r.data); setError('') } })
      .catch(() => { if (!ignore) setError('无法读取成本记录；请检查筛选 ID 或服务状态。') })
    return () => { ignore = true }
  }, [filters, offset])
  const apply = () => { setOffset(0); setFilters({ project_id: projectId.trim(), bench_run_id: benchId.trim(), eval_run_id: evalId.trim(), scope }) }
  return <div className="space-y-5 p-6">
    <h1 className="text-xl font-semibold">模型成本统计</h1>
    <p className="text-sm text-slate-400">覆盖普通 Agent、Bench 初提／后处理、Judge 和视觉调用。按实际返回的 tokens 与给定单价估算，包含有用量的失败请求；费用不等于服务商账单。历史日志不完整时只能展示已知部分。</p>
    <div className="flex flex-wrap gap-3">
      <select className={input} aria-label="成本范围" value={scope} onChange={e => setScope(e.target.value)}><option value="">全部</option><option value="bench">Bench</option><option value="ordinary">普通提取与其他 Agent</option></select>
      <input className={input} aria-label="成本 Project ID" placeholder="Project ID（可选）" value={projectId} onChange={e => setProjectId(e.target.value)} />
      <input className={input} aria-label="成本 Infer Run ID" placeholder="Infer Run ID（可选）" value={benchId} onChange={e => setBenchId(e.target.value)} />
      <input className={input} aria-label="成本 Eval Run ID" placeholder="Eval Run ID（可选）" value={evalId} onChange={e => setEvalId(e.target.value)} />
      <button className="rounded bg-teal-700 px-3 py-2 text-sm" onClick={apply}>筛选／刷新</button>
    </div>
    {error && <p role="alert" className="text-amber-300">{error}</p>}
    {data && <>
      <section className="rounded border border-slate-700 p-4"><CostMetrics data={data} /></section>
      <details className="rounded border border-slate-700 p-3"><summary className="cursor-pointer">计价口径</summary><p className="mt-3 text-sm text-slate-400">文本／图片未缓存输入 ¥2.00、缓存输入 ¥0.04、输出（含思考及缓存输出）¥8.00／百万 tokens。缓存输入是输入的子集；思考若已包含在输出中不重复计算。缓存量缺失时显示上下限，其他模型无已知价格时不套用 DeepSeek 单价。历史用量按当前给定价格估算，可能不同于历史账单。价格版本：{data.pricing.version}。</p></details>
      <section><h2 className="mb-2 font-medium">按阶段汇总</h2><div className="flex flex-wrap gap-3">{data.groups.map((g: any) => <div key={g.stage} className="rounded border border-slate-700 p-3 text-sm"><p>{g.stage} · {g.requests} 条</p><p className="mt-1 font-mono text-teal-300">{costRange(g.cost_min, g.cost_max)}</p>{g.missing_usage > 0 && <p className="text-xs text-amber-300">{g.missing_usage} 条未知费用未计入</p>}</div>)}</div></section>
      <div className="overflow-auto"><table className="w-full text-left text-sm"><thead><tr>{['时间', '范围／阶段', '模型', '输入／缓存／输出', '估算人民币', '记录状态', '关联'].map(t => <th className="p-2" key={t}>{t}</th>)}</tr></thead><tbody>{data.items.map((r: any) => <tr key={r.id} className="border-t border-slate-700">
        <td className="whitespace-nowrap p-2">{new Date(r.started_at).toLocaleString('zh-CN')}</td><td className="p-2">{r.scope === 'bench' ? 'Bench' : '普通'}<br />{r.context.processor_name || r.context.stage || r.source}</td><td className="p-2">{r.model}</td>
        <td className="p-2 font-mono">{r.tokens ? `${r.tokens.input_tokens} / ${r.tokens.cache_known ? r.tokens.cached_input_tokens : '?'} / ${r.tokens.output_tokens}` : '未知'}</td><td className="whitespace-nowrap p-2 font-mono">{costRange(r.cost_min, r.cost_max)}</td><td className="p-2">{status[r.usage_status] || r.usage_status}<br /><span className="text-xs text-slate-400">{r.status}</span></td>
        <td className="max-w-64 break-all p-2 text-xs">{r.context.case_id}<br />{r.context.project_ids?.join(', ')}{r.context.trace_id && <a className="text-teal-300 underline" href={`/?page=traces&trace_id=${r.context.trace_id}`}>查看 Trace</a>}</td>
      </tr>)}</tbody></table></div>
      <div className="flex items-center gap-4 text-sm"><button disabled={offset === 0} className="text-teal-300 disabled:opacity-40" onClick={() => setOffset(v => Math.max(0, v - 100))}>上一页</button><span>{data.total ? offset + 1 : 0}–{Math.min(offset + 100, data.total)} / {data.total}</span><button disabled={offset + 100 >= data.total} className="text-teal-300 disabled:opacity-40" onClick={() => setOffset(v => v + 100)}>下一页</button></div>
    </>}
  </div>
}
