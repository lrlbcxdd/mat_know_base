import { useId } from 'react'

type RateKey = 'macro_f1' | 'precision' | 'recall' | 'f1' | 'full_hit_rate' | 'exact_accuracy'
type Summary = Partial<Record<RateKey, number>> & { official?: boolean }

interface Series {
  label: string
  runId: string
  summary?: Summary
}

interface Props {
  current: Series
  reference: Series
}

const baseMetrics: { key: RateKey; label: string }[] = [
  { key: 'precision', label: 'Precision（P）' },
  { key: 'recall', label: 'Recall（R）' },
  { key: 'f1', label: 'F1' },
  { key: 'full_hit_rate', label: '核心全命中率' },
  { key: 'exact_accuracy', label: '论文完全正确率' },
]

function validRate(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1 ? value : null
}

const percent = (value: number | null) => value === null ? '—' : `${(value * 100).toFixed(2)}%`

export default function BenchComparisonChart({ current, reference }: Props) {
  const id = useId()
  const series = [
    { ...current, name: '当前结果', color: '#2dd4bf' },
    { ...reference, name: '所选对照', color: '#818cf8' },
  ]
  const metrics = current.summary?.macro_f1 != null
    ? [{key:'macro_f1' as const,label:'Macro-F1'}, ...baseMetrics.map(m => m.key === 'f1' ? {...m,label:'Micro-F1'} : m)]
    : baseMetrics
  const provisional = series.some(s => s.summary?.official !== true)
  const hasMissing = series.some(s => metrics.some(m => validRate(s.summary?.[m.key]) === null))
  const description = '纵轴统一为0%到100%，数值越高越好。' + series.map(s =>
    `${s.name}：${s.label}；` + metrics.map(m => `${m.label} ${percent(validRate(s.summary?.[m.key]))}`).join('，'),
  ).join('。')
  const baseline = 256
  const plotHeight = 210

  return <figure className="mt-4 rounded-lg border border-slate-700 bg-slate-900/60 p-4" aria-labelledby={`${id}-heading`}>
    <h3 id={`${id}-heading`} className="font-medium">性能对比柱状图</h3>
    <div className="mt-3 grid gap-3 text-sm md:grid-cols-2">
      {series.map(s => <div key={s.name} className="flex min-w-0 items-start gap-2">
        <span aria-hidden="true" className="mt-1 h-3 w-3 shrink-0 rounded-sm" style={{ backgroundColor: s.color }} />
        <div className="min-w-0"><p className="font-medium" style={{ color: s.color }}>{s.name}</p>
          <p className="break-words text-xs text-slate-400">{s.label} · {s.runId.slice(0, 8)}</p>
        </div>
      </div>)}
    </div>
    {provisional && <p className="mt-3 text-sm text-amber-300">含暂定结果：请结合评测覆盖率及待复核题目查看，暂不作为正式性能结论。</p>}
    <div className="mt-2 overflow-x-auto" role="region" aria-label="性能对比图，窄屏可横向滚动" tabIndex={0}>
      <svg viewBox="0 0 800 320" className="block w-full min-w-[660px]" role="img" aria-labelledby={`${id}-title ${id}-description`}>
        <title id={`${id}-title`}>当前结果与所选对照的性能指标</title>
        <desc id={`${id}-description`}>{description}</desc>
        <text x="48" y="23" textAnchor="end" fill="#94a3b8" fontSize="12">%</text>
        {[0, 20, 40, 60, 80, 100].map(tick => {
          const y = baseline - plotHeight * tick / 100
          return <g key={tick}>
            <line x1="60" x2="782" y1={y} y2={y} stroke="#475569" strokeOpacity={tick === 0 ? 1 : .55} />
            <text x="48" y={y + 4} textAnchor="end" fill="#94a3b8" fontSize="12">{tick}</text>
          </g>
        })}
        {metrics.map((metric, index) => {
          const center = 60 + (index + 0.5) * 720 / metrics.length
          return <g key={metric.key}>
            {series.map((s, seriesIndex) => {
              const value = validRate(s.summary?.[metric.key])
              const height = value === null ? 0 : value * plotHeight
              const x = center + (seriesIndex === 0 ? -43 : 5)
              const label = `${s.name} · ${s.label} · ${metric.label}：${percent(value)}`
              return <g key={s.name}>
                <rect x={x} y={baseline - height} width="38" height={height} rx="3" fill={s.color}>
                  <title>{label}</title>
                </rect>
                <text x={x + 19} y={baseline - height - 9} textAnchor="middle" fill={s.color} fontSize="11" fontWeight="600">
                  {percent(value)}
                </text>
              </g>
            })}
            <text x={center} y="284" textAnchor="middle" fill="#cbd5e1" fontSize="12">{metric.label}</text>
          </g>
        })}
      </svg>
    </div>
    <figcaption className="text-xs text-slate-400">同一题集下比较，纵轴固定为 0–100%；柱顶显示实际百分比。{hasMissing && ' 缺失或异常指标显示为“—”，不按 0% 绘制。'}</figcaption>
  </figure>
}
