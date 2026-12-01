import { useEffect, useMemo } from 'react'
import { Button, Radio } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api'
import type { MaterialListResponse } from '../../types'
import { fetchPackageShareProvenance } from '../../api/runExpansionApi'
import { toErrorMessage } from '../../lib/queryError'
import { collectSourcePages } from '../sharedResources/sharedResourceSource'
import styles from './RunExpansionDialog.module.css'

export type SharedPackageOption = {
  materialId: string
  sourceWorkspaceId: string
  sourcePackageId: number
  generation: number
  createdAt: string | null
}

export function RunExpansionSourcePanel({
  workspaceId,
  selectedId,
  onSelect,
}: {
  workspaceId: string
  selectedId: string
  onSelect: (materialId: string) => void
}) {
  const materialsQuery = useQuery({
    queryKey: ['run-expansion-materials', workspaceId],
    queryFn: ({ signal }) =>
      collectSourcePages(async (offset) => {
        const page = await api<MaterialListResponse>(
          `/api/workspaces/${encodeURIComponent(workspaceId)}/materials?limit=50&offset=${offset}`,
          { signal }
        )
        return { items: page.materials, total: page.total }
      }),
  })
  const candidates = useMemo(
    () =>
      (materialsQuery.data ?? []).filter(
        (material) =>
          material.status === 'ready' &&
          /^package-\d+-share-\d+\.json$/.test(material.filename)
      ),
    [materialsQuery.data]
  )
  const candidateKey = candidates.map((material) => material.id).join(',')
  const sharesQuery = useQuery({
    queryKey: ['run-expansion-shared-packages', workspaceId, candidateKey],
    queryFn: async ({ signal }) => {
      const nested = await Promise.all(
        candidates.map(async (material): Promise<SharedPackageOption[]> => {
          const response = await fetchPackageShareProvenance(
            workspaceId,
            material.id,
            signal
          )
          const provenance = response.provenances.find(
            (item) => item.source_kind === 'package_share_manifest'
          )
          if (!provenance) return []
          return [
            {
              materialId: material.id,
              sourceWorkspaceId: provenance.source_workspace_id,
              sourcePackageId: Number(provenance.details.source_package_id),
              generation: Number(provenance.source_version),
              createdAt: provenance.created_at ?? null,
            },
          ]
        })
      )
      return nested
        .flat()
        .sort((a, b) => (b.createdAt ?? '').localeCompare(a.createdAt ?? ''))
    },
    enabled: candidates.length > 0,
  })
  const options = useMemo(
    () => (candidates.length === 0 ? [] : (sharesQuery.data ?? [])),
    [candidates.length, sharesQuery.data]
  )
  const loading =
    materialsQuery.isLoading || (candidates.length > 0 && sharesQuery.isLoading)
  const error = materialsQuery.error ?? sharesQuery.error

  useEffect(() => {
    onSelect('')
  }, [onSelect, workspaceId])

  useEffect(() => {
    if (loading || error) return
    if (
      selectedId &&
      !options.some((option) => option.materialId === selectedId)
    ) {
      onSelect('')
      return
    }
    if (!selectedId && options.length === 1) onSelect(options[0].materialId)
  }, [error, loading, onSelect, options, selectedId])

  return (
    <section className={styles.section} aria-labelledby="shared-package-title">
      <h3 className={styles.sectionTitle} id="shared-package-title">
        共享包
      </h3>
      <p className={styles.sectionHint}>
        选择一个已接收的共享包；冻结字节与来源会在提交时再次校验。
      </p>
      {loading && <p className={styles.status}>正在读取可用共享包…</p>}
      {error && (
        <>
          <p className={styles.error} role="alert">
            共享包读取失败：{toErrorMessage(error)}
          </p>
          <div>
            <Button
              variant="outlined"
              size="small"
              disabled={materialsQuery.isFetching || sharesQuery.isFetching}
              onClick={() => {
                void (async () => {
                  if (materialsQuery.isError) await materialsQuery.refetch()
                  if (sharesQuery.isError) await sharesQuery.refetch()
                })()
              }}
            >
              重新加载共享包
            </Button>
          </div>
        </>
      )}
      {!loading && !error && options.length === 0 && (
        <p className={styles.status}>
          暂无可用共享包。请先在来源 Workspace 的发布包中使用 Share to
          Workspace。
        </p>
      )}
      <div className={styles.sourceList}>
        {options.map((option) => {
          const selected = option.materialId === selectedId
          return (
            <label
              className={styles.sourceOption}
              data-selected={selected}
              key={option.materialId}
            >
              <Radio
                size="small"
                checked={selected}
                onChange={() => onSelect(option.materialId)}
                inputProps={{
                  'aria-label': `来源 ${option.sourceWorkspaceId} 发布包 ${option.sourcePackageId}`,
                }}
              />
              <span className={styles.sourceText}>
                <span>发布包 #{option.sourcePackageId}</span>
                <span className={styles.sourceMeta}>
                  来自 {option.sourceWorkspaceId} · 第 {option.generation}{' '}
                  次接收
                </span>
              </span>
            </label>
          )
        })}
      </div>
    </section>
  )
}
