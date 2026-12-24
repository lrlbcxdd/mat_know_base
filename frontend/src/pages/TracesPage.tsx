import { useEffect, useMemo, useState } from 'react'
import client from '../api/client'

type Trace = {
  trace_id: string; source: 'agent' | 'job' | 'archive' | 'operation'
  event_format?: string; stage?: string; stage_label?: string; processor_name?: string
  parent_trace_id?: string; agent_name?: string; app_name?: string; session_id?: string
  status?: string; started_at?: string; finished_at?: string; project_ids?: string[]
  event_count: number; input?: unknown; output?: unknown; error?: unknown; notice?: string
  record_kind?: string; record_kind_label?: string; record_kind_description?: string
  events?: Record<string, unknown>[]
}
type List = { items: Trace[]; total: number; job_history_limit: number | null }
type Group = { project_id: string; project_name: string; trace_count: number; latest_at?: string; project_match?: boolean; removed_project?: boolean }
type Groups = { items: Group[]; total: number; trace_total: number }
type Node = { id: string; kind: string; name: string; input?: unknown; output?: unknown; raw: unknown[]; callId?: string; time?: string }
type Json = Record<string, any> // ADK payloads contain provider-specific fields.

const display = (value: unknown) => value === undefined ? '此记录未保存该内容' : typeof value === 'string' ? value : JSON.stringify(value, null, 2)
const when = (value?: string) => value ? new Date(value).toLocaleString() : '时间未记录'
const unassigned = '__unassigned__'
const button = 'px-3 py-1.5 rounded bg-slate-700 hover:bg-slate-600 text-sm disabled:opacity-40'

function eventNodes(trace: Trace): Node[] {
  const nodes: Node[] = []
  const calls = new Map<string, Node>()
  for (const [index, saved] of (trace.events || []).entries()) {
    if (trace.source === 'job' || trace.event_format === 'progress') {
      const event = saved as Json
      nodes.push({ id: String(index), kind: event.stage || 'progress', name: event.tool || event.label || event.message || 'event',
        input: event.stage === 'tool_call' ? event.payload : undefined,
        output: event.stage === 'tool_call' ? undefined : event.payload ?? event.message,
        raw: [event], time: event.timestamp })
      continue
    }
    const event = saved.event as Json || {}
    const eventTime = typeof event.timestamp === 'number' ? new Date(event.timestamp * 1000).toISOString() : String(saved.recorded_at || '')
    const parts = event.content?.parts || []
    for (const [partIndex, part] of parts.entries()) {
      const id = `${index}:${partIndex}`
      if (part.function_call) {
        const call = part.function_call
        const node: Node = { id, kind: 'tool', name: call.name || 'tool', input: call.args, callId: call.id, raw: [saved], time: eventTime }
        nodes.push(node)
        if (call.id) calls.set(call.id, node)
      } else if (part.function_response) {
        const response = part.function_response
        const call = response.id ? calls.get(response.id) : undefined
        if (call && call.output === undefined && call.name === response.name) {
          call.output = response.response; call.raw.push(saved)
        } else nodes.push({ id, kind: 'tool_result', name: response.name || 'tool', output: response.response,
          callId: response.id, raw: [saved], time: eventTime })
      } else if (part.text !== undefined) {
        nodes.push({ id, kind: part.thought ? 'model · thought flag' : 'model', name: event.author || 'agent', output: part.text, raw: [saved], time: eventTime })
      } else nodes.push({ id, kind: 'event', name: event.author || 'agent', raw: [saved], time: eventTime })
    }
    if (!parts.length) nodes.push({ id: String(index), kind: 'event', name: event.author || 'agent', raw: [saved], time: eventTime })
  }
  return nodes
}

function RecordBadge({ trace }: { trace: Trace }) {
  const color = trace.record_kind === 'agent' ? 'text-teal-300 bg-teal-950/50'
    : trace.record_kind === 'agent_progress' ? 'text-amber-300 bg-amber-950/40' : 'text-slate-300 bg-slate-700/60'
  return <span title={trace.record_kind_description} className={`inline-block text-xs rounded px-1.5 py-0.5 ${color}`}>{trace.record_kind_label || '运行记录'}</span>
}

export default function TracesPage({ projectId, embedded = false }: { projectId?: string; embedded?: boolean }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('')
  const [offset, setOffset] = useState(0)
  const [groupOffset, setGroupOffset] = useState(0)
  const [includeRemoved, setIncludeRemoved] = useState(false)
  const [groups, setGroups] = useState<Groups>({ items: [], total: 0, trace_total: 0 })
  const [activeGroup, setActiveGroup] = useState<Group | null>(() => {
    const id = !embedded ? new URLSearchParams(location.search).get('project_id') : null
    return id ? { project_id: id, project_name: '载入文章…', trace_count: 0 } : null
  })
  const scopeId = projectId || (activeGroup && activeGroup.project_id !== unassigned ? activeGroup.project_id : undefined)
  const [list, setList] = useState<List>({ items: [], total: 0, job_history_limit: null })
  const [id, setId] = useState(() => new URLSearchParams(location.search).get('trace_id') || '')
  const [trace, setTrace] = useState<Trace | null>(null)
  const [nodeId, setNodeId] = useState('root')
  const [tab, setTab] = useState<'io' | 'raw'>('io')
  const [refresh, setRefresh] = useState(0)
  const [listError, setListError] = useState('')
  const [groupError, setGroupError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [loading, setLoading] = useState(false)
  const [listLoading, setListLoading] = useState(false)

  useEffect(() => {
    if (embedded) return
    const controller = new AbortController()
    setGroupError('')
    client.get<Groups>('/trace-projects', { params: { q: filter, limit: 100, offset: groupOffset, include_removed: includeRemoved }, signal: controller.signal })
      .then(response => setGroups(response.data))
      .catch(error => { if (!controller.signal.aborted) setGroupError(String(error.response?.data?.detail || error.message)) })
    return () => controller.abort()
  }, [embedded, filter, groupOffset, refresh, includeRemoved])

  useEffect(() => {
    if (!activeGroup || activeGroup.project_name !== '载入文章…') return
    const controller = new AbortController()
    const target = activeGroup.project_id
    client.get<Groups>('/trace-projects', { params: { q: target, limit: 100, include_removed: true }, signal: controller.signal })
      .then(response => setActiveGroup(current => current?.project_id === target
        ? response.data.items.find(group => group.project_id === target) || { ...current, project_name: target === unassigned ? '未关联 Project 的运行' : target }
        : current))
      .catch(error => { if (!controller.signal.aborted) setGroupError(String(error.message)) })
    return () => controller.abort()
  }, [activeGroup?.project_id, activeGroup?.project_name])

  useEffect(() => {
    if (!embedded && !activeGroup) { setList({ items: [], total: 0, job_history_limit: null }); setListLoading(false); return }
    const controller = new AbortController()
    setListError(''); setListLoading(true)
    client.get<List>('/traces', { params: { q: !embedded && activeGroup?.project_match ? '' : filter, project_id: scopeId,
      unassigned: !embedded && activeGroup?.project_id === unassigned, limit: 100, offset }, signal: controller.signal })
      .then(response => setList(response.data))
      .catch(error => { if (!controller.signal.aborted) setListError(String(error.response?.data?.detail || error.message)) })
      .finally(() => { if (!controller.signal.aborted) setListLoading(false) })
    return () => controller.abort()
  }, [embedded, scopeId, activeGroup?.project_id, activeGroup?.project_match, filter, offset, refresh])

  useEffect(() => {
    if (!id) { setTrace(null); setDetailError(''); setLoading(false); return }
    const controller = new AbortController()
    setLoading(true); setDetailError(''); setTrace(null); setNodeId('root')
    client.get<Trace>(`/traces/${encodeURIComponent(id)}`, { signal: controller.signal, params: { project_id: scopeId } })
      .then(response => setTrace(response.data))
      .catch(error => { if (!controller.signal.aborted) setDetailError(String(error.response?.data?.detail || error.message)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [id, refresh, scopeId])

  useEffect(() => {
    if (embedded || !trace) return
    const owners = trace.project_ids || []
    if (activeGroup && (owners.includes(activeGroup.project_id) || (!owners.length && activeGroup.project_id === unassigned))) return
    const owner = owners[0] || unassigned
    setActiveGroup(groups.items.find(group => group.project_id === owner) || { project_id: owner, project_name: '载入文章…', trace_count: 0 })
    const url = new URL(location.href); url.searchParams.set('project_id', owner); history.replaceState(null, '', url)
  }, [embedded, trace, activeGroup, groups.items])

  const nodes = useMemo(() => trace ? eventNodes(trace) : [], [trace])
  const selected: Node | undefined = nodeId === 'root' && trace
    ? { id: 'root', kind: 'run', name: trace.stage_label || trace.agent_name || trace.trace_id, input: trace.input, output: trace.output,
      raw: [Object.fromEntries(Object.entries(trace).filter(([key]) => key !== 'events'))] }
    : nodes.find(node => node.id === nodeId)

  const choose = (traceId: string, lookup = false) => {
    if (lookup && !embedded) { setActiveGroup(null); setTrace(null); setFilter(''); setGroupOffset(0); setOffset(0) }
    setId(traceId)
    const url = new URL(location.href)
    url.searchParams.set('page', embedded ? 'projects' : 'traces'); url.searchParams.set('trace_id', traceId)
    if (scopeId && !lookup) url.searchParams.set('project_id', scopeId)
    else if (!embedded) url.searchParams.delete('project_id')
    if (embedded) url.searchParams.set('tab', 'traces')
    history.replaceState(null, '', url)
  }
  const toggleGroup = (group: Group) => {
    const closing = activeGroup?.project_id === group.project_id
    setActiveGroup(closing ? null : group); setTrace(null); setOffset(0); setId(''); setListError('')
    setList({ items: [], total: 0, job_history_limit: null })
    const url = new URL(location.href); url.searchParams.set('page', 'traces'); url.searchParams.delete('trace_id')
    if (closing) url.searchParams.delete('project_id'); else url.searchParams.set('project_id', group.project_id)
    history.replaceState(null, '', url)
  }
  const visibleGroups = activeGroup && !groups.items.some(group => group.project_id === activeGroup.project_id)
    ? [activeGroup, ...groups.items] : groups.items
  const runList = <>
    {listLoading && <p className="p-3 text-xs text-slate-400">正在读取运行记录…</p>}
    {listError && <p role="alert" className="p-3 text-red-400">{listError}</p>}
    {!list.items.length && !listLoading && !listError && <p className="p-3 text-sm text-slate-400">暂无匹配记录。</p>}
    {list.items.map(item => <button key={item.trace_id} onClick={() => choose(item.trace_id)} className={`w-full text-left p-3 border-b border-slate-700 break-all ${id === item.trace_id ? 'bg-teal-900/50' : 'hover:bg-slate-800'}`}>
      <div className="text-sm font-medium">{item.stage_label || item.processor_name || item.agent_name || item.app_name || '运行'}</div>
      <div className="text-xs text-slate-400 mt-1 flex gap-2 items-center flex-wrap"><RecordBadge trace={item} /><span>{item.status}</span></div>
      <div className="text-xs text-slate-400">{when(item.started_at)}</div>
      <div className="text-xs font-mono mt-1">{item.trace_id}</div>
      {item.parent_trace_id && <div className="text-xs text-slate-500 mt-1">关联上级运行</div>}
    </button>)}
    {list.total > 100 && <div className="flex gap-2 p-3">
      <button className={button} disabled={offset === 0} onClick={() => setOffset(value => Math.max(0, value - 100))}>上一页记录</button>
      <button className={button} disabled={offset + 100 >= list.total} onClick={() => setOffset(value => value + 100)}>下一页记录</button>
    </div>}
  </>

  return <div className={`h-full flex flex-col gap-3 ${embedded ? 'p-3' : 'p-5'}`}>
    <div className="flex gap-3 items-center flex-wrap">
      <h2 className="text-xl font-semibold">{embedded ? '文章运行记录' : 'Traces'}</h2>
      <form className="flex gap-2 flex-1" onSubmit={event => {
        event.preventDefault(); setOffset(0); setGroupOffset(0); setFilter(query); setRefresh(value => value + 1)
        if (!embedded) { setActiveGroup(null); setTrace(null); setId(''); const url = new URL(location.href); url.searchParams.delete('project_id'); url.searchParams.delete('trace_id'); history.replaceState(null, '', url) }
      }}>
        <input aria-label="搜索 trace" className="bg-slate-800 border border-slate-600 rounded px-3 py-1.5 flex-1 min-w-32"
          placeholder={embedded ? 'Trace ID / Session ID / 阶段 / 处理器' : '文章题名 / Project ID / Trace ID / 阶段'} value={query} onChange={event => setQuery(event.target.value)} />
        <button className={button}>搜索</button>
        <button type="button" className={button} onClick={() => choose(query.trim(), true)} disabled={!query.trim()}>按 ID 打开</button>
      </form>
      <button className={button} onClick={() => setRefresh(value => value + 1)}>刷新</button>
    </div>
    <p className="text-xs text-slate-400">{embedded ? '查看本篇文章的导入、正文处理、初提和后处理记录。' : '按 Project 展开各篇文章的运行记录。'} Agent 过程片段可能不完整；执行日志不等同于 ReAct。</p>
    {!embedded && <label className="text-xs text-slate-400"><input type="checkbox" checked={includeRemoved} onChange={event => {
      setIncludeRemoved(event.target.checked); setGroupOffset(0)
      if (!event.target.checked && activeGroup?.removed_project) {
        setActiveGroup(null); setId(''); setTrace(null)
        const url = new URL(location.href); url.searchParams.delete('project_id'); url.searchParams.delete('trace_id'); history.replaceState(null, '', url)
      }
    }} /> 显示已移除 Project 的历史记录</label>}
    <div className="flex flex-1 min-h-0 border border-slate-700 rounded overflow-hidden">
      <aside aria-label={embedded ? '文章运行列表' : '按 Project 分组的运行列表'} className={`${embedded ? 'w-72' : 'w-80'} shrink-0 overflow-y-auto border-r border-slate-700 bg-slate-800/40`}>
        {embedded ? <><div className="p-3 text-xs text-slate-400">{list.total} 条记录 · 本篇文章的关联记录</div>{runList}</> : <>
          <div className="p-3 text-xs text-slate-400">{groups.total} 个分组 · {groups.trace_total} 条记录（共享任务可关联多篇）</div>
          {groupError && <p role="alert" className="p-3 text-red-400">{groupError}</p>}
          {!groups.items.length && !groupError && <p className="p-3 text-sm text-slate-400">暂无匹配的文章或运行记录。</p>}
          {visibleGroups.map(group => <div key={group.project_id} data-testid="trace-project-group" className="border-b border-slate-600">
            <button aria-expanded={activeGroup?.project_id === group.project_id} title={`${group.project_name}\n${group.project_id}`}
              onClick={() => toggleGroup(group)} className={`w-full text-left p-3 ${activeGroup?.project_id === group.project_id ? 'bg-slate-700/70' : 'hover:bg-slate-800'}`}>
              <div className="text-sm font-medium flex gap-2"><span>{activeGroup?.project_id === group.project_id ? '▾' : '▸'}</span><span className="line-clamp-3 break-words">{group.project_name}</span></div>
              <div className="text-xs text-slate-400 mt-1 pl-5">{group.trace_count} 条记录{group.latest_at && ` · 最近 ${when(group.latest_at)}`}</div>
            </button>
            {activeGroup?.project_id === group.project_id && <div className="ml-3 border-l border-slate-600">{runList}</div>}
          </div>)}
          {groups.total > 100 && <div className="flex gap-2 p-3">
            <button className={button} disabled={groupOffset === 0} onClick={() => setGroupOffset(value => Math.max(0, value - 100))}>上一页文章</button>
            <button className={button} disabled={groupOffset + 100 >= groups.total} onClick={() => setGroupOffset(value => value + 100)}>下一页文章</button>
          </div>}
        </>}
      </aside>
      <section className="w-72 shrink-0 overflow-y-auto border-r border-slate-700">
        {loading && <p className="p-3 text-slate-400">正在读取…</p>}
        {detailError && <p role="alert" className="p-3 text-red-400">{detailError}</p>}
        {!id && <p className="p-3 text-sm text-slate-400">{embedded || activeGroup ? '选择一次运行查看事件。' : '先展开一篇文章，再选择运行记录。'}</p>}
        {trace && <>
          <button onClick={() => setNodeId('root')} className={`w-full text-left p-3 border-b border-slate-700 ${nodeId === 'root' ? 'bg-teal-900/50' : ''}`}>
            <div className="font-medium">{trace.stage_label || trace.processor_name || trace.agent_name || 'Run'}</div>
            <div className="mt-2"><RecordBadge trace={trace} /></div>
            <div className="text-xs text-slate-400 mt-1">{trace.status} · {trace.event_count} 个事件</div>
          </button>
          {nodes.map((node, index) => <button key={node.id} onClick={() => setNodeId(node.id)} className={`w-full text-left pl-6 pr-3 py-2 border-b border-slate-800 ${nodeId === node.id ? 'bg-teal-900/50' : 'hover:bg-slate-800'}`}>
            <div className="text-xs text-slate-400">{index + 1} · {node.kind}</div><div className="text-sm break-all">{node.name}</div>
          </button>)}
        </>}
      </section>
      <section className="flex-1 min-w-0 overflow-auto p-4">
        {trace?.record_kind_description && <p className="text-xs text-slate-400 mb-3">{trace.record_kind_description}</p>}
        {trace?.parent_trace_id && <button className={`${button} mb-3`} onClick={() => choose(trace.parent_trace_id!)}>查看上级运行</button>}
        {list.items.filter(item => item.parent_trace_id === trace?.trace_id).map(item => <button key={item.trace_id} className={`${button} mb-3 mr-2`} onClick={() => choose(item.trace_id)}>查看 Agent：{item.agent_name || item.trace_id}</button>)}
        {trace?.notice && <p className="text-xs text-amber-300 mb-3">{trace.notice}</p>}
        {trace && !trace.finished_at && trace.source === 'agent' && <p className="text-xs text-slate-400 mb-3">尚未记录结束事件：可能仍在运行，也可能因进程退出而中断。</p>}
        {trace?.error !== undefined && trace.error !== null && <pre className="text-xs text-red-400 whitespace-pre-wrap mb-3">{display(trace.error)}</pre>}
        {selected && <>
          <h3 className="font-semibold break-all">{selected.name}</h3>
          <div className="text-xs text-slate-400 my-2 break-all">{selected.kind}{selected.callId && ` · Call ID: ${selected.callId}`}{selected.time && ` · ${when(selected.time)}`}</div>
          <div className="flex gap-2 mb-4"><button className={`${button} ${tab === 'io' ? 'text-teal-300' : ''}`} onClick={() => setTab('io')}>输入 / 输出</button><button className={`${button} ${tab === 'raw' ? 'text-teal-300' : ''}`} onClick={() => setTab('raw')}>原始事件 JSON</button></div>
          {tab === 'raw' ? <pre className="text-xs whitespace-pre-wrap break-words font-mono">{display(selected.raw)}</pre> : <>
            <h4 className="text-sm text-slate-400 mb-2">输入</h4><pre className="text-xs whitespace-pre-wrap break-words bg-slate-800 p-3 rounded mb-5">{display(selected.input)}</pre>
            <h4 className="text-sm text-slate-400 mb-2">输出</h4><pre className="text-xs whitespace-pre-wrap break-words bg-slate-800 p-3 rounded">{display(selected.output)}</pre>
          </>}
        </>}
      </section>
    </div>
  </div>
}
