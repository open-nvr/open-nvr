import { useEffect, useState } from 'react'

/**
 * Pages a list that is already loaded whole (roles, groups, a log the
 * server returns in one go): the slice to render plus the props for
 * <Pagination>. Clamps the page when the list shrinks under it (a filter
 * typed, a row deleted), so the view never sits on an empty page 4 of 2.
 */
export function useClientPager<T>(rows: T[], initialPageSize = 25) {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(initialPageSize)
  const pages = Math.max(1, Math.ceil(rows.length / pageSize))
  const current = Math.min(page, pages)
  useEffect(() => { if (page > pages) setPage(pages) }, [page, pages])
  const start = (current - 1) * pageSize
  const slice = rows.slice(start, start + pageSize)
  return {
    slice,
    reset: () => setPage(1),
    props: {
      page: current,
      pageSize,
      total: rows.length,
      rowCount: slice.length,
      onPageChange: setPage,
      onPageSizeChange: (n: number) => { setPageSize(n); setPage(1) },
    },
  }
}
