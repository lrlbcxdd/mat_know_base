import client from './client'

export type BenchRow = { id: string; state: string; revision: number; [key: string]: any }
export const benchApi = {
  list: (includeArchived = false) => client.get<BenchRow[]>('/benchmarks', { params: { include_archived: includeArchived } }).then(r => r.data),
  create: (name: string) => client.post<BenchRow>('/benchmarks', { name }).then(r => r.data),
  versions: (id: string, includeArchived = false) => client.get<BenchRow[]>(`/benchmarks/${id}/versions`, { params: { include_archived: includeArchived } }).then(r => r.data),
  version: (id: string) => client.get<BenchRow>(`/bench-versions/${id}`).then(r => r.data),
  createVersion: (id: string, manifest: unknown) => client.post<BenchRow>(`/benchmarks/${id}/versions`, manifest).then(r => r.data),
  updateVersion: (id: string, manifest: unknown, revision: number) => client.put<BenchRow>(`/bench-versions/${id}`, { manifest, revision }).then(r => r.data),
  validate: (id: string) => client.get(`/bench-versions/${id}/validate`).then(r => r.data),
  publish: (id: string) => client.post(`/bench-versions/${id}/publish`).then(r => r.data),
  upload: (file: File) => { const body = new FormData(); body.append('file', file); return client.post('/bench-documents', body).then(r => r.data) },
  projectDocuments: (id: string) => client.post(`/bench-projects/${encodeURIComponent(id)}/documents`).then(r => r.data),
  bundles: (id: string, includeArchived = false) => client.get<BenchRow[]>(`/bench-versions/${id}/bundles`, { params: { include_archived: includeArchived } }).then(r => r.data),
  bundle: (id: string) => client.get<BenchRow>(`/bench-bundles/${id}`).then(r => r.data),
  importBundle: (id: string, data: unknown) => client.post<BenchRow>(`/bench-versions/${id}/bundles`, data).then(r => r.data),
  inferRuns: (id: string, includeArchived = false) => client.get<BenchRow[]>(`/bench-versions/${id}/infer-runs`, { params: { include_archived: includeArchived } }).then(r => r.data),
  infer: (id: string, agent: unknown) => client.post<BenchRow>(`/bench-versions/${id}/infer-runs`, { agent, request_key: crypto.randomUUID() }).then(r => r.data),
  inferRun: (id: string) => client.get<BenchRow>(`/bench-infer-runs/${id}`).then(r => r.data),
  retry: (id: string) => client.post<BenchRow>(`/bench-infer-runs/${id}/retry`).then(r => r.data),
  evalRuns: (id: string, includeArchived = false) => client.get<BenchRow[]>(`/bench-versions/${id}/eval-runs`, { params: { include_archived: includeArchived } }).then(r => r.data),
  archive: (kind: string, id: string, archived: boolean) => client.post<BenchRow>(`/bench-records/${kind}/${id}/archive`, { archived }).then(r => r.data),
  evaluate: (id: string, model: string, reuse: boolean, thinking: 'enabled' | 'disabled' = 'enabled') => client.post<BenchRow>(`/bench-bundles/${id}/eval-runs`, { spec: { model, reuse_judge: reuse, thinking, reasoning_effort: 'high', max_tokens: thinking === 'enabled' ? 8192 : 3000 }, request_key: crypto.randomUUID() }).then(r => r.data),
  evalRun: (id: string) => client.get<BenchRow>(`/bench-eval-runs/${id}`).then(r => r.data),
  caseResult: (id: string, caseId: string) => client.get(`/bench-eval-runs/${id}/cases/${encodeURIComponent(caseId)}`).then(r => r.data),
  cancel: (kind: 'infer' | 'eval', id: string) => client.post(`/bench-${kind}-runs/${id}/cancel`).then(r => r.data),
  compare: (left: string, right: string) => client.get('/bench-comparison', { params: { left, right } }).then(r => r.data),
  download: async (id: string, format: 'json' | 'xlsx') => {
    const result = await client.get(`/bench-eval-runs/${id}/export`, { params: { format }, responseType: 'blob' })
    const url = URL.createObjectURL(result.data)
    const link = document.createElement('a'); link.href = url; link.download = `bench-${id}.${format}`; link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  },
}
