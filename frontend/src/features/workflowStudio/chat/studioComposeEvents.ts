export const STUDIO_COMPOSE_EVENT = 'studio-agent-compose'

export function requestStudioCompose(text: string) {
  window.dispatchEvent(new CustomEvent(STUDIO_COMPOSE_EVENT, { detail: text }))
}
