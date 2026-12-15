import {
  createContext,
  useCallback,
  useContext,
  useState,
  type ReactNode,
} from 'react'
import { useQuery } from '@tanstack/react-query'
import { fetchStudioAccessibleWorkspaces } from '../../../api/studioAgentWorkspace'
import type { StudioChatSessionRecord } from './studioChatApi'
import { useStudioHomeSwitch } from './useStudioHomeSwitch'
import {
  buildStudioWorkspaceAccess,
  type StudioWorkspaceAccess,
} from './studioWorkspaceAccessValue'

export type { StudioWorkspaceAccess } from './studioWorkspaceAccessValue'

const Context = createContext<StudioWorkspaceAccess | null>(null)

export function StudioWorkspaceAccessProvider({
  workspaceId,
  defer = false,
  session = null,
  onHomeSwitched = () => false,
  children,
}: {
  workspaceId: string
  defer?: boolean
  session?: StudioChatSessionRecord | null
  onHomeSwitched?: (session: StudioChatSessionRecord) => boolean
  children: ReactNode
}) {
  const [activeConfirmationId, setActiveConfirmationId] = useState<
    string | null
  >(null)
  const [enabled, setEnabled] = useState(!defer)
  const query = useQuery({
    queryKey: [
      'studio-chat-accessible-workspaces',
      workspaceId,
      session?.id ?? null,
      session?.home_generation ?? 0,
    ],
    queryFn: ({ signal }) =>
      fetchStudioAccessibleWorkspaces(workspaceId, signal, session?.id),
    enabled,
    placeholderData: (previous) => previous,
    refetchOnWindowFocus: false,
    retry: false,
  })
  const { data, error, isError, isLoading, isFetching, refetch } = query
  const refresh = useCallback(() => refetch(), [refetch])
  const homeSwitch = useStudioHomeSwitch({
    workspaceId,
    session,
    onApplied: onHomeSwitched,
    refresh: () => void refresh(),
  })
  const value = buildStudioWorkspaceAccess({
    workspaceId,
    session,
    data,
    error,
    isError,
    isLoading,
    isFetching,
    enabled,
    activeConfirmationId,
    homeSwitch,
    refresh,
    enableDiscovery: () => setEnabled(true),
    setActiveConfirmationId,
  })

  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useOptionalStudioWorkspaceAccess(): StudioWorkspaceAccess | null {
  return useContext(Context)
}

export function useStudioWorkspaceAccess(): StudioWorkspaceAccess {
  const value = useContext(Context)
  if (!value) {
    throw new Error('Studio workspace access provider is missing')
  }
  return value
}
