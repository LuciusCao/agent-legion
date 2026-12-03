import { readFileSync } from 'node:fs'
import { expect, type Page } from '@playwright/test'
import yaml from 'js-yaml'
import type { components } from '../src/generated/api'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
const EXAMPLE_ROOT = new URL(
  '../../examples/artifact-handoff/',
  import.meta.url
)

type RunCreateResponse = components['schemas']['RunCreateResponse']
type JobDetailResponse = components['schemas']['JobDetailResponse']
type JobsResponse = components['schemas']['JobsResponse']
type ArtifactResponse = components['schemas']['ArtifactResponse']

function exampleFile(name: string): string {
  return readFileSync(new URL(name, EXAMPLE_ROOT), 'utf8')
}

export async function publishExampleWorkflow(
  page: Page,
  workspaceId: string,
  kind: 'source' | 'target'
): Promise<void> {
  const definition = yaml.load(exampleFile(`${kind}-workflow.yaml`)) as {
    key: string
    label: string
  }
  definition.key = workspaceId
  definition.label = `Artifact handoff ${kind} ${workspaceId}`
  const codeByNode =
    kind === 'source'
      ? { produce: exampleFile('produce.py') }
      : {
          prepare: exampleFile('prepare.py'),
          consume: exampleFile('consume.py'),
        }
  for (const [nodeKey, code] of Object.entries(codeByNode)) {
    const draft = await page.request.put(
      `/api/workspaces/${workspaceId}/nodes/${nodeKey}/code`,
      {
        headers: CSRF_HEADERS,
        data: { code, change_note: `Publish ${nodeKey} example` },
      }
    )
    expect(draft.ok()).toBeTruthy()
    const draftBody = (await draft.json()) as { code_hash: string }
    const published = await page.request.post(
      `/api/workspaces/${workspaceId}/nodes/${nodeKey}/code/publish`,
      { headers: CSRF_HEADERS, data: { expected_hash: draftBody.code_hash } }
    )
    expect(published.ok()).toBeTruthy()
  }
  const workflow = await page.request.post(
    `/api/workspaces/${workspaceId}/workflow-drafts/publish`,
    { headers: CSRF_HEADERS, data: { definition_yaml: yaml.dump(definition) } }
  )
  expect(workflow.ok()).toBeTruthy()
  const result = (await workflow.json()) as { valid: boolean; errors: string[] }
  expect(result.errors).toEqual([])
  expect(result.valid).toBe(true)
}

export async function resumeWorkspace(
  page: Page,
  workspaceId: string
): Promise<void> {
  const response = await page.request.post(
    `/api/worker/resume?workspace_id=${workspaceId}`,
    { headers: CSRF_HEADERS }
  )
  expect(response.ok()).toBeTruthy()
}

export async function createTextJob(
  page: Page,
  workspaceId: string,
  filename: string,
  content: string
): Promise<string> {
  const response = await page.request.post(
    `/api/workspaces/${workspaceId}/runs`,
    {
      headers: CSRF_HEADERS,
      data: { items: [{ type: 'text', filename, content }] },
    }
  )
  expect(response.ok()).toBeTruthy()
  const run = (await response.json()) as RunCreateResponse
  expect(run.job_ids).toHaveLength(1)
  return run.job_ids[0]
}

export async function waitForJobStatus(
  page: Page,
  jobId: string,
  status = 'completed',
  timeout = 120_000
): Promise<JobDetailResponse> {
  let detail: JobDetailResponse | undefined
  await expect(async () => {
    const response = await page.request.get(`/api/jobs/${jobId}`)
    expect(response.ok()).toBeTruthy()
    detail = (await response.json()) as JobDetailResponse
    expect(detail.job.status).toBe(status)
  }).toPass({ timeout, intervals: [500, 1_000, 2_000, 5_000] })
  return detail!
}

export async function listRunJobs(
  page: Page,
  workspaceId: string,
  runId: string
): Promise<JobsResponse['jobs']> {
  const response = await page.request.get(
    `/api/workspaces/${workspaceId}/jobs?run_id=${encodeURIComponent(runId)}&limit=100`
  )
  expect(response.ok()).toBeTruthy()
  return ((await response.json()) as JobsResponse).jobs
}

export async function readJsonArtifact(
  page: Page,
  jobId: string,
  name: string
): Promise<Record<string, unknown>> {
  const response = await page.request.get(
    `/api/jobs/${jobId}/artifacts/${encodeURIComponent(name)}`
  )
  expect(response.ok()).toBeTruthy()
  const artifact = (await response.json()) as ArtifactResponse
  return JSON.parse(artifact.content) as Record<string, unknown>
}
