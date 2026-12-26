import type { PackageHistoryEntry } from './PackageHistoryList'

type PackageSummary = PackageHistoryEntry['summary']

export type PackageHistoryPosition = {
  utcSeconds: bigint
  fraction: string
  id: bigint
}

const ISO_TIMESTAMP =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(?:([zZ])|([+-])(\d{2}):(\d{2}))$/

function invalidTimestamp(createdAt: string) {
  return new Error(`Invalid package history timestamp: ${createdAt}`)
}

function daysInMonth(year: number, month: number) {
  if (month === 2) {
    const leap = year % 400 === 0 || (year % 4 === 0 && year % 100 !== 0)
    return leap ? 29 : 28
  }
  return [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1] ?? 0
}

function daysFromCivil(year: number, month: number, day: number) {
  const adjustedYear = BigInt(year) - (month <= 2 ? 1n : 0n)
  const era = (adjustedYear >= 0n ? adjustedYear : adjustedYear - 399n) / 400n
  const yearOfEra = adjustedYear - era * 400n
  const monthPrime = BigInt(month + (month > 2 ? -3 : 9))
  const dayOfYear = (153n * monthPrime + 2n) / 5n + BigInt(day - 1)
  const dayOfEra =
    yearOfEra * 365n + yearOfEra / 4n - yearOfEra / 100n + dayOfYear
  return era * 146097n + dayOfEra - 719468n
}

export function parsePackageHistoryPosition(
  summary: Pick<PackageSummary, 'created_at' | 'id'>
): PackageHistoryPosition {
  const createdAt = summary.created_at
  const match = ISO_TIMESTAMP.exec(createdAt)
  if (!match) throw invalidTimestamp(createdAt)
  const [year, month, day, hour, minute, second, offsetHour, offsetMinute] = [
    Number(match[1]),
    Number(match[2]),
    Number(match[3]),
    Number(match[4]),
    Number(match[5]),
    Number(match[6]),
    Number(match[10] ?? 0),
    Number(match[11] ?? 0),
  ]
  if (
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > daysInMonth(year, month) ||
    hour > 23 ||
    minute > 59 ||
    second > 59 ||
    offsetHour > 23 ||
    offsetMinute > 59
  ) {
    throw invalidTimestamp(createdAt)
  }
  const localSeconds =
    daysFromCivil(year, month, day) * 86_400n +
    BigInt(hour) * 3_600n +
    BigInt(minute) * 60n +
    BigInt(second)
  const offsetSeconds = match[8]
    ? 0n
    : (match[9] === '-' ? -1n : 1n) *
      (BigInt(offsetHour) * 3_600n + BigInt(offsetMinute) * 60n)
  return {
    utcSeconds: localSeconds - offsetSeconds,
    fraction: match[7] ?? '',
    id: BigInt(summary.id),
  }
}

export function comparePackageHistoryPositions(
  left: PackageHistoryPosition,
  right: PackageHistoryPosition
) {
  if (left.utcSeconds !== right.utcSeconds) {
    return left.utcSeconds < right.utcSeconds ? -1 : 1
  }
  const precision = Math.max(left.fraction.length, right.fraction.length)
  const leftFraction = left.fraction.padEnd(precision, '0')
  const rightFraction = right.fraction.padEnd(precision, '0')
  if (leftFraction !== rightFraction)
    return leftFraction < rightFraction ? -1 : 1
  if (left.id === right.id) return 0
  return left.id < right.id ? -1 : 1
}
