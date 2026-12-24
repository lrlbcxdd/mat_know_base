import { useEffect, useState } from 'react'
import client from '../api/client'

export const money = (value: string | null | undefined) => value == null ? '未知' : `¥${Number(value).toFixed(6)}`
export const costRange = (min: string | null | undefined, max: string | null | undefined) => min == null || max == null ? '未知' : min === max || Number(min) === Number(max) ? money(max) : `${money(min)} ～ ${money(max)}`

export function CostMetrics({ data }: { data: any }) {
  const s = data.summary
  return <>
    <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
      <div><p className="text-xs text-slate-400">已记录用量对应的估算费用</p><p className="mt-1 font-mono text-lg">{costRange(s.cost_min, s.cost_max)}</p></div>
      <div><p className="text-xs text-slate-400">请求／历史事件 · 有用量</p><p className="mt-1 text-lg">{s.requests} · {s.known_usage}</p></div>
      <div><p className="text-xs text-slate-400">输入 · 缓存输入</p><p className="mt-1 font-mono">{s.input_tokens.toLocaleString()} · {s.cached_input_tokens.toLocaleString()}</p></div>
      <div><p className="text-xs text-slate-400">输出 tokens</p><p className="mt-1 font-mono">{s.output_tokens.toLocaleString()}</p></div>
    </div>
    {!!(s.missing_usage || s.unpriced_model || s.cache_not_reported || s.unrecorded_requests || s.recording_errors_this_process) && <p className="mt-3 text-sm text-amber-300">统计尚不完整：{s.missing_usage} 条缺少有效用量，{s.unpriced_model} 条模型未配置价格，{s.cache_not_reported} 条未明确报告缓存量{s.unrecorded_requests ? `，另有 ${s.unrecorded_requests} 次评分调用尚无记录` : ''}。未知费用没有按零计入；区间只覆盖已有有效用量。</p>}
    {s.requests === 0 && <p className="mt-3 text-sm text-slate-400">当前筛选没有记录；不能据此推断历史调用免费。</p>}
    {data.evaluation && <p className="mt-2 text-xs text-slate-400">本次评分 API 调用：{data.evaluation.api_calls ?? '尚未汇总'}；复用已有结果：{data.evaluation.cached_cases ?? 0}。结果复用不产生新的模型费用。</p>}
  </>
}

export default function CostSummary({ evalRunId, benchRunId, projectId }: { evalRunId?: string; benchRunId?: string; projectId?: string }) {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let cancelled = false
    const load = () => client.get('/costs', { params: { eval_run_id: evalRunId, bench_run_id: benchRunId, project_id: projectId, limit: 1 } })
      .then(r => { if (!cancelled) { setData(r.data); setError('') } })
      .catch(() => { if (!cancelled) setError('成本统计暂不可用，请刷新重试。') })
    setData(null); void load()
    const timer = setInterval(() => void load(), 15000)
    return () => { cancelled = true; clearInterval(timer) }
  }, [evalRunId, benchRunId, projectId, refresh])
  const params = new URLSearchParams({ page: 'costs' })
  if (evalRunId) params.set('eval_run_id', evalRunId)
  if (benchRunId) params.set('bench_run_id', benchRunId)
  if (projectId) params.set('project_id', projectId)
  return <section className="rounded-lg border border-slate-700 bg-slate-800/50 p-4" aria-label="本次模型成本">
    <div className="mb-3 flex items-center gap-4"><h2 className="font-medium">模型成本估算</h2><button className="text-xs text-teal-300 underline" onClick={() => setRefresh(v => v + 1)}>刷新费用</button><a className="text-xs text-teal-300 underline" href={`/?${params}`}>查看调用明细</a></div>
    {error ? <p className="text-amber-300">{error}</p> : data ? <CostMetrics data={data} /> : <p className="text-sm text-slate-400">读取用量记录…</p>}
    <p className="mt-3 text-xs text-slate-400">人民币估算，非服务商账单；输入 ¥2、缓存输入 ¥0.04、输出 ¥8／百万 tokens。图片与文本同价。</p>
  </section>
}
