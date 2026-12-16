import { StudioChatWorkspaceView } from './StudioChatWorkspaceView'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'

export function StudioChatAccessView(
  props: Parameters<typeof StudioChatWorkspaceView>[0]
) {
  const access = useStudioWorkspaceAccess()
  return (
    <StudioChatWorkspaceView
      {...props}
      readOnly={props.memberMode && access.homeRole === 'viewer'}
    />
  )
}
