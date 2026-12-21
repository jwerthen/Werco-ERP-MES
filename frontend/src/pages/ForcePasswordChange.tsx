import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { FormField } from '../components/ui';
import { getDefaultLandingPath } from '../utils/defaultLanding';

export default function ForcePasswordChange() {
  const { user, logout, refreshUser } = useAuth();
  const navigate = useNavigate();
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (newPassword !== confirm) {
      setError('The two passwords do not match.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      await api.changeOwnPassword({ current_password: currentPassword, new_password: newPassword });
      const refreshed = await refreshUser();
      navigate(getDefaultLandingPath(refreshed.role), { replace: true });
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : 'Could not change your password.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="min-h-screen bg-fd-bg flex items-center justify-center p-6">
      <div className="card w-full max-w-md space-y-4">
        <h1 className="text-xl font-semibold text-fd-ink">Choose a new password</h1>
        <p className="text-sm text-fd-mute">
          This account still has a temporary password. Set your own password before using Werco.
        </p>
        <form onSubmit={handleSubmit} className="space-y-4">
          <FormField label="Current password" required>
            {(field) => (
              <input
                {...field}
                type="password"
                className="input"
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                required
                autoComplete="current-password"
              />
            )}
          </FormField>
          <FormField label="New password" required help="At least 12 characters, and no common word or pattern.">
            {(field) => (
              <input
                {...field}
                type="password"
                className="input"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                required
                minLength={12}
                autoComplete="new-password"
              />
            )}
          </FormField>
          <FormField label="Confirm new password" required>
            {(field) => (
              <input
                {...field}
                type="password"
                className="input"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                required
                minLength={12}
                autoComplete="new-password"
              />
            )}
          </FormField>
          {error && (
            <p role="alert" className="text-sm text-red-600">
              {error}
            </p>
          )}
          <button type="submit" className="btn-primary w-full" disabled={saving}>
            {saving ? 'Saving…' : 'Save password'}
          </button>
        </form>
        <button
          type="button"
          className="btn-secondary w-full"
          onClick={() => {
            logout();
            navigate('/login');
          }}
        >
          Sign out
        </button>
        {user?.email && <p className="text-xs text-fd-mute">Signed in as {user.email}</p>}
      </div>
    </div>
  );
}
