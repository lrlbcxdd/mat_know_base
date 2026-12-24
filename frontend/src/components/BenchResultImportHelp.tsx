export function downloadResultJson(value: unknown, filename: string) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = filename; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function predictionTemplate(versionId: string, cases: { case_id: string; title: string; method?: string }[]) {
  return {
    schema_version: '1', version_id: versionId, stage: 'external', source_label: '待填写：Agent / 模型 / 版本',
    predictions: cases.map(c => ({
      case_id: c.case_id, status: 'INTERRUPTED', [c.method === 'ionic_conductivity_v1' ? 'measurements' : 'templates']: [],
      error: '待填写：请替换为该篇实际提取结果及状态。', provenance: { title: c.title },
    })),
  }
}

const example = {
  case_id: '使用下载模板中的实际 case_id', status: 'COMPLETED',
  templates: [{ template_name: '示例肽（虚构）', sequence: 'ACDE', normalized_sequence: 'ACDE', notes: '保留原始提取记录的说明和其他字段。' }],
  error: null, provenance: { model: '实际模型标识' },
}

export default function BenchResultImportHelp({ versionId, cases }: { versionId: string; cases: { case_id: string; title: string; method?: string }[] }) {
  const ionic = cases[0]?.method === 'ionic_conductivity_v1'
  const ionicExample = {case_id:'使用实际编号',status:'COMPLETED',measurements:[{
    composition:'LiF', temperature:'10', conductivity:0.01, conductivity_type:'total',
    total_conductivity:0.01, bulk_conductivity:null, value_basis:'measured',
    source:'Table A', sample_condition:'示例试样', notes:'虚构示例',
  }]}
  return <div className="mb-4 space-y-3 rounded border border-slate-600 p-3 text-sm">
    <div className="flex flex-wrap items-center gap-3">
      <button className="rounded bg-slate-700 px-3 py-2 hover:bg-slate-600 disabled:opacity-40" disabled={!versionId || !cases.length} onClick={() => downloadResultJson(predictionTemplate(versionId, cases), `bench-results-template-${versionId}.json`)}>下载当前题集的结果 JSON 模板（{cases.length} 篇）</button>
      <span className="text-xs text-slate-400">仅生成文件，不导入、不评分、不调用模型。</span>
    </div>
    <p className="text-xs leading-relaxed text-slate-400">外层格式统一；模板自动填入当前版本 ID、全部题目 ID 和论文标题，不含 GT。不同 Bench 的具体答案字段按其评测要求填写。不能把评分报告 JSON 直接当作结果包导入。</p>
    <details>
      <summary className="cursor-pointer text-teal-300">格式说明与单篇填写示例</summary>
      <ol className="my-3 list-decimal space-y-2 pl-5 text-xs leading-relaxed text-slate-300">
        <li>保留 schema_version、version_id 和全部 case_id，每题恰好一条，不能漏题或重复。填写 source_label 标明 Agent／模型／版本；stage 可填 initial、final 或 external。</li>
        {ionic ? <><li>保留每篇的 measurements 数组和原始字段。温度用摄氏数值字符串或 RT，电导率统一为 S/cm。</li>
          <li>成功时填写 COMPLETED 并清空 error。确认无合格结果时保留空数组。失败时标明 FAILED 及原因。导入后点击仅 Eval 评分。</li></> : <>
        <li>在 predictions 中填入每篇完整的 templates 数组。各条记录保留全部原始字段，尤其名称、sequence、normalized_sequence 和 notes，不把 functional_modules 混入。</li>
        <li>模板初始状态是 INTERRUPTED（待填写），防止未填结果被当作成功。正常完成改为 COMPLETED 并清空 error；确认未提取到模板时使用 COMPLETED 和 templates: []。不相关为 NOT_RELEVANT；失败可用 FAILED、CANCELLED 或 INTERRUPTED，并在 error 写明原因。</li>
        <li>没有序列的名称型模板仍作为一条完整对象保留，不补造序列；组合关系保留在原字段与 notes 中，供既定 Judge 判断。</li>
        <li>导入只保存结果包，格式由后端校验；选择结果包并点击“仅 Eval”才启动评分，LLM Judge 可能产生费用。导入后不会自动重跑提取。</li></>}
      </ol>
      <p className="mb-2 text-xs text-amber-300">以下仅为一条 prediction 的虚构示例；上传时使用下载模板的完整外层结构与真实提取结果。</p>
      <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded bg-slate-950 p-3 text-xs text-slate-300">{JSON.stringify(ionic ? ionicExample : example, null, 2)}</pre>
    </details>
  </div>
}
