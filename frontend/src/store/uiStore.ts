import { create } from 'zustand'
import type { Page } from '../types'

interface UiState {
  page: Page
  setPage: (page: Page) => void
}

export const useUiStore = create<UiState>(set => ({
  page: new URLSearchParams(location.search).get('page') === 'projects' ? 'projects' : new URLSearchParams(location.search).get('page') === 'traces' ? 'traces' : 'assistant',
  setPage: page => {
    const url = new URL(location.href)
    if (page === 'traces') url.searchParams.set('page', 'traces')
    else { url.searchParams.delete('page'); url.searchParams.delete('trace_id'); url.searchParams.delete('project_id'); url.searchParams.delete('tab') }
    history.replaceState(null, '', url)
    set({ page })
  },
}))
