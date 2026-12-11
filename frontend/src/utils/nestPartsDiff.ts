/**
 * The parts difference between a nest's current parts table and a replacement PDF's (PR 6b), for
 * the Replace nest dialog. Display only: the server clears and re-proposes the nest's parts rows on
 * a replace, and records what it did; this never sends anything.
 *
 * Rows are keyed by find number (the only thing the matcher ever matches on), falling back to the
 * raw reference for a row with none. "This nest" (`sheet_qty`) is the pieces across all the
 * program's runs and "Job total" (`total_qty`) is the job's count — both are compared as printed.
 */

export interface NestPartsDiffLine {
  find_number?: string | null;
  reference?: string | null;
  label?: string | null;
  sheet_qty?: number | null;
  total_qty?: number | null;
}

export interface NestPartsQtyChange {
  key: string;
  before: NestPartsDiffLine;
  after: NestPartsDiffLine;
}

export interface NestPartsDiff {
  added: NestPartsDiffLine[];
  removed: NestPartsDiffLine[];
  changed: NestPartsQtyChange[];
  unchanged: number;
}

function lineKey(line: NestPartsDiffLine): string | null {
  const find = line.find_number?.trim();
  if (find) return `find:${find.toUpperCase()}`;
  const reference = line.reference?.trim();
  return reference ? `ref:${reference.toUpperCase()}` : null;
}

export function diffNestParts(current: NestPartsDiffLine[], next: NestPartsDiffLine[]): NestPartsDiff {
  const before = new Map<string, NestPartsDiffLine>();
  for (const line of current) {
    const key = lineKey(line);
    if (key && !before.has(key)) before.set(key, line);
  }
  const added: NestPartsDiffLine[] = [];
  const changed: NestPartsQtyChange[] = [];
  const seen = new Set<string>();
  let unchanged = 0;
  for (const line of next) {
    const key = lineKey(line);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const prior = before.get(key);
    if (!prior) {
      added.push(line);
    } else if ((prior.sheet_qty ?? null) !== (line.sheet_qty ?? null) || (prior.total_qty ?? null) !== (line.total_qty ?? null)) {
      changed.push({ key, before: prior, after: line });
    } else {
      unchanged += 1;
    }
  }
  const removed = Array.from(before.entries())
    .filter(([key]) => !seen.has(key))
    .map(([, line]) => line);
  return { added, removed, changed, unchanged };
}

export function nestPartsDiffIsEmpty(diff: NestPartsDiff): boolean {
  return diff.added.length === 0 && diff.removed.length === 0 && diff.changed.length === 0;
}

export function nestPartsDiffLineText(line: NestPartsDiffLine): string {
  const head = line.find_number ? `#${line.find_number}` : (line.reference ?? '—');
  return line.label ? `${head} ${line.label}` : head;
}
