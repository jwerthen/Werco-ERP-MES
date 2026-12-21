import React, { useCallback, useEffect, useState } from 'react';
import api from '../../services/api';
import { Button, EmptyState, ErrorState, FormField, useToast } from '../ui';
import { BuildingOfficeIcon } from '@heroicons/react/24/outline';

type RouteRow = {
  id: number;
  min_thickness_in: number;
  max_thickness_in: number;
  work_center_id: number;
  work_center_name?: string | null;
  notes?: string | null;
  is_active: boolean;
};

type WorkCenterOption = { id: number; name: string };

export default function LaserThicknessRoutesTab() {
  const { showToast } = useToast();
  const [routes, setRoutes] = useState<RouteRow[]>([]);
  const [workCenters, setWorkCenters] = useState<WorkCenterOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [minThickness, setMinThickness] = useState('0');
  const [maxThickness, setMaxThickness] = useState('0.125');
  const [workCenterId, setWorkCenterId] = useState('');
  const [notes, setNotes] = useState('');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const [routeRows, centers] = await Promise.all([
        api.getLaserThicknessRoutes(),
        api.getAdminWorkCenterRates(false),
      ]);
      setRoutes(routeRows || []);
      const laserCenters = (centers || []).filter((row: { name?: string; code?: string; work_center_type?: string }) => {
        const haystack = `${row.name || ''} ${row.code || ''} ${row.work_center_type || ''}`.toLowerCase();
        return haystack.includes('laser') || haystack.includes('ermaksan') || haystack.includes('fiber');
      });
      const options = (laserCenters.length ? laserCenters : centers || []).map((row: { id: number; name: string }) => ({
        id: row.id,
        name: row.name,
      }));
      setWorkCenters(options);
      setWorkCenterId(current => current || (options[0]?.id ? String(options[0].id) : ''));
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const handleCreate = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!workCenterId) return;
    setSaving(true);
    try {
      await api.createLaserThicknessRoute({
        min_thickness_in: Number(minThickness),
        max_thickness_in: Number(maxThickness),
        work_center_id: Number(workCenterId),
        notes: notes.trim() || undefined,
      });
      showToast('success', 'Laser thickness rule saved');
      setNotes('');
      await load();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Could not save the thickness rule');
    } finally {
      setSaving(false);
    }
  };

  const handleDeactivate = async (route: RouteRow) => {
    try {
      await api.deleteLaserThicknessRoute(route.id);
      showToast('success', 'Thickness rule switched off');
      await load();
    } catch (err: any) {
      showToast('error', err.response?.data?.detail || 'Could not switch the rule off');
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center py-12">
        <div className="spinner h-8 w-8"></div>
      </div>
    );
  }
  if (loadError) {
    return <ErrorState message="Could not load laser thickness routing." onRetry={load} />;
  }

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-lg font-semibold text-surface-900">Laser thickness routing</h3>
        <p className="mt-1 text-sm text-surface-600">
          When a nest package is imported without a chosen machine, the first matching inclusive inch
          window picks the laser. An explicit work-center choice still wins. Windows may not overlap.
        </p>
      </div>

      <form onSubmit={handleCreate} className="grid grid-cols-1 gap-3 md:grid-cols-5">
        <FormField label="Min thickness (in)" required>
          {field => (
            <input
              {...field}
              type="number"
              min="0"
              step="0.001"
              className="input"
              value={minThickness}
              onChange={event => setMinThickness(event.target.value)}
              required
            />
          )}
        </FormField>
        <FormField label="Max thickness (in)" required>
          {field => (
            <input
              {...field}
              type="number"
              min="0"
              step="0.001"
              className="input"
              value={maxThickness}
              onChange={event => setMaxThickness(event.target.value)}
              required
            />
          )}
        </FormField>
        <FormField label="Laser work center" required>
          {field => (
            <select
              {...field}
              className="input"
              value={workCenterId}
              onChange={event => setWorkCenterId(event.target.value)}
              required
            >
              <option value="">Select a machine</option>
              {workCenters.map(center => (
                <option key={center.id} value={center.id}>{center.name}</option>
              ))}
            </select>
          )}
        </FormField>
        <FormField label="Notes">
          {field => (
            <input
              {...field}
              type="text"
              className="input"
              value={notes}
              onChange={event => setNotes(event.target.value)}
            />
          )}
        </FormField>
        <div className="flex items-end">
          <Button type="submit" disabled={saving || !workCenterId}>
            {saving ? 'Saving…' : 'Add rule'}
          </Button>
        </div>
      </form>

      {routes.length === 0 ? (
        <EmptyState
          icon={BuildingOfficeIcon}
          title="No thickness rules yet"
          description="Without a rule, nest import keeps the shop-wide laser auto-detect."
        />
      ) : (
        <table className="min-w-full divide-y divide-surface-200">
          <thead>
            <tr>
              <th className="px-3 py-2 text-left text-xs font-medium uppercase text-surface-500">Window (in)</th>
              <th className="px-3 py-2 text-left text-xs font-medium uppercase text-surface-500">Machine</th>
              <th className="px-3 py-2 text-left text-xs font-medium uppercase text-surface-500">Notes</th>
              <th className="px-3 py-2 text-left text-xs font-medium uppercase text-surface-500">Status</th>
              <th className="px-3 py-2 text-right text-xs font-medium uppercase text-surface-500">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-surface-200">
            {routes.map(route => (
              <tr key={route.id}>
                <td className="px-3 py-2 text-sm">{route.min_thickness_in} – {route.max_thickness_in}</td>
                <td className="px-3 py-2 text-sm">{route.work_center_name || route.work_center_id}</td>
                <td className="px-3 py-2 text-sm text-surface-600">{route.notes || '—'}</td>
                <td className="px-3 py-2 text-sm">{route.is_active ? 'Active' : 'Off'}</td>
                <td className="px-3 py-2 text-right">
                  {route.is_active && (
                    <button type="button" className="text-sm text-red-600 hover:underline" onClick={() => handleDeactivate(route)}>
                      Switch off
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
