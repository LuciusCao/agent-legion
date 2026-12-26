/// <reference types="node" />
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  api,
  createJobBatch,
  createWorkspace,
  deleteWorkspacePackage,
  fetchActiveWorkflowRevision,
  fetchJobArtifact,
  fetchJobArtifactRawBytes,
  fetchJobDetail,
  fetchWorkflowRevisionDetail,
  fetchWorkflowRevisions,
  fetchWorkspacePackages,
  updateWorkspace,
  updateWorkspacePackage,
} from './index'
import { ArtifactTooLargeError } from './jobArtifactBytes'
import { jobArtifactRawUrl } from './jobsApi'
import {
  getAgentCatalog,
  getSkillDetail,
  getWorkspaceExecutionConfiguration,
} from './agentCatalogApi'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockFetch(response: { ok: boolean; status: number; text: string }) {
  return vi.fn().mockResolvedValue({
    ok: response.ok,
    status: response.status,
    text: () => Promise.resolve(response.text),
    json: () => Promise.resolve(JSON.parse(response.text)),
  } as Response)
}

describe('api error handling', () => {
  it('throws detail from JSON error response', async () => {
    global.fetch = mockFetch({
      ok: false,
      status: 400,
      text: JSON.stringify({ detail: 'Bad request' }),
    })
    await expect(api('/test')).rejects.toThrow('Bad request')
  })

  it('throws message from JSON error response when detail is absent', async () => {
    global.fetch = mockFetch({
      ok: false,
      status: 500,
      text: JSON.stringify({ message: 'Server error' }),
    })
    await expect(api('/test')).rejects.toThrow('Server error')
  })

  it('throws HTTP status for JSON error without detail or message', async () => {
    global.fetch = mockFetch({
      ok: false,
      status: 403,
      text: JSON.stringify({ error: 'Forbidden' }),
    })
    await expect(api('/test')).rejects.toThrow('HTTP 403')
  })

  it('truncates HTML error to 200 chars', async () => {
    const html = '<html>'.repeat(100)
    global.fetch = mockFetch({ ok: false, status: 502, text: html })
    await expect(api('/test')).rejects.toThrow(
      `HTTP 502: ${html.slice(0, 200)}`
    )
  })
})

describe('workspace api', () => {
  it('patches workspace resource config', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          workspace: {
            id: 'math',
            name: 'Math',
            resource_config: {
              resources: { question_detail: { enabled: true, config: {} } },
            },
          },
        }),
    } as Response)
    global.fetch = fetchMock

    const workspace = await updateWorkspace('math', {
      resource_config: {
        resources: { question_detail: { enabled: true, config: {} } },
      },
    })

    expect(workspace.resource_config).toEqual({
      resources: { question_detail: { enabled: true, config: {} } },
    })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/math',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({
          resource_config: {
            resources: { question_detail: { enabled: true, config: {} } },
          },
        }),
      })
    )
  })

  it('patches workspace description', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          workspace: {
            id: 'math',
            name: 'Math',
            description: 'Updated description',
          },
        }),
    } as Response)
    global.fetch = fetchMock

    const workspace = await updateWorkspace('math', {
      description: 'Updated description',
    })

    expect(workspace.description).toBe('Updated description')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/math',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({
          description: 'Updated description',
        }),
      })
    )
  })

  it('creates workspace with an explicit id', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          workspace: {
            id: 'physics',
            name: 'Physics',
            resource_config: { storage: 's3' },
          },
        }),
    } as Response)
    global.fetch = fetchMock

    const workspace = await createWorkspace('physics', 'Physics')

    expect(workspace.resource_config).toEqual({ storage: 's3' })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          id: 'physics',
          name: 'Physics',
        }),
      })
    )
  })

  it('rejects retired workflow_mode field at the type level (smoke)', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          workspace: { id: 'blank_ws', name: 'Blank' },
        }),
    } as Response)
    global.fetch = fetchMock

    // v62: createWorkspace(id, name); the workflow_mode contract is gone.
    await createWorkspace('blank_ws', 'Blank')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          id: 'blank_ws',
          name: 'Blank',
        }),
      })
    )
  })
})

describe('createJobBatch', () => {
  it('posts the batch request body to the workspace endpoint', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          batch: {},
          created_count: 2,
          jobs: [],
        }),
    } as Response)
    global.fetch = fetchMock

    await createJobBatch('math', {
      async_processing: false,
      entity: 'question',
      source_kind: 'question_ids',
      question_ids: ['q1', 'q2'],
      knowledge_codes: [],
    })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/math/job-batches',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          async_processing: false,
          entity: 'question',
          source_kind: 'question_ids',
          question_ids: ['q1', 'q2'],
          knowledge_codes: [],
        }),
      })
    )
  })

  it('forwards an explicit async_processing flag', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          batch: {},
          created_count: 1,
          jobs: [],
        }),
    } as Response)
    global.fetch = fetchMock

    await createJobBatch('math', {
      async_processing: true,
      entity: 'knowledge',
      source_kind: 'knowledge_codes',
      knowledge_codes: ['k1'],
      question_ids: [],
    })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/math/job-batches',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          async_processing: true,
          entity: 'knowledge',
          source_kind: 'knowledge_codes',
          knowledge_codes: ['k1'],
          question_ids: [],
        }),
      })
    )
  })
})

describe('job helpers', () => {
  it('fetchJobDetail calls correct endpoint', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          job: {
            id: 'j1',
            workspace_id: 'w1',
            source_id: 's1',
            title: 'T',
            status: 'running',
          },
          nodes: [],
          runs: [],
          artifacts: [],
        }),
    } as Response)
    global.fetch = fetchMock

    const result = await fetchJobDetail('j1')
    expect(result.job.id).toBe('j1')
    expect(fetchMock).toHaveBeenCalledWith('/api/jobs/j1', expect.any(Object))
  })

  it('fetchJobArtifact calls correct endpoint', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ name: 'log.txt', content: 'hello' }),
    } as Response)
    global.fetch = fetchMock

    const result = await fetchJobArtifact('j1', 'log.txt')
    expect(result.name).toBe('log.txt')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs/j1/artifacts/log.txt',
      expect.any(Object)
    )
  })

  it('fetchJobArtifactRawBytes reads raw bytes with media type (#1146)', async () => {
    const mediaBytes = Uint8Array.from([0, 1, 2, 0xfd, 0xfe, 0xff]).buffer
    const arrayBuffer = vi.fn().mockResolvedValue(mediaBytes)
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      arrayBuffer,
      headers: new Headers({
        'Content-Length': '6',
        'Content-Type': 'video/mp4',
      }),
    } as unknown as Response)
    global.fetch = fetchMock

    const result = await fetchJobArtifactRawBytes('j1', 'demo.mp4')
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs/j1/raw-artifacts/demo.mp4',
      {
        // #1178 codex 复审：重取通道必须穿透 HTTP 缓存——同名产物重跑后
        // 字节已变而 URL 不变，freshness window 会播出旧字节。
        cache: 'no-store',
      }
    )
    expect(result).toEqual({
      name: 'demo.mp4',
      mediaType: 'video/mp4',
      bytes: mediaBytes,
    })
    expect(arrayBuffer).toHaveBeenCalled()
  })

  it('fetchJobArtifactRawBytes rejects on oversized Content-Length without reading the body', async () => {
    const arrayBuffer = vi.fn()
    const cancel = vi.fn().mockResolvedValue(undefined)
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      arrayBuffer,
      body: { cancel, getReader: vi.fn() },
      headers: new Headers({ 'Content-Length': String(512 * 1024 * 1024 + 1) }),
    } as unknown as Response)
    global.fetch = fetchMock

    await expect(
      fetchJobArtifactRawBytes('j1', 'big.mp4')
    ).rejects.toBeInstanceOf(ArtifactTooLargeError)
    expect(arrayBuffer).not.toHaveBeenCalled()
    // 预检命中即取消流，不读取任何正文。
    expect(cancel).toHaveBeenCalledTimes(1)
  })

  it('fetchJobArtifactRawBytes enforces the limit incrementally on streamed bodies and cancels mid-stream (#1178 codex)', async () => {
    // Content-Length 缺失（或 gzip 声明的是压缩后长度）时，上限必须在读取
    // 途中触发——不能把超限正文完整分配进内存才复核。maxBytes 收窄到 8：
    // 第二个 6 字节块累计 12 > 8 即取消，第三个块永远不该被读取。
    const chunk = (n: number) => new Uint8Array(n).fill(1)
    const cancel = vi.fn().mockResolvedValue(undefined)
    const reader = {
      read: vi
        .fn()
        .mockResolvedValueOnce({ done: false, value: chunk(6) })
        .mockResolvedValueOnce({ done: false, value: chunk(6) })
        .mockResolvedValueOnce({ done: false, value: chunk(6) }),
      cancel,
    }
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
      headers: new Headers(),
    } as unknown as Response)
    global.fetch = fetchMock

    await expect(
      fetchJobArtifactRawBytes('j1', 'big.mp4', { maxBytes: 8 })
    ).rejects.toBeInstanceOf(ArtifactTooLargeError)
    expect(reader.read).toHaveBeenCalledTimes(2)
    expect(cancel).toHaveBeenCalledTimes(1)
  })

  it('fetchJobArtifactRawBytes forwards the abort signal to fetch (#1178 codex 复审 P2 取消语义)', async () => {
    const controller = new AbortController()
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      arrayBuffer: () => Promise.resolve(new ArrayBuffer(1)),
      headers: new Headers(),
    } as unknown as Response)
    global.fetch = fetchMock

    await fetchJobArtifactRawBytes('j1', 'demo.mp4', {
      signal: controller.signal,
    })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/jobs/j1/raw-artifacts/demo.mp4',
      { cache: 'no-store', signal: controller.signal }
    )
  })

  it('fetchJobArtifactRawBytes assembles multi-chunk streamed bodies', async () => {
    const reader = {
      read: vi
        .fn()
        .mockResolvedValueOnce({ done: false, value: Uint8Array.from([1, 2]) })
        .mockResolvedValueOnce({
          done: false,
          value: Uint8Array.from([3, 4, 5]),
        })
        .mockResolvedValueOnce({ done: true, value: undefined }),
      cancel: vi.fn(),
    }
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
      headers: new Headers({ 'Content-Type': 'video/mp4' }),
    } as unknown as Response)
    global.fetch = fetchMock

    const result = await fetchJobArtifactRawBytes('j1', 'demo.mp4')
    expect(Array.from(new Uint8Array(result.bytes))).toEqual([1, 2, 3, 4, 5])
    expect(result.mediaType).toBe('video/mp4')
    expect(reader.cancel).not.toHaveBeenCalled()
  })

  it('fetchJobArtifactRawBytes rejects when the body exceeds the limit without Content-Length', async () => {
    // CI 零大分配：maxBytes 收窄到 8，16 字节 body 即超限——与 512 MiB 上限
    // 走同一条错误路径（断言不变），不必真造 512 MiB buffer。
    const mediaBytes = new ArrayBuffer(16)
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      arrayBuffer: () => Promise.resolve(mediaBytes),
      headers: new Headers(),
    } as unknown as Response)
    global.fetch = fetchMock

    await expect(
      fetchJobArtifactRawBytes('j1', 'big.mp4', { maxBytes: 8 })
    ).rejects.toThrow(/exceed readArtifactBytes limit/)
  })

  it('fetchJobArtifactRawBytes re-fetches the same URL after an init resend — every call hits fetch with no-store (#1178 codex)', async () => {
    // 重跑覆盖后的重取语义：宿主 init 重发 → 面板重调同名产物 → URL 不变
    // ——通道必须每次真实打到服务端（no-store），浏览器不得用 freshness
    // window 的旧响应截流。
    const first = Uint8Array.from([1]).buffer
    const second = Uint8Array.from([2]).buffer
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        arrayBuffer: () => Promise.resolve(first),
        headers: new Headers({ 'Content-Type': 'video/mp4' }),
      } as unknown as Response)
      .mockResolvedValueOnce({
        ok: true,
        arrayBuffer: () => Promise.resolve(second),
        headers: new Headers({ 'Content-Type': 'video/mp4' }),
      } as unknown as Response)
    global.fetch = fetchMock

    const before = await fetchJobArtifactRawBytes('j1', 'final.mp4')
    const after = await fetchJobArtifactRawBytes('j1', 'final.mp4')

    expect(fetchMock).toHaveBeenCalledTimes(2)
    for (const call of fetchMock.mock.calls) {
      expect(call[0]).toBe('/api/jobs/j1/raw-artifacts/final.mp4')
      expect(call[1]).toEqual({ cache: 'no-store' })
    }
    expect(new Uint8Array(after.bytes)).toEqual(new Uint8Array(second))
    expect(new Uint8Array(before.bytes)).toEqual(new Uint8Array(first))
  })

  it('jobArtifactRawUrl 走独立前缀嵌套路由并按路径段编码（#1178 codex 复审 P2，第 6 轮收口）', () => {
    // /raw-artifacts/ 前缀与文本路由 /artifacts/{name:path} 零撞形（贪婪
    // 后缀形态会把名为 x/raw 的产物文本 URL 按前缀名吞掉）。整名
    // encodeURIComponent 会把 / 编成 %2F——ASGI 解码后变回分隔符；按段
    // 编码后 / 原样保留，层级结构语义不变。
    expect(jobArtifactRawUrl('j1', 'final.mp4')).toBe(
      '/api/jobs/j1/raw-artifacts/final.mp4'
    )
    expect(jobArtifactRawUrl('j1', 'reports/final.mp4')).toBe(
      '/api/jobs/j1/raw-artifacts/reports/final.mp4'
    )
    expect(jobArtifactRawUrl('j1', 'deep/nested/dir/clip.mp4')).toBe(
      '/api/jobs/j1/raw-artifacts/deep/nested/dir/clip.mp4'
    )
    // 段内特殊字符仍被编码（空格/#/中文），段间分隔符不受影响。
    expect(jobArtifactRawUrl('j 1', 'my clip.mp4')).toBe(
      '/api/jobs/j%201/raw-artifacts/my%20clip.mp4'
    )
    expect(jobArtifactRawUrl('j1', 'a#b/帧 1.mp4')).toBe(
      '/api/jobs/j1/raw-artifacts/a%23b/%E5%B8%A7%201.mp4'
    )
  })
})

describe('agent catalog api', () => {
  function mockFetchJson(response: unknown) {
    return vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(response),
    } as Response)
  }

  it('loads the agent catalog', async () => {
    const fetchMock = mockFetchJson({ agents: [] })
    global.fetch = fetchMock

    await getAgentCatalog('ws1')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/agent-catalog?workspace_id=ws1',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('loads workspace execution configuration', async () => {
    const fetchMock = mockFetchJson({
      node_limits: [],
      migration_warnings: [],
    })
    global.fetch = fetchMock

    await getWorkspaceExecutionConfiguration('reading team')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/reading%20team/execution-configuration',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('loads a configured skill detail', async () => {
    const fetchMock = mockFetchJson({ key: 'demo/review', files: [] })
    global.fetch = fetchMock

    await getSkillDetail('demo/review', 'ws_demo')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/agent-catalog/skills/demo/review?workspace_id=ws_demo',
      expect.objectContaining({ cache: 'no-store' })
    )
  })
})

describe('workspace packages api', () => {
  function mockFetchJson(response: unknown) {
    return vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(response),
    } as Response)
  }

  it('fetches workspace package collections', async () => {
    const fetchMock = mockFetchJson({ packages: [] })
    global.fetch = fetchMock

    await fetchWorkspacePackages('workspace/one')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/workspace%2Fone/packages',
      expect.any(Object)
    )
  })

  it('deletes workspace packages', async () => {
    const fetchMock = mockFetchJson({ deleted: true })
    global.fetch = fetchMock

    await deleteWorkspacePackage('workspace/one', 34)

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/workspace%2Fone/packages/34',
      expect.objectContaining({ method: 'DELETE' })
    )
  })

  it('passes package search and keyset pagination through the query string', async () => {
    const fetchMock = mockFetchJson({ packages: [], next_cursor: null })
    global.fetch = fetchMock

    await fetchWorkspacePackages('workspace/one', {
      q: '#0007',
      limit: 20,
      cursor: 'next value',
    })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/workspace%2Fone/packages?q=%230007&limit=20&cursor=next+value',
      expect.any(Object)
    )
  })

  it('patches workspace packages', async () => {
    const fetchMock = mockFetchJson({ id: 34 })
    global.fetch = fetchMock

    await updateWorkspacePackage('workspace/one', 34, { locked: false })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/workspace%2Fone/packages/34',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ locked: false }),
      })
    )
  })
})

describe('workflow revisions api', () => {
  it('fetches the active workspace workflow revision', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          revision: {
            id: 'ws1:demo_workflow:v1',
            workspace_id: 'ws1',
            version: 1,
            status: 'active',
            definition_hash: 'abcdef123456',
            created_at: '2026-07-02T00:00:00Z',
            published_at: '2026-07-02T00:00:00Z',
          },
          workflow: {
            key: 'demo_workflow',
            label: '题目审题信息生成 DAG',
            intake: { modes: [] },
            nodes: [],
            edges: [],
          },
          definition_yaml: 'key: demo_workflow\n',
        }),
    } as Response)
    global.fetch = fetchMock

    const result = await fetchActiveWorkflowRevision('ws1')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/workflow-revisions/active',
      expect.any(Object)
    )
    expect(result.revision.version).toBe(1)
    expect(result.definition_yaml).toContain('demo_workflow')
  })

  it('fetches workspace workflow revisions', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          revisions: [
            {
              id: 'ws1:demo_workflow:v1',
              workspace_id: 'ws1',
              version: 1,
              status: 'active',
              definition_hash: 'abcdef123456',
              created_at: '2026-07-02T00:00:00Z',
              published_at: '2026-07-02T00:00:00Z',
            },
          ],
        }),
    } as Response)
    global.fetch = fetchMock

    const result = await fetchWorkflowRevisions('ws1')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/workflow-revisions',
      expect.any(Object)
    )
    expect(result.revisions[0].status).toBe('active')
  })

  it('fetches a workspace workflow revision detail', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () =>
        Promise.resolve({
          revision: {
            id: 'rev-1',
            workspace_id: 'ws1',
            version: 1,
            status: 'archived',
            definition_hash: '17d8077e',
            created_at: '2026-07-06T10:00:00Z',
            published_at: '2026-07-06T10:05:00Z',
          },
          workflow: {
            key: 'demo_video_workflow',
            label: '知识视频 DAG',
            schema_version: 2,
            intake: { modes: {} },
            nodes: [],
            edges: [],
          },
          definition_yaml: 'key: demo_video_workflow\nlabel: 知识视频 DAG\n',
        }),
    } as Response)
    global.fetch = fetchMock

    const result = await fetchWorkflowRevisionDetail('ws1', 'rev-1')

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws1/workflow-revisions/rev-1',
      expect.any(Object)
    )
    expect(result.revision.id).toBe('rev-1')
    expect(result.workflow.key).toBe('demo_video_workflow')
    expect(result.definition_yaml).toContain('key: demo_video_workflow')
  })
})
