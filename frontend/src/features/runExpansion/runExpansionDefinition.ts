import { load } from 'js-yaml'

export type RunExpansionDeclaration = {
  node: string
  artifact: string
}

type RunExpansionCarrier = {
  node?: unknown
  artifact?: unknown
}

type WorkflowNode = {
  type?: unknown
  run_expansion?: unknown
  text_input?: unknown
}

function declarationOf(raw: unknown): RunExpansionDeclaration | null {
  if (raw == null || typeof raw !== 'object') return null
  const carrier = raw as RunExpansionCarrier
  return typeof carrier.node === 'string' &&
    carrier.node.length > 0 &&
    typeof carrier.artifact === 'string' &&
    carrier.artifact.length > 0
    ? { node: carrier.node, artifact: carrier.artifact }
    : null
}

export function parseRunExpansionDeclaration(
  definitionYaml: string | null | undefined
): RunExpansionDeclaration | null {
  if (!definitionYaml) return null
  try {
    const document = load(definitionYaml) as {
      nodes?: Record<string, WorkflowNode>
    } | null
    const start = Object.values(document?.nodes ?? {}).find(
      (node) => node.type === 'start'
    )
    const direct = declarationOf(start?.run_expansion)
    if (direct) return direct
    const textInput = start?.text_input
    return textInput != null && typeof textInput === 'object'
      ? declarationOf((textInput as WorkflowNode).run_expansion)
      : null
  } catch {
    return null
  }
}
