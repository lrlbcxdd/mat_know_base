import { create } from 'zustand'
import type { Page } from '../types'

interface UiState {
  page: Page
  setPage: (page: Page) => void
}

export const useUiStore = create<UiState>(set => ({
  page: new URLSearchParams(location.search).get('page') === 'costs' ? 'costs' : new URLSearchParams(location.search).get('page') === 'bench' ? 'bench' : new URLSearchParams(location.search).get('page') === 'projects' ? 'projects' : new URLSearchParams(location.search).get('page') === 'traces' ? 'traces' : 'assistant',
  setPage: page => {
    const url = new URL(location.href)
    if (page === 'traces' || page === 'bench' || page === 'costs') url.searchParams.set('page', page)
    else { url.searchParams.delete('page'); url.searchParams.delete('trace_id'); url.searchParams.delete('project_id'); url.searchParams.delete('tab'); url.searchParams.delete('version_id') }
    if (page !== 'bench' && page !== 'costs') { url.searchParams.delete('version_id'); url.searchParams.delete('eval_run_id'); url.searchParams.delete('bench_run_id') }
    history.replaceState(null, '', url)
    set({ page })
  },
}))
