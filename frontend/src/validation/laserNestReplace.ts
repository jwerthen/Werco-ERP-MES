import { z } from 'zod';
import { NEST_REPLACE_REASONS } from '../utils/nestRevision';

/** Mirrors the server's `CHANGE_NOTES_MAX_LENGTH`. */
export const NEST_CHANGE_NOTES_MAX_LENGTH = 2000;
/** Mirrors `MAX_PLANNED_RUNS` on the laser nest model. */
export const NEST_MAX_PLANNED_RUNS = 9999;

const REASON_VALUES = new Set<string>(NEST_REPLACE_REASONS.map(reason => reason.value));

/**
 * The replace-nest form: the New column (every field held as a string so it can be
 * compared with the current value) plus the reason. The server re-validates all of it
 * (422); these rules only stop a request that would be refused anyway.
 */
export const laserNestReplaceSchema = z.object({
  cnc_number: z.string().trim().max(100, 'CNC number must be at most 100 characters'),
  nest_name: z
    .string()
    .trim()
    .min(1, 'The nest name cannot be blank')
    .max(255, 'Nest name must be at most 255 characters'),
  planned_runs: z
    .string()
    .trim()
    .min(1, 'Enter the planned runs')
    .regex(/^\d+$/, 'Whole sheets only')
    .refine(value => Number(value) >= 1 && Number(value) <= NEST_MAX_PLANNED_RUNS, {
      message: 'Between 1 and 9,999 runs',
    }),
  material: z.string().trim().max(100, 'Material must be at most 100 characters'),
  thickness: z.string().trim().max(50, 'Thickness must be at most 50 characters'),
  sheet_size: z.string().trim().max(100, 'Sheet size must be at most 100 characters'),
  reason_code: z.string().refine(value => REASON_VALUES.has(value), { message: 'Choose a reason' }),
  change_notes: z
    .string()
    .trim()
    .min(1, 'Describe what changed in this nest')
    .max(NEST_CHANGE_NOTES_MAX_LENGTH, `At most ${NEST_CHANGE_NOTES_MAX_LENGTH.toLocaleString()} characters`),
});

export type LaserNestReplaceFormInput = z.input<typeof laserNestReplaceSchema>;
export type LaserNestReplaceFormData = z.output<typeof laserNestReplaceSchema>;
