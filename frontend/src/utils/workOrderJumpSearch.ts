import type { WorkOrderOperation } from '../types';

/** Show the jump search on every laser nest job, and on any routing with this many steps. */
export const MANY_OPERATIONS_SEARCH_THRESHOLD = 5;

export interface WorkOrderJumpMatch {
  key: string;
  operationId: number;
  nestId: number | null;
  title: string;
  subtitle: string;
  haystack: string;
}

function pushToken(tokens: string[], value: unknown): void {
  if (value == null) return;
  const text = String(value).trim();
  if (text) tokens.push(text);
}

/**
 * One searchable row per live operation. Nest jobs match nest name, CNC / nest
 * number, CNC program file name, and every part number already on the page
 * (nest parts, nest units, component part). Plain routings match operation
 * name, number, and component part.
 */
export function buildWorkOrderJumpMatches(operations: readonly WorkOrderOperation[] | undefined): WorkOrderJumpMatch[] {
  return (operations || [])
    .filter(op => op.cancelled_nest_id == null)
    .map(op => {
      const nest = op.laser_nest;
      const tokens: string[] = [];
      pushToken(tokens, op.name);
      pushToken(tokens, op.operation_number);
      pushToken(tokens, op.sequence);
      pushToken(tokens, op.component_part_number);
      pushToken(tokens, op.component_part_name);
      if (nest) {
        pushToken(tokens, nest.nest_name);
        pushToken(tokens, nest.cnc_number);
        pushToken(tokens, nest.cnc_file_name);
        for (const part of nest.parts || []) {
          pushToken(tokens, part.part_number);
          pushToken(tokens, part.part_name);
        }
        for (const unit of nest.nest_units || []) {
          pushToken(tokens, unit.part_number);
          pushToken(tokens, unit.part_name);
        }
      }
      const nestLabel = nest ? nest.cnc_number || nest.nest_name : null;
      const title = nest
        ? [nestLabel, nest.nest_name && nest.nest_name !== nestLabel ? nest.nest_name : null]
            .filter(Boolean)
            .join(' · ')
        : [op.operation_number || `Op ${op.sequence}`, op.name].filter(Boolean).join(' · ');
      const partBits = [
        op.component_part_number,
        ...(nest?.parts || []).map(part => part.part_number),
      ].filter((value, index, all): value is string => Boolean(value) && all.indexOf(value) === index);
      return {
        key: nest ? `nest-${nest.id}` : `operation-${op.id}`,
        operationId: op.id,
        nestId: nest?.id ?? null,
        title,
        subtitle: partBits.join(' · '),
        haystack: tokens.join(' ').toLowerCase(),
      };
    });
}

export function filterWorkOrderJumpMatches(
  matches: readonly WorkOrderJumpMatch[],
  query: string
): WorkOrderJumpMatch[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  return matches.filter(match => match.haystack.includes(needle));
}

export function shouldShowWorkOrderJumpSearch(operations: readonly WorkOrderOperation[] | undefined): boolean {
  const ops = operations || [];
  if (ops.some(op => op.laser_nest)) return true;
  return ops.length >= MANY_OPERATIONS_SEARCH_THRESHOLD;
}
