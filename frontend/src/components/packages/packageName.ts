export const PACKAGE_NAME_MAX_CODE_POINTS = 120

export function normalizePackageName(value: string): string {
  const name = value.trim()
  if (Array.from(name).length > PACKAGE_NAME_MAX_CODE_POINTS) {
    throw new Error('名称最多 120 个 Unicode 字符')
  }
  if (/[\p{Cc}\p{Cs}]/u.test(name)) {
    throw new Error('名称不能包含控制字符或代理字符')
  }
  return name
}

export function packageNameForCreation(value: string | undefined) {
  if (value === undefined || value === '') return undefined
  return normalizePackageName(value)
}

export function packageNameError(value: string): string | null {
  try {
    normalizePackageName(value)
    return null
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}
