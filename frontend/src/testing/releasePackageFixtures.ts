import type {
  ReleasePackage,
  ReleasePackageItem,
  ReleasePackageJob,
} from '../api/releasePackages'
import type { PackageShare } from '../api/packageShares'
import type { MaterialBundleResponse } from '../api/packageShares'
import type { WorkspacePackageItem } from '../types/packageTypes'

export function makePackageSummary(
  overrides: Partial<WorkspacePackageItem> = {}
): WorkspacePackageItem {
  return {
    id: 7,
    kind: 'legacy',
    name: '发布批次',
    path: '/data/packages/workspace-ws1/legacy.zip',
    video_count: 2,
    size_bytes: 2048,
    locked: 0,
    created_at: '2026-11-28T00:00:00Z',
    workspace_id: 'ws1',
    ...overrides,
  }
}

export function makeReleasePackage(
  overrides: Partial<ReleasePackage> = {}
): ReleasePackage {
  return {
    ...makePackageSummary(),
    kind: 'immutable',
    status: 'ready',
    created_by: 'user:u1',
    updated_at: '2026-11-28T00:01:00Z',
    finished_at: '2026-11-28T00:01:00Z',
    release_manifest_revision: 3,
    release_manifest_hash: 'a'.repeat(64),
    package_manifest_hash: 'b'.repeat(64),
    succeeded_count: 1,
    failed_count: 1,
    retry_of_package_id: null,
    error_message: '',
    shareable: true,
    package_id: 7,
    package_status: 'ready_with_failures',
    package_filename: 'release-package-7.zip',
    download_url: null,
    ...overrides,
  }
}

export function makeReleasePackageJob(
  overrides: Partial<ReleasePackageJob> = {}
): ReleasePackageJob {
  return {
    job_id: 'job-1',
    status: 'succeeded',
    reason_code: null,
    message: null,
    seq: 0,
    workflow_revision_id: 'revision-18',
    workflow_definition_hash: 'c'.repeat(64),
    ...overrides,
  }
}

export function makeReleasePackageItem(
  overrides: Partial<ReleasePackageItem> = {}
): ReleasePackageItem {
  return {
    id: 'item-1',
    seq: 0,
    package_id: 7,
    job_id: 'job-1',
    workflow_revision_id: 'revision-18',
    node_key: 'build',
    artifact_name: 'result.json',
    artifact_version: 'run-2',
    entry_path: 'job-1/build/result.json',
    content_hash: 'd'.repeat(64),
    size_bytes: 1024,
    status: 'ready',
    reason_code: null,
    message: null,
    ...overrides,
  }
}

export function makePackageShare(
  overrides: Partial<PackageShare> = {}
): PackageShare {
  return {
    id: 'share-1',
    source_workspace_id: 'ws1',
    source_package_id: 7,
    target_workspace_id: 'ws2',
    status: 'ready',
    generation: 1,
    package_manifest_hash: 'b'.repeat(64),
    manifest_material_id: 'internal-manifest-id',
    bundles: [
      { id: 'internal-bundle-id', source_job_id: 'job-1', file_count: 1 },
    ],
    error_code: '',
    error_message: '',
    created_by: 'user:u1',
    created_at: '2026-11-28T00:02:00Z',
    updated_at: '2026-11-28T00:02:00Z',
    finished_at: '2026-11-28T00:02:00Z',
    ...overrides,
  }
}

export function makeMaterialBundleResponse(
  overrides: Partial<MaterialBundleResponse['bundle']> = {}
): MaterialBundleResponse {
  return {
    bundle: {
      id: 'internal-bundle-id',
      workspace_id: 'ws2',
      name: '接收输入',
      total_size_bytes: 1024,
      file_count: 1,
      created_by: 'user:u1',
      created_at: '2026-11-28T00:02:00Z',
      members: [
        {
          material_id: 'internal-material-id',
          path: 'build/result.json',
          ordinal: 0,
          filename: 'result.json',
          size_bytes: 1024,
          content_hash: 'd'.repeat(64),
          status: 'ready',
        },
      ],
      ...overrides,
    },
  }
}
