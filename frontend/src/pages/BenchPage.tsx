import { IonicRows, IonicOverview, IonicMetrics } from '../components/BenchIonics'
import { useEffect, useRef, useState } from 'react'
import client from '../api/client'
import { benchApi as api, type BenchRow } from '../api/benchmarks'
import BenchComparisonChart from '../components/BenchComparisonChart'
import CostSummary from '../components/CostSummary'
import BenchInferencePanel from '../components/BenchInferencePanel'
import BenchResultImportHelp, { downloadResultJson } from '../components/BenchResultImportHelp'

const button = 'rounded bg-teal-700 px-3 py-2 text-sm hover:bg-teal-600 disabled:opacity-40 disabled:cursor-not-allowed'
const input = 'min-w-0 max-w-full rounded border border-slate-600 bg-slate-900 p-2 text-sm'
const panel = 'rounded-lg border border-slate-700 bg-slate-800/50 p-4'
const active = (row?: BenchRow) => !!row && ['QUEUED', 'RUNNING', 'EVALUATING'].includes(row.state)
const json = (value: unknown) => JSON.stringify(value, null, 2)
const pct = (value: number | undefined) => value === undefined ? '—' : `${(100 * value).toFixed(2)}%`
const fieldText = (record: Record<string, unknown>, key: string) => !Object.prototype.hasOwnProperty.call(record, key) ? '（字段不存在）' : record[key] === '' ? '（空字符串）' : typeof record[key] === 'string' ? String(record[key]) : JSON.stringify(record[key])
const stageLabel = (stage?: string) => stage === 'initial' ? '初提取' : stage === 'final' ? '最终' : stage === 'external' ? '外部导入' : '阶段未标明'
const blank = { schema_version: '1', description: '', evaluation_only: false, cases: [] }

function Raw({ title, value, open = false }: { title: string; value: unknown; open?: boolean }) {
  return <details className="my-2 rounded border border-slate-700 p-3" open={open}><summary className="cursor-pointer text-sm text-slate-300">{title}</summary>
    <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap break-words text-xs text-slate-300">{json(value)}</pre></details>
}
function Metrics({ summary }: { summary: any }) {
  if (!summary) return null
  if (summary.scorer_version === "ionic_conductivity_v1") return <IonicMetrics s={summary}/>
  return <div className={panel}>
    <p className={`mb-3 text-sm ${summary.official ? 'text-teal-300' : 'text-amber-300'}`}>{summary.official ? '完整评测' : '暂定结果：仍有未完成或待复核的题目，不能作为正式总分'} · 已评分 {summary.scored_papers}/{summary.papers}</p>
    <div className="grid grid-cols-3 gap-3 xl:grid-cols-6">{[
      ['Precision', pct(summary.precision)], ['Recall', pct(summary.recall)], ['F1', pct(summary.f1)],
      ['核心全命中率', pct(summary.full_hit_rate)], ['论文完全正确率', pct(summary.exact_accuracy)],
      ['TP / FP / FN', `${summary.tp} / ${summary.fp} / ${summary.fn}`],
    ].map(([label, value]) => <div key={label}><p className="text-xs text-slate-400">{label}</p><p className="mt-1 font-mono text-lg">{value}</p></div>)}</div>
    <dl className="mt-4 space-y-2 border-t border-slate-700 pt-3 text-xs leading-relaxed text-slate-400">
      <div><dt className="inline font-medium text-slate-300">核心全命中率：</dt><dd className="inline">全部核心 GT 均命中且无未决项的论文数 ÷ Bench 论文总数。只要求不漏掉核心答案，允许存在额外错误提取（FN = 0）。</dd></div>
      <div><dt className="inline font-medium text-slate-300">论文完全正确率：</dt><dd className="inline">全部核心 GT 均命中、没有额外错误提取且无未决项的论文数 ÷ Bench 论文总数。同时要求不漏提、无误报（FN = 0 且 FP = 0）。</dd></div>
    </dl>
    <p className="mt-2 text-xs leading-relaxed text-slate-400">两项都按论文计数。GT 明确允许的辅助对象不算误报；同篇相同主链按既定规则去重。</p>
  </div>
}

export default function BenchPage() {
  const [tab, setTab] = useState<'data' | 'runs' | 'results'>(() => {
    const requested = new URLSearchParams(location.search).get('bench_tab')
    return requested === 'runs' || requested === 'results' ? requested : 'data'
  })
  const [benchmarks, setBenchmarks] = useState<BenchRow[]>([])
  const [showArchived, setShowArchived] = useState(new URLSearchParams(location.search).get('include_archived') === '1')
  const [benchmarkId, setBenchmarkId] = useState('')
  const [versions, setVersions] = useState<BenchRow[]>([])
  const [versionId, setVersionId] = useState(new URLSearchParams(location.search).get('version_id') || '')
  const version = versions.find(v => v.id === versionId)
  const profile = version?.presentation
  const isArchived = !!version?.archived || !!benchmarks.find(b => b.id === benchmarkId)?.archived
  const [manifestText, setManifestText] = useState(json(blank))
  const [check, setCheck] = useState<any>(null)
  const [newName, setNewName] = useState('')
  const [selectedCase, setSelectedCase] = useState('')
  const [projectId, setProjectId] = useState('')
  const [spaces, setSpaces] = useState<any[]>([])
  const [spaceId, setSpaceId] = useState('')
  const [model, setModel] = useState('openai/DeepSeek-V4.1-Flash-1017')
  const [judgeModel, setJudgeModel] = useState('openai/DeepSeek-V4.1-Flash-1017')
  const [mode, setMode] = useState('initial_and_postprocess')
  const [reuse, setReuse] = useState(true)
  const [judgeThinking, setJudgeThinking] = useState<'enabled' | 'disabled'>('enabled')
  const [bundles, setBundles] = useState<BenchRow[]>([])
  const [inferRuns, setInferRuns] = useState<BenchRow[]>([])
  const [evalRuns, setEvalRuns] = useState<BenchRow[]>([])
  const [bundleId, setBundleId] = useState('')
  const [inference, setInference] = useState<BenchRow>()
  const [evaluation, setEvaluation] = useState<BenchRow>()
  const [compareId, setCompareId] = useState('')
  const [comparison, setComparison] = useState<any>(null)
  const [detail, setDetail] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const hasActiveInferRun = inferRuns.some(active)
  const currentVersion = useRef(versionId); currentVersion.current = versionId
  const currentBenchmark = useRef(benchmarkId); currentBenchmark.current = benchmarkId

  const work = async (operation: () => Promise<unknown>) => {
    setBusy(true); setError(''); setNotice('')
    try { await operation() } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  const refresh = async () => {
    if (!versionId) return
    const [b, i, e] = await Promise.all([api.bundles(versionId, showArchived), api.inferRuns(versionId, showArchived), api.evalRuns(versionId, showArchived)])
    if (currentVersion.current !== versionId) return
    setBundles(b); setInferRuns(i); setEvalRuns(e)
  }
  const loadVersions = async (id: string) => { const rows = await api.versions(id, showArchived); if (currentBenchmark.current === id) setVersions(rows); return rows }
  useEffect(() => { let cancelled = false; void work(async () => {
    const [rows, allSpaces] = await Promise.all([api.list(showArchived), client.get('/spaces').then(r => r.data)])
    if (cancelled) return
    const list = allSpaces.filter((s: any) => !s.name.startsWith('__bench__'))
    setBenchmarks(rows); setSpaces(list); setSpaceId(previous => list.some((s: any) => s.space_id === previous) ? previous : list[0]?.space_id || '')
    if (rows.length) {
      const requested = new URLSearchParams(location.search).get('version_id')
      const linked = requested ? await api.version(requested) : null
      if (cancelled) return
      const preferred = rows.find(b => b.presentation_version_id) || rows[0]
      if (linked && (showArchived || (!linked.archived && rows.some(b => b.id === linked.benchmark_id)))) setBenchmarkId(linked.benchmark_id)
      else {
        const url = new URL(location.href)
        url.searchParams.delete('infer_run_id'); url.searchParams.delete('eval_run_id')
        if (preferred.presentation_version_id) url.searchParams.set('version_id', preferred.presentation_version_id)
        else url.searchParams.delete('version_id')
        history.replaceState(null, '', url)
        setVersionId(preferred.presentation_version_id || '')
        setBenchmarkId(preferred.id)
        if (linked) setNotice('该链接指向已归档的验收记录，已切换到正式 Bench。勾选“显示归档”可查看历史。')
      }
    }
  }); return () => { cancelled = true } }, [showArchived])
  useEffect(() => { if (benchmarkId) void work(async () => {
    const rows = await loadVersions(benchmarkId)
    if (currentBenchmark.current !== benchmarkId) return
    const next = rows.some(v => v.id === currentVersion.current) ? currentVersion.current : rows.find(v => v.presentation)?.id || rows[0]?.id || ''
    if (next !== currentVersion.current) {
      const url = new URL(location.href); url.searchParams.delete('infer_run_id'); url.searchParams.delete('eval_run_id'); history.replaceState(null, '', url)
    }
    setVersionId(next)
  }) }, [benchmarkId, showArchived])
  useEffect(() => {
    setCheck(null); setInference(undefined); setEvaluation(undefined); setComparison(null); setDetail(null); setBundleId(''); setCompareId('')
    if (version) { setManifestText(json(version.manifest)); setSelectedCase(version.manifest.cases[0]?.case_id || '') }
    else setManifestText(json(blank))
    if (versionId && version) void work(async () => {
      await refresh()
      const params = new URLSearchParams(location.search)
      const requestedInfer = params.get('infer_run_id') || profile?.infer_run_id
      const requestedEval = params.get('eval_run_id') || profile?.final_eval_id
      const [infer, evaluation] = await Promise.all([
        requestedInfer ? api.inferRun(requestedInfer) : null,
        requestedEval ? api.evalRun(requestedEval) : null,
      ])
      if (currentVersion.current !== versionId) return
      if (infer && (infer.version_id === versionId || infer.id === profile?.infer_run_id)) setInference(infer)
      if (evaluation?.version_id === versionId) setEvaluation(evaluation)
      if (profile?.human_eval_id && evaluation?.id !== profile.human_eval_id) setCompareId(profile.human_eval_id)
      if (profile?.source_space_id) setSpaceId(profile.source_space_id)
      const requestedTab = params.get('bench_tab')
      if (requestedTab === 'data' || requestedTab === 'runs' || requestedTab === 'results') setTab(requestedTab)
      else if (evaluation?.version_id === versionId) setTab('results')
      else if (infer?.version_id === versionId) setTab('runs')
    })
    const url = new URL(location.href); url.searchParams.set('page', 'bench');
    if (versionId) url.searchParams.set('version_id', versionId); else url.searchParams.delete('version_id')
    if (showArchived) url.searchParams.set('include_archived', '1'); else url.searchParams.delete('include_archived')
    history.replaceState(null, '', url)
  }, [versionId, version?.id, showArchived])
  useEffect(() => {
    if (!active(inference) && !active(evaluation) && !hasActiveInferRun) return
    let stopped = false, running = false
    const timer = setInterval(async () => {
      if (running) return
      running = true
      try {
        if (active(inference)) { const value = await api.inferRun(inference!.id); if (!stopped) setInference(value) }
        if (active(evaluation)) { const value = await api.evalRun(evaluation!.id); if (!stopped) setEvaluation(value) }
        if (!stopped) await refresh()
      } catch (e) { if (!stopped) setError(String(e)) } finally { running = false }
    }, 5000)
    return () => { stopped = true; clearInterval(timer) }
  }, [inference?.id, inference?.state, evaluation?.id, evaluation?.state, versionId, hasActiveInferRun, showArchived])

  const saveDraft = async (asNew = false) => {
    const data = JSON.parse(manifestText)
    const result = version?.state === 'DRAFT' && !asNew
      ? await api.updateVersion(versionId, data, version.revision) : await api.createVersion(benchmarkId, data)
    await loadVersions(benchmarkId); setVersionId(result.id); setManifestText(json(result.manifest)); setNotice('数据集草稿已保存。')
  }
  const addDocuments = async (files: FileList | null) => {
    if (!files || !selectedCase) return
    const data = JSON.parse(manifestText), item = data.cases.find((c: any) => c.case_id === selectedCase)
    if (!item) throw Error('请先在草稿中选择题目')
    for (const file of Array.from(files)) {
      const object = await api.upload(file)
      const text = /\.(md|txt)$/i.test(file.name)
      item.documents = [...(item.documents || []), { name: file.name, kind: text ? 'maintext' : 'resource', media_type: text ? 'text/markdown' : file.type || 'application/octet-stream', object }]
    }
    setManifestText(json(data)); setNotice('正文已加入编辑区，保存草稿后生效。PDF 请先在 Project 完成解析，再冻结处理后的正文。')
  }
  const navigate = (nextTab: 'data' | 'runs' | 'results', kind?: 'infer' | 'eval', id?: string) => {
    setTab(nextTab)
    const url = new URL(location.href)
    url.searchParams.set('bench_tab', nextTab)
    if (kind && id) url.searchParams.set(`${kind}_run_id`, id)
    history.replaceState(null, '', url)
  }
  const showInfer = async (id: string) => {
    const selected = currentVersion.current; const value = await api.inferRun(id)
    if (currentVersion.current !== selected) return
    if (value.version_id !== selected && value.id !== profile?.infer_run_id) throw Error('该推理运行不属于当前题集。')
    setInference(value); navigate('runs', 'infer', id)
  }
  const refreshSelected = async () => {
    const selected = currentVersion.current
    const inferId = inference?.id, evalId = evaluation?.id
    await refresh()
    const [infer, result] = await Promise.all([inferId ? api.inferRun(inferId) : null, evalId ? api.evalRun(evalId) : null])
    if (currentVersion.current !== selected) return
    if (infer) setInference(infer)
    if (result) setEvaluation(result)
  }
  const startInfer = async (evaluateAfter: boolean) => {
    const result = await api.infer(versionId, { space_id: spaceId, model, mode, tool_mode: 'closed_documents', evaluate_after: evaluateAfter, eval_spec: evaluateAfter && !ionic ? { model: judgeModel, reuse_judge: reuse, thinking: judgeThinking, reasoning_effort: 'high', max_tokens: judgeThinking === 'enabled' ? 8192 : 3000 } : undefined })
    await showInfer(result.id); await refresh()
  }
  const showEval = async (id: string) => {
    const selected = currentVersion.current; const value = await api.evalRun(id)
    if (currentVersion.current !== selected) return
    if (value.version_id !== selected) throw Error('该评测不属于当前 GT 版本。')
    setEvaluation(value); setDetail(null); setComparison(null)
    setCompareId(profile && id !== profile.human_eval_id ? profile.human_eval_id : '')
    navigate('results', 'eval', id)
  }
  const definitions = version?.manifest.cases || []
  const ionic = definitions[0]?.method === 'ionic_conductivity_v1'
  const compatibleSpaces = spaces.filter(s => {
    const fields = s.extraction_schema?.properties ?? s.extraction_schema
    return !fields || (ionic ? !!fields.measurements : !fields.measurements)
  })
  useEffect(() => {
    if (version && !compatibleSpaces.some(s => s.space_id === spaceId)) setSpaceId(compatibleSpaces[0]?.space_id || '')
  }, [version?.id, spaces, spaceId])

  const viewedCase = definitions.find((c: any) => c.case_id === selectedCase)
  const humanSelected = evaluation?.id === profile?.human_eval_id
  const evalLabel = (row: BenchRow) => row.display_label || bundles.find(b => b.id === row.bundle_id)?.display_label || bundles.find(b => b.id === row.bundle_id)?.source_label || row.id.slice(0, 8)
  let dirty = true
  try { dirty = json(JSON.parse(manifestText)) !== json(version?.manifest) } catch { /* invalid drafts cannot publish */ }

  return <div className="mx-auto max-w-screen-2xl space-y-5 p-6">
    <div><h1 className="text-2xl font-semibold">Bench</h1><p className="mt-1 text-sm text-slate-400">固定题集与 Ground Truth，分别运行提取和评测，对比每次迭代。</p></div>
    {error && <div role="alert" className="rounded border border-red-700 bg-red-950/40 p-3 text-sm text-red-200">{error}</div>}
    {notice && <div role="status" className="rounded border border-teal-800 p-3 text-sm text-teal-200">{notice}</div>}
    <div className="flex flex-wrap items-center gap-3">
      <select aria-label="Benchmark" className={input} value={benchmarkId} onChange={e => setBenchmarkId(e.target.value)}><option value="">选择 Bench</option>{benchmarks.map(b => <option key={b.id} value={b.id}>{b.name}{b.archived ? ' · 已归档' : ''}</option>)}</select>
      <select aria-label="数据版本" className={input} value={versionId} onChange={e => {
        const url = new URL(location.href); url.searchParams.delete('infer_run_id'); url.searchParams.delete('eval_run_id'); history.replaceState(null, '', url); setVersionId(e.target.value)
      }}><option value="">选择数据版本</option>{versions.map(v => <option key={v.id} value={v.id}>v{v.version} · {v.state} · {v.manifest.cases.length} 篇{v.archived ? ' · 已归档' : ''}</option>)}</select>
      <button className={button} disabled={busy || !versionId} onClick={() => void work(refreshSelected)}>刷新</button>
      <label className="text-sm text-slate-400"><input type="checkbox" checked={showArchived} onChange={e => setShowArchived(e.target.checked)} /> 显示归档（验收／回归）</label>
      {busy && <span className="text-sm text-slate-400">正在处理…</span>}
    </div>
    <nav className="flex gap-2 border-b border-slate-700 pb-3">{([['data', '数据集与 GT'], ['runs', '运行与结果包'], ['results', '评分与对照']] as const).map(([key, label]) => <button key={key} className={`${button} ${tab !== key ? '!bg-slate-700' : ''}`} onClick={() => navigate(key)}>{label}</button>)}</nav>

    {isArchived && <p role="status" className="rounded border border-amber-700 p-3 text-sm text-amber-300">当前为历史归档视图。原数据、阶段状态及分数均保留；运行和编辑操作已禁用。<button className="ml-3 underline" disabled={busy} onClick={() => void work(async () => {
      if (benchmarks.find(b => b.id === benchmarkId)?.archived) await api.archive('benchmarks', benchmarkId, false)
      if (version?.archived) await api.archive('bench_versions', versionId, false)
      setBenchmarks(await api.list(showArchived)); await loadVersions(benchmarkId)
    })}>恢复此 Bench／版本</button></p>}

    {tab === 'data' && <>
      <div className={`${panel} flex flex-wrap gap-3`}><input aria-label="新 Bench 名称" className={input} placeholder="新 Bench 名称" value={newName} onChange={e => setNewName(e.target.value)} /><button className={button} disabled={busy || !newName.trim()} onClick={() => void work(async () => { const b = await api.create(newName); setBenchmarks(await api.list()); setBenchmarkId(b.id); setNewName('') })}>创建 Bench</button></div>
      {benchmarkId && <div className={panel}>
        <div className="mb-3 flex flex-wrap items-center gap-3"><h2 className="font-medium">题目、核心答案与评分方式</h2>
          <label className={`${button} cursor-pointer`}>读取 Manifest JSON<input className="hidden" type="file" accept=".json" disabled={isArchived} onChange={e => { const file = e.target.files?.[0]; if (file) void work(async () => setManifestText(json(JSON.parse(await file.text())))); e.target.value = '' }} /></label>
          <button className={button} disabled={busy || isArchived} onClick={() => void work(() => saveDraft())}>{version?.state === 'DRAFT' ? '保存草稿' : '新建版本草稿'}</button>
          {version?.state === 'DRAFT' && <button className={button} disabled={busy || isArchived || dirty} onClick={() => void work(async () => { const result = await api.validate(versionId); setCheck(result); if (result.valid) { await api.publish(versionId); await loadVersions(benchmarkId); setNotice('版本已冻结；修改 GT 或正文请创建新版本。') } })}>校验并冻结已保存版本</button>}
          {versionId && <button className={button} disabled={busy} onClick={() => void work(async () => setCheck(await api.validate(versionId)))}>检查已保存正文</button>}
        </div>
        {ionic ? <div className="mb-3 text-sm text-teal-200">锂离子电导率 · {definitions.reduce((n:number,c:any)=>n+c.targets.length,0)} 条实验记录 · {Object.values<number>(version?.unit_counts ?? {}).reduce((n,v)=>n+v,0)} 个核心单位。按同篇化学式、测温和主电导率计分，保留每条原始记录。</div> : <p className="mb-3 text-xs text-slate-400">冻结后不可修改。每题预先选择规则或 LLM，名称型答案须写明接受标准；推理只读取论文及 Space，不读取这里的 GT。</p>}
        <details className="rounded border border-slate-700 p-3"><summary className="cursor-pointer text-sm">编辑完整数据定义（JSON）{dirty && version?.state === 'DRAFT' ? ' · 尚未保存' : ''}</summary><p className="my-2 text-xs text-slate-400">已发布版本的修改须保存为新版本草稿。</p><textarea aria-label="数据集 Manifest" spellCheck={false} readOnly={isArchived} className={`${input} min-h-64 w-full font-mono text-xs`} value={manifestText} onChange={e => setManifestText(e.target.value)} /></details>
        {check && <Raw title="完整性校验结果" value={check} open />}
        <div className="mt-3 flex flex-wrap gap-3"><select aria-label="添加正文的题目" className={input} value={selectedCase} onChange={e => setSelectedCase(e.target.value)}><option value="">选择添加正文的题目</option>{definitions.map((c: any) => <option key={c.case_id} value={c.case_id}>{c.case_id} · {c.title}</option>)}</select>
          <label className={`${button} cursor-pointer`}>添加处理后正文／资源<input className="hidden" type="file" multiple disabled={busy || isArchived || !selectedCase} onChange={e => { const files = e.target.files; void work(() => addDocuments(files)); e.target.value = '' }} /></label>
          <input className={input} aria-label="来源 Project ID" placeholder="来源 Project ID" value={projectId} onChange={e => setProjectId(e.target.value)} />
          <button className={button} disabled={busy || isArchived || !projectId || !selectedCase} onClick={() => void work(async () => { const result = await api.projectDocuments(projectId); const data = JSON.parse(manifestText); const c = data.cases.find((c: any) => c.case_id === selectedCase); if (!c) throw Error('编辑区未找到题目'); c.documents = result.documents; c.source_project_id = projectId; c.source_artifacts = result.sources; setManifestText(json(data)); setNotice('Project 正文已冻结到编辑区，请保存为草稿。') })}>从 Project 冻结正文</button>
        </div>
        {viewedCase && <div className="mt-4 space-y-2 border-t border-slate-700 pt-3"><h3 className="font-medium">{viewedCase.title}</h3><p className="text-xs text-slate-400">{viewedCase.method} · {viewedCase.documents.filter((d: any) => d.kind !== 'resource').length} 份正文／补充材料 · {viewedCase.source_scope === 'conference_abstract_only' ? '来源为会议摘要' : '主文及已取得的补充材料'}</p>{ionic ? <IonicRows key={viewedCase.case_id} paper={viewedCase}/> : viewedCase.targets.map((t: any) => <div key={t.target_id} className="rounded bg-slate-900/60 p-3"><p className="text-sm text-teal-200">{t.name}</p>{t.backbone && <p className="my-2 break-all font-mono text-sm">{t.backbone}</p>}<p className="text-xs text-slate-400">{t.acceptance_criteria}</p></div>)}</div>}
      </div>}
      {!!definitions.length && <div className="overflow-auto"><table className="w-full text-left text-sm"><thead className="text-slate-400"><tr>{['Case', '论文', '评分方式', '答案单位', '正文／资源'].map(v => <th className="p-2" key={v}>{v}</th>)}</tr></thead><tbody>{definitions.map((c: any) => <tr key={c.case_id} className="border-t border-slate-700"><td className="p-2">{c.case_id}</td><td className="p-2">{c.title}</td><td className="p-2">{c.method}</td><td className="p-2">{ionic ? version?.unit_counts?.[c.case_id] : c.targets.reduce((n: number, t: any) => n + t.count_unit_ids.length, 0)}</td><td className="p-2">{c.documents.length}</td></tr>)}</tbody></table></div>}
    </>}

    {tab === 'runs' && <>
      <div className={panel}><h2 className="mb-3 font-medium">运行现有 MKB Agent</h2><div className="flex flex-wrap gap-3">
        <select className={input} aria-label="推理 Space" value={spaceId} onChange={e => setSpaceId(e.target.value)}><option value="">选择 Space</option>{compatibleSpaces.map(s => <option key={s.space_id} value={s.space_id}>{s.name}</option>)}</select>
        <input className={input} aria-label="推理模型" value={model} onChange={e => setModel(e.target.value)} />
        <select className={input} aria-label="提取阶段" value={mode} onChange={e => setMode(e.target.value)}><option value="initial_only">只跑初提取</option><option value="initial_and_postprocess">初提取＋启用的后处理</option></select>
        <button className={button} disabled={busy || isArchived || version?.state !== 'PUBLISHED' || version?.manifest.evaluation_only || !spaceId} onClick={() => void work(() => startInfer(false))}>仅 Infer</button>
        <button className={button} disabled={busy || isArchived || version?.state !== 'PUBLISHED' || version?.manifest.evaluation_only || !spaceId} onClick={() => void work(() => startInfer(true))}>Infer ＋ Eval</button>
      </div><p className="mt-3 text-xs text-slate-400">点击后会调用模型并产生费用。正文须已齐全；使用独立验证空间，封闭正文模式关闭外部检索。成功题目不因重试重复运行。</p></div>
      <div className={panel}><h2 className="mb-3 font-medium">已有结果，只运行 Eval</h2>
        <BenchResultImportHelp versionId={versionId} cases={definitions} />
        <div className="flex flex-wrap items-center gap-3">
        <label className={`${button} cursor-pointer`}>导入外部结果 JSON<input type="file" accept=".json" className="hidden" disabled={busy || isArchived || version?.state !== 'PUBLISHED'} onChange={e => { const f = e.target.files?.[0]; if (f) void work(async () => { const data = JSON.parse(await f.text()); const b = await api.importBundle(versionId, data); await refresh(); setBundleId(b.id); setNotice('结果包已导入，尚未评分。') }); e.target.value = '' }} /></label>
        <select className={`${input} max-w-xl`} aria-label="待评结果包" value={bundleId} onChange={e => setBundleId(e.target.value)}><option value="">选择结果包</option>{bundles.map(b => <option key={b.id} value={b.id}>{b.display_label || b.source_label} · {stageLabel(b.stage)} · {b.id.slice(0, 8)}</option>)}</select>
        <button className={button} disabled={busy || !bundleId} onClick={() => void work(async () => { const bundle = await api.bundle(bundleId); downloadResultJson(bundle.data, `bench-result-bundle-${bundleId}.json`) })}>下载所选结果包 JSON</button>
        {!ionic && <><input className={input} aria-label="Judge 模型" value={judgeModel} onChange={e => setJudgeModel(e.target.value)} />
        <select className={input} aria-label="Judge 思考模式" value={judgeThinking} onChange={e => setJudgeThinking(e.target.value as 'enabled' | 'disabled')}><option value="enabled">开启思考 · high · 8192 tokens</option><option value="disabled">关闭思考 · 3000 tokens</option></select>
        <label className="text-sm"><input type="checkbox" checked={reuse} onChange={e => setReuse(e.target.checked)} /> 复用相同输入的有效 Judge</label></>}
        <button className={button} disabled={busy || isArchived || !bundleId} onClick={() => void work(async () => { const r = await api.evaluate(bundleId, judgeModel, reuse, judgeThinking); await showEval(r.id); await refresh() })}>仅 Eval</button>
      </div><p className="mt-3 text-xs text-slate-400">{ionic ? "按 measurements 进行本地规则评分，无需 Judge。成功空答使用空数组，失败须明确填写状态。" : "Judge 模型与思考模式也适用于上方 Infer＋Eval；开启思考会使用更多 tokens。结果包必须显式提供每题的完整 templates 数组；functional_modules 不参与评分，空数组代表未提取。Judge 原始返回校验失败会标为待处理，不修补后计分。"}</p></div>
      <BenchInferencePanel
        runs={inferRuns} selected={inference} definitions={definitions} busy={busy} readOnly={isArchived}
        onSelect={id => void work(() => showInfer(id))}
        onCancel={id => void work(async () => { await api.cancel('infer', id); await showInfer(id); await refresh() })}
        onRetry={id => void work(async () => { const result = await api.retry(id); await showInfer(result.id); await refresh() })}
      />
    </>}

    {tab === 'results' && <>
      <div className="flex flex-wrap gap-3"><select aria-label="评测记录" className={`${input} max-w-xl`} value={evaluation?.id || ''} onChange={e => { if (e.target.value) void work(() => showEval(e.target.value)) }}><option value="">选择评测记录</option>{evalRuns.map(r => <option key={r.id} value={r.id}>{evalLabel(r)} · {r.state}{r.archived ? ' · 已归档' : ''} · {r.spec?.scorer_version === 'ionic_conductivity_v1' ? '规则' : r.spec?.thinking === 'enabled' ? '思考' : '直答'} · {r.id.slice(0, 8)}</option>)}</select>
        {evaluation?.archived && <button className={button} disabled={busy} onClick={() => void work(async () => { await api.archive('bench_eval_runs', evaluation.id, false); await showEval(evaluation.id); await refresh() })}>恢复此评测</button>}
        {evaluation && <><button className={button} onClick={() => void work(() => api.download(evaluation.id, 'xlsx'))}>导出 Excel</button><button className={button} onClick={() => void work(() => api.download(evaluation.id, 'json'))}>导出完整 JSON</button>{active(evaluation) && <button className={button} onClick={() => void work(async () => { await api.cancel('eval', evaluation.id); await showEval(evaluation.id); await refresh() })}>停止评分</button>}</>}
      </div>
      {evaluation && evaluation.version_id === version?.id && <><p className="text-sm text-teal-300">当前评测阶段：{humanSelected ? '原始人工参考（与经原文核验的 GT 分开）' : stageLabel(bundles.find(b => b.id === evaluation.bundle_id)?.stage)}</p><Metrics summary={evaluation.summary} />{!ionic && <CostSummary evalRunId={evaluation.id} />}<div className="flex flex-wrap gap-3"><select className={`${input} max-w-xl`} aria-label="对照评测" value={compareId} onChange={e => setCompareId(e.target.value)}><option value="">选择人工参考或另一轮评测作对照</option>{evalRuns.filter(r => r.id !== evaluation.id).map(r => <option key={r.id} value={r.id}>{evalLabel(r)} · {r.state}{r.archived ? ' · 已归档' : ''} · {r.spec?.thinking === 'enabled' ? '思考' : '直答'}</option>)}</select><button className={button} disabled={busy || !compareId} onClick={() => void work(async () => setComparison(await api.compare(evaluation.id, compareId)))}>对照</button></div>
        {comparison && <div className={panel}><h2 className="mb-3 font-medium">所选对照的表现</h2><Metrics summary={comparison.right.summary} /><BenchComparisonChart
          current={{ label: evalLabel(comparison.left), runId: comparison.left.id, summary: comparison.left.summary }}
          reference={{ label: evalLabel(comparison.right), runId: comparison.right.id, summary: comparison.right.summary }}
        /><details className="mt-3"><summary className="cursor-pointer text-sm">逐篇对照：当前／对照</summary><div className="overflow-auto"><table className="mt-3 w-full text-left text-sm"><thead><tr>{['Case', '当前 TP / FP / FN', '对照 TP / FP / FN', '当前 F1', '对照 F1'].map(t => <th key={t} className="p-2">{t}</th>)}</tr></thead><tbody>{comparison.cases.map((c: any) => <tr key={c.case_id} className="border-t border-slate-700"><td className="p-2" title={c.title}>{c.case_id}</td><td className="p-2">{c.left ? `${c.left.tp} / ${c.left.fp} / ${c.left.fn}` : '—'}</td><td className="p-2">{c.right ? `${c.right.tp} / ${c.right.fp} / ${c.right.fn}` : '—'}</td><td className="p-2">{pct(c.left?.f1)}</td><td className="p-2">{pct(c.right?.f1)}</td></tr>)}</tbody></table></div></details></div>}
        {ionic ? <IonicOverview definitions={definitions} results={evaluation.cases || []}/> : <details className={panel}><summary className="cursor-pointer font-medium">GT 与实际提取结果总览</summary><p className="my-3 text-xs text-slate-400">展示本阶段全部 templates，包含辅助或错误候选；不混入 functional_modules，不替换 Agent 保存值。点击论文可查看完整记录和判定证据。</p><div className="overflow-auto"><table className="w-full table-fixed text-left text-sm"><thead><tr>{['论文', 'GT 核心答案', '本阶段实际 templates'].map(t => <th className="p-2" key={t}>{t}</th>)}</tr></thead><tbody>{evaluation.cases?.map((c: any) => { const definition = definitions.find((d: any) => d.case_id === c.case_id); return <tr className="border-t border-slate-700 align-top" key={c.id}><td className="p-2"><button className="text-left text-teal-300 underline" onClick={() => void work(async () => setDetail(await api.caseResult(evaluation.id, c.case_id)))}>{c.case_id}<br />{definition?.title}</button></td><td className="break-words p-2">{definition?.targets.map((t: any) => <div key={t.target_id} className="mb-3"><b>{t.name}</b>{t.backbone ? <p className="break-all font-mono text-xs">{t.backbone}</p> : <p className="mt-1 text-xs text-slate-400">{t.acceptance_criteria}</p>}</div>)}</td><td className="break-words p-2">{c.prediction.templates.length ? c.prediction.templates.map((t: any, i: number) => <div className="mb-3" key={i}><b>{t.template_name || `Template ${i + 1}`}</b><p className="break-all font-mono text-xs">标准化：{fieldText(t, 'normalized_sequence')}</p><p className="break-all font-mono text-xs text-slate-400">原始：{fieldText(t, 'sequence')}</p></div>) : <p>未提取 · {c.prediction.status}</p>}</td></tr> })}</tbody></table></div></details>}
        <div className="overflow-auto"><table className="w-full text-left text-sm"><thead><tr className="text-slate-400">{['Case／论文', '方式／状态', 'TP', 'FP', 'FN', 'P', 'R', 'F1', '核心全命中', '完全正确'].map(v => <th className="p-2" key={v}>{v}</th>)}</tr></thead><tbody>{evaluation.cases?.map((c: any) => <tr key={c.id} className="border-t border-slate-700"><td className="max-w-sm p-2"><button className="text-left text-teal-300 underline" onClick={() => void work(async () => setDetail(await api.caseResult(evaluation.id, c.case_id)))}>{c.case_id}<br />{definitions.find((d: any) => d.case_id === c.case_id)?.title}</button></td><td className="p-2">{ionic ? (c.score?.gold_count ? '规则' : c.score?.empty_correct ? '空题通过' : '空题未通过') : c.method}<br />{c.status}{c.cached ? ' · 缓存' : ''}{c.prediction?.status !== 'COMPLETED' && <p className="mt-1 text-xs text-amber-300">原提取：{c.prediction?.status}</p>}</td>{['tp', 'fp', 'fn'].map(k => <td className="p-2" key={k}>{c.score?.[k] ?? '—'}</td>)}{['precision', 'recall', 'f1'].map(k => <td className="p-2" key={k}>{ionic && !c.score?.gold_count ? '—' : pct(c.score?.[k])}</td>)}<td className="p-2">{c.score?.full_hit != null ? (c.score.full_hit ? '是' : '否') : '—'}</td><td className="p-2">{c.score?.exact != null ? (c.score.exact ? '是' : '否') : '—'}</td></tr>)}</tbody></table></div>
        <Raw title="评分配置、版本与汇总原始值" value={{ ...evaluation, cases: undefined }} />
      </>}
      {detail && <div role="dialog" aria-label="逐篇结果详情" aria-modal="true" className="fixed inset-0 z-40 overflow-auto bg-slate-950/90 p-6"><div className={`${panel} mx-auto max-w-5xl`}><div className="mb-4 flex items-start justify-between gap-4"><h2 className="font-medium">{detail.case.title}</h2><button className="shrink-0 text-teal-300" onClick={() => setDetail(null)}>关闭详情</button></div>{detail.case.method === "ionic_conductivity_v1" ? <><IonicRows paper={detail.case} result={detail.result} /><Raw title="完整结果与校验" value={detail.result}/></> : <><h3 className="mb-2 text-sm text-teal-300">核心 GT</h3>{detail.case.targets.map((t: any) => <div className="mb-2 rounded bg-slate-900 p-3 text-sm" key={t.target_id}><b>{t.name}</b>{t.backbone && <p className="my-2 break-all font-mono">{t.backbone}</p>}<p className="mt-1 text-slate-400">{t.acceptance_criteria}</p></div>)}<h3 className="mb-2 mt-4 text-sm text-teal-300">{humanSelected ? '人工参考' : 'Agent ' + stageLabel(bundles.find(b => b.id === evaluation?.bundle_id)?.stage)} templates</h3>{detail.result.prediction.templates.length === 0 && <p className="text-sm text-slate-400">未提取模板</p>}{detail.result.prediction.templates.map((t: any, i: number) => <div className="my-2 space-y-2 rounded bg-slate-900 p-3 text-sm" key={i}><b>{t.template_name || `Template ${i + 1}`}</b><p className="break-all font-mono">原始序列：{fieldText(t, 'sequence')}</p><p className="break-all font-mono">保存的标准化序列：{fieldText(t, 'normalized_sequence')}</p><p className="whitespace-pre-wrap break-words text-xs text-slate-400">{typeof t.notes === 'string' ? t.notes : json(t.notes)}</p></div>)}<Raw title="结果来源与原始状态" value={detail.result.prediction.provenance} /><Raw title="Ground Truth 完整记录" value={detail.case} /><Raw title="完整 templates（所有字段原样保留）" value={detail.result.prediction.templates} /><Raw title="计分、命中／漏提／多提" value={detail.result.score} open />{(detail.result.error || detail.result.prediction.error) && <p className="text-red-300">{detail.result.error || detail.result.prediction.error}</p>}{detail.result.judge_input && <><Raw title="Judge 完整输入" value={detail.result.judge_input} /><Raw title="Judge 原始响应" value={detail.result.raw_response} /><Raw title="已校验的 Judge 分类" value={detail.result.decision} /></>}</>}</div></div>}
    </>}
  </div>
}
