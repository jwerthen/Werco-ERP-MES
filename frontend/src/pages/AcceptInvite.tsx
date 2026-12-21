import React, { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import api from '../services/api';
import { FormField } from '../components/ui';

const passwordRequirements = [
  'At least 12 characters',
  'No common words or patterns like password, admin, welcome, or werco',
];

export default function AcceptInvite() {
  const { token } = useParams<{ token: string }>();
  const navigate = useNavigate();
  const [preview, setPreview] = useState<{ first_name: string; last_name: string; email: string } | null>(null);
  const [loadError, setLoadError] = useState('');
  const [password, setPassword] = useState('');
  const [confirm, setConfirm] = useState('');
  const [submitError, setSubmitError] = useState('');
  const [saving, setSaving] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (!token) {
      setLoadError('This invite link is invalid or has expired');
      return;
    }
    let active = true;
    api
      .previewUserInvite(token)
      .then((data) => {
        if (active) setPreview(data);
      })
      .catch(() => {
        if (active) setLoadError('This invite link is invalid or has expired');
      });
    return () => {
      active = false;
    };
  }, [token]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token) return;
    if (password !== confirm) {
      setSubmitError('The two passwords do not match.');
      return;
    }
    setSaving(true);
    setSubmitError('');
    try {
      await api.acceptUserInvite(token, password);
      setDone(true);
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setSubmitError(typeof detail === 'string' ? detail : 'Could not set your password.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="min-h-screen bg-fd-bg flex items-center justify-center p-6">
      <div className="card w-full max-w-md space-y-4">
        <h1 className="text-xl font-semibold text-fd-ink">Set your password</h1>
        {loadError && (
          <p role="alert" className="text-sm text-red-600">
            {loadError}
          </p>
        )}
        {preview && !done && (
          <>
            <p className="text-sm text-fd-mute">
              Welcome, {preview.first_name} {preview.last_name}. Choose a password for {preview.email}.
            </p>
            <form onSubmit={handleSubmit} className="space-y-4">
              <FormField
                label="Password"
                required
                help={passwordRequirements.join(' · ')}
              >
                {(field) => (
                  <input
                    {...field}
                    type="password"
                    className="input"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    minLength={12}
                    autoComplete="new-password"
                  />
                )}
              </FormField>
              <FormField label="Confirm password" required>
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
              {submitError && (
                <p role="alert" className="text-sm text-red-600">
                  {submitError}
                </p>
              )}
              <button type="submit" className="btn-primary w-full" disabled={saving}>
                {saving ? 'Saving…' : 'Save password'}
              </button>
            </form>
          </>
        )}
        {done && (
          <div className="space-y-3">
            <p className="text-sm text-fd-ink">Your password is set. Sign in with your email and the password you chose.</p>
            <button type="button" className="btn-primary w-full" onClick={() => navigate('/login')}>
              Go to sign in
            </button>
          </div>
        )}
        <p className="text-xs text-fd-mute">
          Already have an account? <Link to="/login">Sign in</Link>
        </p>
      </div>
    </div>
  );
}
