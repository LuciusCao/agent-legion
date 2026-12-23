import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { STUDIO_AUTHORING_KINDS } from './studioAgentAuthoringChanges'
import * as publish from './studioAgentNodeCodePublishChanges'

export function actionKindLabel(request: StudioActionRequest): string {
  switch (request.action.kind) {
    case 'package_share_create':
      return '分享发布包'
    case 'run_create':
      return '创建运行计划'
    case 'run_expansion_resume':
      return '按预览继续运行'
    case 'release_manifest_update':
      return '保存发布清单'
    case 'release_package_create':
      return '创建发布包'
    case 'workflow_draft_save':
      return '保存 Workflow 草稿'
    case 'node_code_draft_save':
      return '保存节点代码草稿'
    case 'node_code_publish':
      return `发布节点「${request.action.node_key}」的代码`
    case 'node_prompt_save':
      return '保存节点 Prompt 草稿'
    case 'skill_version_save':
      return '保存 Skill 本地版本'
    case 'shared_materials_save':
      return '保存共享参考文件'
    default:
      return '定向创作保存请求'
  }
}

export function actionStatusLabel(request: StudioActionRequest): string {
  if (request.status === 'pending') return '待确认'
  if (request.status === 'confirming') return '正在执行'
  if (request.status === 'confirmed') {
    if (publish.isStudioNodeCodePublishRequest(request))
      return publish.nodeCodePublishStatusLabel(request)
    if (STUDIO_AUTHORING_KINDS.has(request.action.kind)) return '已保存'
    if (request.result?.batch_status === 'awaiting_confirmation')
      return '待确认下一步'
    if (request.result?.batch_status === 'planning') return '准备中'
    if (request.result?.share_status === 'copying') return '正在接收'
    return '已完成'
  }
  return request.status === 'cancelled' ? '已取消' : '已过期'
}

export function actionConfirmationLabel(request: StudioActionRequest): string {
  if (request.status === 'confirming') return '继续执行'
  const labels: Partial<Record<StudioActionRequest['action']['kind'], string>> =
    {
      package_share_create: '分享发布包',
      run_create: '确认并生成计划',
      run_expansion_resume: '确认并继续运行',
      release_manifest_update: '保存清单',
      release_package_create: '创建发布包',
      workflow_draft_save: '保存草稿',
      node_code_draft_save: '保存草稿',
      node_code_publish: '发布代码',
      node_prompt_save: '保存草稿',
      skill_version_save: '保存本地版本',
      shared_materials_save: '保存共享文件',
    }
  return labels[request.action.kind] ?? '确认保存'
}

export function actionStatusSubtitle(request: StudioActionRequest): string {
  if (publish.isStudioNodeCodePublishRequest(request))
    return publish.nodeCodePublishStatusSubtitle(request)
  if (request.status === 'pending')
    return 'Agent 已整理好具体内容。请核对后确认，确认前不会执行。'
  if (request.status === 'confirming')
    return '操作已提交，结果会继续在这里更新；重复打开不会创建第二份效果。'
  if (request.status === 'confirmed') {
    if (request.action.kind === 'run_create')
      return '运行计划已创建，请在下方核对条目并决定是否继续。'
    if (STUDIO_AUTHORING_KINDS.has(request.action.kind))
      return '草稿或本地版本已保存；没有发布或运行。'
    return '操作已完成；相关进展会继续在这里和任务中心更新。'
  }
  if (request.status === 'cancelled') return '操作已取消，没有执行。'
  return '这条建议已过期，请让 Agent 根据最新内容重新提出。'
}

export function actionStatusPresentation(
  request: StudioActionRequest,
  authoritative: boolean,
  readFailed: boolean
): { label: string; subtitle: string } {
  if (request.status === 'confirmed' && !authoritative)
    return {
      label: readFailed ? '读取失败' : '正在核对',
      subtitle: '尚未读取到权威完成状态；不会根据工具回执显示保存或操作成功。',
    }
  return {
    label: actionStatusLabel(request),
    subtitle: actionStatusSubtitle(request),
  }
}

export function actionSummary(
  request: StudioActionRequest,
  sourceName: string,
  targetName: string
): string {
  const action = request.action
  switch (action.kind) {
    case 'package_share_create':
      return `将把「${sourceName}」的发布包 #${action.source_package_id} 分享到「${targetName}」。接收后可查看其中的任务和文件；不会修改源发布包。`
    case 'run_create':
      return `将在「${targetName}」为 ${action.items.length} 个输入条目创建运行计划。确认后先准备计划，不会直接启动这些任务。`
    case 'run_expansion_resume':
      return `将按当前预览的 ${action.items_total} 个条目继续「${targetName}」的运行；确认前会再次核对预览内容。`
    case 'release_manifest_update':
      return `将把 Agent 建议的 ${action.artifact_names.length} 个发布输出完整保存到「${targetName}」，供之后发布使用；不会直接发布 Workflow 或代码。`
    case 'release_package_create':
      return `将按当前发布清单在「${targetName}」创建不可变发布包；不会改动历史任务产物。`
    case 'workflow_draft_save':
      return `将把 Agent 建议保存为「${targetName}」的未发布 Workflow 草稿，覆盖目标现有的未发布 Workflow；已发布版本不变，也不会运行。`
    case 'node_code_draft_save':
      return `将把「${action.node_key}」的代码保存为「${targetName}」的未发布草稿；已发布代码和运行任务不变。`
    case 'node_code_publish':
      return `将把这份建议绑定的「${action.node_key}」草稿发布为「${targetName}」的生效代码；之后的新执行会使用它。本次只发布该节点，不会发布 Workflow 或其他节点。`
    case 'node_prompt_save': {
      const mode =
        action.prompt_mode === 'overwrite'
          ? '组合方式将设为仅使用自定义 Prompt；'
          : action.prompt_mode === 'append'
            ? '自定义 Prompt 将追加到默认指令；'
            : ''
      return `将把「${action.node_key}」的 Prompt 保存到「${targetName}」的未发布 Workflow 草稿。${mode}已发布版本和运行任务不变。`
    }
    case 'skill_version_save':
      return `将在「${targetName}」创建 Skill 本地版本「${action.new_tag}」。固定版本的节点不变；跟随最新版本的节点会在后续执行时使用新版本。不会重新锁定、发布或运行。`
    case 'shared_materials_save':
      return `将用 Agent 建议的完整快照替换「${targetName}」的共享参考文件，未包含的现有文件会删除；不会传播到 Skill、重新锁定、发布或运行。`
    default:
      return `将把 Agent 建议的创作草稿保存到「${targetName}」；不会直接发布或运行。`
  }
}
