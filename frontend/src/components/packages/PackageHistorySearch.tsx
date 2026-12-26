import {
  Alert,
  Button,
  IconButton,
  InputAdornment,
  TextField,
} from '@mui/material'
import { Close } from '@mui/icons-material'
import type { usePackageHistoryEntriesQuery } from './usePackageHistoryEntriesQuery'
import { toErrorMessage } from '../../lib/queryError'
import styles from './PackageIdentity.module.css'

export function PackageHistorySearch({
  search,
  count,
}: {
  search: ReturnType<typeof usePackageHistoryEntriesQuery>['search']
  count: number
}) {
  return (
    <>
      <div className={styles.searchTools}>
        <TextField
          className={styles.searchField}
          size="small"
          type="search"
          label="按 #编号或批次名检索"
          placeholder="例如 #42 或 春季课程"
          value={search.query}
          onChange={(event) => search.setQuery(event.target.value)}
          inputProps={{ 'aria-label': '按发布包编号或批次名检索' }}
          InputProps={{
            endAdornment: search.query ? (
              <InputAdornment position="end">
                <IconButton
                  aria-label="清空包检索"
                  size="small"
                  onClick={() => search.setQuery('')}
                >
                  <Close fontSize="small" />
                </IconButton>
              </InputAdornment>
            ) : undefined,
          }}
        />
        <span className={styles.resultCount} role="status">
          {search.activeQuery
            ? `${count} 个已加载匹配项`
            : `${count} 个已加载发布包`}
        </span>
      </div>
      {search.loadMoreError !== null && (
        <Alert
          severity="error"
          action={
            <Button color="inherit" onClick={() => void search.loadMore()}>
              重试
            </Button>
          }
        >
          加载更多失败：{toErrorMessage(search.loadMoreError)}
        </Alert>
      )}
      {search.nextCursor && (
        <div className={styles.pagination}>
          <Button
            variant="outlined"
            onClick={() => void search.loadMore()}
            disabled={search.loadingMore}
          >
            {search.loadingMore ? '正在加载…' : '加载更多'}
          </Button>
        </div>
      )}
    </>
  )
}
