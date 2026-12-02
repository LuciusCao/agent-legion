import type { WorkflowNodeRecord } from '../../types'

export interface ReleaseManifestGroup {
  key: string
  label: string
  nodeKey: string | null
  artifactNames: string[]
}

export function normalizeArtifactNames(names: string[]): string[] {
  return Array.from(new Set(names.filter(Boolean))).sort()
}

export function sameArtifactNames(a: string[], b: string[]): boolean {
  const left = normalizeArtifactNames(a)
  const right = normalizeArtifactNames(b)
  return (
    left.length === right.length && left.every((name, i) => name === right[i])
  )
}

export function groupReleaseManifestArtifacts(
  nodes: WorkflowNodeRecord[],
  artifactNames: string[]
): ReleaseManifestGroup[] {
  const remaining = new Set(normalizeArtifactNames(artifactNames))
  const groups: ReleaseManifestGroup[] = []
  for (const node of nodes) {
    const names = normalizeArtifactNames(node.outputs ?? []).filter((name) =>
      remaining.has(name)
    )
    if (names.length === 0) continue
    names.forEach((name) => remaining.delete(name))
    groups.push({
      key: node.key,
      label: node.label || node.key,
      nodeKey: node.key,
      artifactNames: names,
    })
  }
  if (remaining.size > 0) {
    groups.push({
      key: '__undeclared__',
      label: '未在当前工作流声明',
      nodeKey: null,
      artifactNames: normalizeArtifactNames(Array.from(remaining)),
    })
  }
  return groups
}
