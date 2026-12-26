import type { components, operations } from '../generated/api'

type ApiSchemas = components['schemas']

export type WorkspacePackageItem = ApiSchemas['WorkspacePackageItemResponse']
export type WorkspacePackageUpdate = ApiSchemas['WorkspacePackageUpdate']
export type WorkspacePackageUpdateResponse =
  ApiSchemas['WorkspacePackageUpdateResponse']
export type WorkspacePackageDeleteResponse =
  ApiSchemas['WorkspacePackageDeleteResponse']
export type WorkspacePackagesResponse = ApiSchemas['WorkspacePackagesResponse']
export type WorkspacePackagesQuery = NonNullable<
  operations['list_workspace_packages_api_workspaces__workspace_id__packages_get']['parameters']['query']
>
