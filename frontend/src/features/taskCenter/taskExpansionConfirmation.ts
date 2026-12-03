import type { TaskCardActions } from './TaskCardFooter'
import type { TaskCardModel } from './taskCardModel'

type ResumeMutation = {
  mutate: (runId: string) => void
  isPending: boolean
  variables?: string
}

export function expansionConfirmationActions(
  card: TaskCardModel,
  resume: ResumeMutation
): Pick<TaskCardActions, 'onConfirm' | 'confirmPending'> {
  return {
    onConfirm: (id) => resume.mutate(id),
    confirmPending: resume.isPending && resume.variables === card.id,
  }
}
