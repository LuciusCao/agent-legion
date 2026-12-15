import { describe, expect, it } from 'vitest'
import type { StudioTargetAuthoringSnapshot } from '../../../api/studioAgentAuthoring'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import {
  buildAuthoringChangeModel,
  diffAuthoringText,
  isStudioAuthoringRequest,
  type StudioAuthoringAction,
} from './studioAgentAuthoringChanges'

const WORKFLOW = `schema_version: 2
key: demo
label: Demo
nodes:
  _start:
    type: start
  review:
    type: agent
    label: 内容审核
    execution:
      runtime: velites
      prompt: 旧提示词
      prompt_mode: append
edges: []
`

function request(action: StudioAuthoringAction) {
  const result = makeStudioActionRequest({}, action)
  if (!isStudioAuthoringRequest(result)) throw new Error('not authoring')
  return result
}

function workflowSnapshot(
  draft: string | null,
  generation: number,
  active: string | null = null
): Extract<
  StudioTargetAuthoringSnapshot,
  { kind: 'workflow_draft_save' | 'node_prompt_save' }
> {
  return {
    kind: 'workflow_draft_save',
    draft: { definition_yaml: draft, generation },
    active: { state: active ? 'active' : 'empty', definition_yaml: active },
  }
}

describe('Studio target-authoring change model', () => {
  it('compares a Workflow suggestion with the real current draft', () => {
    const action: StudioAuthoringAction = {
      kind: 'workflow_draft_save',
      definition_yaml: WORKFLOW.replace('内容审核', '最终审核'),
      expected_base_generation: 7,
    }
    const model = buildAuthoringChangeModel(
      request(action),
      workflowSnapshot(WORKFLOW, 7)
    )

    expect(model.current).toBe(true)
    expect(model.currentLabel).toBe('当前未发布草稿')
    expect(model.impact).toContain('覆盖当前未发布草稿')
    expect(model.context).toEqual(['2 个节点 · 0 条连接'])
    expect(model.changes[0].before).toContain('旧提示词')
    expect(model.changes[0].after).toContain('最终审核')
  })

  it('uses the latest authoritative Workflow content after a base conflict', () => {
    const latest = WORKFLOW.replace('旧提示词', '他人刚保存的提示词')
    const model = buildAuthoringChangeModel(
      request({
        kind: 'workflow_draft_save',
        definition_yaml: WORKFLOW.replace('旧提示词', 'Agent 原建议'),
        expected_base_generation: 7,
      }),
      workflowSnapshot(latest, 8)
    )

    expect(model.current).toBe(false)
    expect(model.changes[0].before).toContain('他人刚保存的提示词')
    expect(model.changes[0].after).toContain('Agent 原建议')
    expect(
      diffAuthoringText(model.changes[0].before, model.changes[0].after)
    ).toEqual(
      expect.arrayContaining([
        { type: 'removed', text: '      prompt: 他人刚保存的提示词' },
        { type: 'added', text: '      prompt: Agent 原建议' },
      ])
    )
  })

  it('falls back to the published Prompt and shows overwrite semantics', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'node_prompt_save',
        node_key: 'review',
        prompt: '新的完整指令',
        prompt_mode: 'overwrite',
        expected_base_generation: 4,
      }),
      {
        ...workflowSnapshot(null, 4, WORKFLOW),
        kind: 'node_prompt_save',
      }
    )

    expect(model.current).toBe(true)
    expect(model.currentLabel).toBe('当前已发布版本')
    expect(model.changes[0]).toMatchObject({
      path: '节点「内容审核」的 Prompt',
      before: '旧提示词',
      after: '新的完整指令',
      status: 'modified',
    })
    expect(model.context).toEqual([
      '当前组合：追加到默认指令',
      '建议组合：仅使用自定义 Prompt',
    ])
  })

  it('distinguishes code draft overwrite from a new draft', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'node_code_draft_save',
        node_key: 'review',
        code: 'def run(ctx):\n    return "new"\n',
        change_note: '更新返回值',
        expected_draft_hash: 'a'.repeat(64),
      }),
      {
        kind: 'node_code_draft_save',
        code: {
          origin: 'custom',
          code: 'def run(ctx):\n    return "published"\n',
          has_draft: true,
          draft_code: 'def run(ctx):\n    return "draft"\n',
          draft_code_hash: 'a'.repeat(64),
          max_code_bytes: 64000,
        },
      }
    )

    expect(model.current).toBe(true)
    expect(model.currentLabel).toBe('当前代码草稿')
    expect(model.impact).toContain('覆盖当前代码草稿')
    expect(model.changes[0].before).toContain('draft')
    expect(model.changes[0].before).not.toContain('published')
  })

  it('shows only incremental Skill files and keeps latest risk visible', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# 新说明\n' }],
        new_tag: 'v2',
        message: '澄清审核步骤',
        expected_head: 'c'.repeat(40),
      }),
      {
        kind: 'skill_version_save',
        skill: {
          key: 'target/review',
          ref: 'HEAD',
          commit: 'c'.repeat(40),
          available: true,
          files: [
            {
              path: 'SKILL.md',
              size: 8,
              content: '# 旧说明\n',
              truncated: false,
            },
            {
              path: 'references/keep.md',
              size: 4,
              content: '保留',
              truncated: false,
            },
          ],
        },
        effective_files: [{ path: 'SKILL.md', content: '# 新说明\n' }],
        synced_paths: [],
      }
    )

    expect(model.current).toBe(true)
    expect(model.changes).toHaveLength(1)
    expect(model.changes[0]).toMatchObject({
      path: 'SKILL.md',
      status: 'modified',
    })
    expect(model.impact).toContain('跟随最新版本')
    expect(model.impact).toContain('不会重新锁定或发布')
    expect(model.context).toContain('本次未列出的 Skill 文件保持不变。')
  })

  it('uses complete Skill snapshots for root and assets changes', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [
          { path: 'README.md', content: '# 新 README\n' },
          { path: 'assets/current.txt', content: '不变\n' },
          { path: 'assets/new.txt', content: '新增\n' },
        ],
        new_tag: 'v2',
        message: '更新根文档与 assets',
        expected_head: 'c'.repeat(40),
      }),
      {
        kind: 'skill_version_save',
        skill: {
          key: 'target/review',
          ref: 'latest',
          commit: 'c'.repeat(40),
          available: true,
          files: [
            {
              path: 'README.md',
              size: 12,
              content: '# 旧 README\n',
              truncated: false,
            },
            {
              path: 'assets/current.txt',
              size: 4,
              content: '不变\n',
              truncated: false,
            },
            {
              path: 'assets/obsolete.txt',
              size: 4,
              content: '本次未列出但保留\n',
              truncated: false,
            },
          ],
        },
        effective_files: [
          { path: 'README.md', content: '# 新 README\n' },
          { path: 'assets/current.txt', content: '不变\n' },
          { path: 'assets/new.txt', content: '新增\n' },
        ],
        synced_paths: [],
      }
    )

    const changes = Object.fromEntries(
      model.changes.map((change) => [change.path, change.status])
    )
    expect(changes).toEqual({
      'README.md': 'modified',
      'assets/current.txt': 'unchanged',
      'assets/new.txt': 'added',
    })
    expect(model.changes).not.toContainEqual(
      expect.objectContaining({ path: 'assets/obsolete.txt' })
    )
  })

  it('includes automatic shared sync writes in the Skill diff exactly once', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# 新说明\n' }],
        new_tag: 'v2',
        message: '更新说明',
        expected_head: 'c'.repeat(40),
      }),
      {
        kind: 'skill_version_save',
        skill: {
          key: 'target/review',
          ref: 'latest',
          commit: 'c'.repeat(40),
          available: true,
          files: [
            {
              path: 'SKILL.md',
              size: 8,
              content: '# 旧说明\n',
              truncated: false,
            },
            {
              path: 'references/existing.md',
              size: 8,
              content: 'Skill 旧副本\n',
              truncated: false,
            },
            {
              path: 'references/same.md',
              size: 4,
              content: '已同步\n',
              truncated: false,
            },
            {
              path: 'references/keep.md',
              size: 4,
              content: '未列出且保留\n',
              truncated: false,
            },
          ],
        },
        effective_files: [
          { path: 'SKILL.md', content: '# 新说明\n' },
          { path: 'references/existing.md', content: '共享源新内容\n' },
          { path: 'scripts/new.py', content: 'SHARED = True\n' },
          { path: 'references/same.md', content: '已同步\n' },
        ],
        synced_paths: [
          'references/existing.md',
          'scripts/new.py',
          'references/same.md',
        ],
      }
    )

    const byPath = Object.fromEntries(
      model.changes.map((change) => [change.path, change])
    )
    expect(Object.keys(byPath)).toEqual([
      'SKILL.md',
      'references/existing.md',
      'references/same.md',
      'scripts/new.py',
    ])
    expect(byPath['references/existing.md']).toMatchObject({
      before: 'Skill 旧副本\n',
      after: '共享源新内容\n',
      status: 'modified',
    })
    expect(byPath['scripts/new.py'].status).toBe('added')
    expect(byPath['references/same.md'].status).toBe('unchanged')
    expect(byPath['references/keep.md']).toBeUndefined()
    expect(model.context).toContain(
      '除共享映射同步外，其他未列出的 Skill 文件保持不变。'
    )
    expect(
      model.context.some(
        (line) =>
          line.includes('共享映射自动同步') && line.includes('保存时会重新读取')
      )
    ).toBe(true)
  })

  it('marks Skill diffs incomplete when the current display read is truncated', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# same prefix\n' }],
        new_tag: 'v2',
        message: 'message',
        expected_head: 'c'.repeat(40),
      }),
      {
        kind: 'skill_version_save',
        skill: {
          key: 'target/review',
          ref: 'HEAD',
          commit: 'c'.repeat(40),
          available: true,
          files: [
            {
              path: 'SKILL.md',
              size: 100,
              content: '# same prefix\n',
              truncated: true,
            },
          ],
        },
        effective_files: [{ path: 'SKILL.md', content: '# same prefix\n' }],
        synced_paths: [],
      }
    )

    expect(model.changes[0].status).toBe('unknown')
  })

  it('treats shared materials as a full snapshot including deletions', () => {
    const model = buildAuthoringChangeModel(
      request({
        kind: 'shared_materials_save',
        files: [
          { path: 'map.json', content: '{"materials":[]}' },
          { path: 'references/new.md', content: '新增参考' },
          { path: 'references/same.md', content: '不变' },
        ],
        expected_snapshot_hash: 'd'.repeat(64),
        expected_snapshot_generation: 2,
      }),
      {
        kind: 'shared_materials_save',
        shared: {
          workspace_id: 'target',
          files: [
            {
              path: 'map.json',
              size: 20,
              content: '{"materials":["old"]}',
              truncated: false,
            },
            {
              path: 'references/old.md',
              size: 4,
              content: '将被删除',
              truncated: false,
            },
            {
              path: 'references/same.md',
              size: 4,
              content: '不变',
              truncated: false,
            },
          ],
          snapshot_hash: 'd'.repeat(64),
          snapshot_generation: 2,
        },
      }
    )

    expect(model.current).toBe(true)
    expect(model.impact).toContain('未包含的现有文件会删除')
    expect(
      Object.fromEntries(
        model.changes.map((change) => [change.path, change.status])
      )
    ).toEqual({
      'map.json': 'modified',
      'references/new.md': 'added',
      'references/old.md': 'removed',
      'references/same.md': 'unchanged',
    })
  })

  it('preserves long lines and multiple edits without dropping content', () => {
    const long = '长内容'.repeat(2000)
    const before = `first\n${long}\nthird\nlast`
    const after = `first\n${long}更新\nthird\nlast`
    const rows = diffAuthoringText(before, after)

    expect(rows.find((row) => row.type === 'removed')?.text).toBe(long)
    expect(rows.find((row) => row.type === 'added')?.text).toBe(`${long}更新`)
    expect(
      rows.filter((row) => row.type === 'same').map((row) => row.text)
    ).toEqual(['first', 'third', 'last'])
  })

  it('refuses to mix a snapshot from another suggestion', () => {
    expect(() =>
      buildAuthoringChangeModel(
        request({
          kind: 'shared_materials_save',
          files: [{ path: 'map.json', content: '{}' }],
          expected_snapshot_hash: 'd'.repeat(64),
          expected_snapshot_generation: 2,
        }),
        workflowSnapshot(WORKFLOW, 2)
      )
    ).toThrow('does not belong')
  })
})
