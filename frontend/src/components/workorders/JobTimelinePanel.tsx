import React, { useCallback } from 'react';
import api from '../../services/api';
import { TimelineCategory, TimelineQuery } from '../../types/jobPlanning';
import EntityTimelinePanel from '../timeline/EntityTimelinePanel';

const categories: readonly TimelineCategory[] = [
  'job',
  'production',
  'labor',
  'material',
  'quality',
  'blocker',
  'audit',
];

/** The work order's job timeline: the shared timeline panel behind a "Job timeline" toggle. */
export default function JobTimelinePanel({ workOrderId }: { workOrderId: number }) {
  const load = useCallback(
    (params: TimelineQuery<TimelineCategory>) => api.getWorkOrderTimeline(workOrderId, params),
    [workOrderId]
  );
  return (
    <EntityTimelinePanel
      entityKey={workOrderId}
      load={load}
      categories={categories}
      paramPrefix="timeline"
      sectionId="job-timeline"
      toggleLabel="Job timeline"
    />
  );
}
