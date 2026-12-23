import React, { useCallback, useEffect, useState } from 'react';
import api from '../../services/api';
import type { EmailRecipientsSettings } from '../../types/emailRecipients';
import { ErrorState, useToast } from '../ui';

export default function EmailRecipientsTab() {
  const { showToast } = useToast();
  const [data, setData] = useState<EmailRecipientsSettings | null>(null);
  const [loadError, setLoadError] = useState(false);
  const [eventKey, setEventKey] = useState('wo.completed');
  const [drafts, setDrafts] = useState<Record<string, number[]>>({});
  const [search, setSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [andonDraft, setAndonDraft] = useState<number[] | null>(null);
  const [andonSearch, setAndonSearch] = useState('');
  const [andonSaving, setAndonSaving] = useState(false);
  const [andonError, setAndonError] = useState('');

  const load = useCallback(async () => {
    setLoadError(false);
    try {
      setData(await api.getEmailRecipients());
    } catch {
      setLoadError(true);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const save = async (ids: number[] | null) => {
    setSaving(true);
    setSaveError('');
    try {
      setData(await api.updateEmailRecipients(eventKey, ids));
      setDrafts(previous => {
        const next = { ...previous };
        delete next[eventKey];
        return next;
      });
      showToast('success', ids === null ? 'Default email recipients restored.' : 'Email recipients saved.');
    } catch {
      setSaveError('Could not save email recipients. Your selections are still here; please try again.');
    } finally {
      setSaving(false);
    }
  };

  if (loadError) return <ErrorState message="Could not load email recipients." onRetry={load} />;
  if (!data)
    return (
      <p role="status" className="py-8 text-surface-500">
        Loading email recipients…
      </p>
    );

  const event = data.events.find(item => item.event_key === eventKey);
  if (!event) return <p>No configurable email notifications are available.</p>;
  const selected = drafts[eventKey] ?? event.user_ids;
  const dirty = drafts[eventKey] !== undefined;
  const query = search.trim().toLowerCase();
  const visibleUsers = data.users.filter(
    user =>
      (user.is_active || selected?.includes(user.id)) && `${user.name} ${user.email}`.toLowerCase().includes(query)
  );
  const selectedNames = (selected ?? []).map(
    id => data.users.find(user => user.id === id)?.name ?? `Unavailable user #${id}`
  );

  const nobodyCount = data.events.filter(item => item.reaches_nobody).length;
  const reachNames = event.reaches_user_ids.map(id => data.users.find(user => user.id === id)?.name ?? `User #${id}`);

  const toggle = (id: number, checked: boolean) => {
    const ids = selected ?? [];
    setDrafts(previous => ({ ...previous, [eventKey]: checked ? [...ids, id] : ids.filter(value => value !== id) }));
  };

  return (
    <section className="space-y-5" aria-labelledby="email-recipients-heading">
      <div>
        <h2 id="email-recipients-heading" className="text-lg font-semibold text-surface-900">
          Email Recipients
        </h2>
        <p className="mt-1 text-sm text-surface-600">
          Choose who receives each automated email for this company. Saved selections control email delivery, including
          the recipients’ own actions. In-app alerts and SMS keep their existing settings.
        </p>
      </div>

      {nobodyCount > 0 && (
        <p role="status" className="text-sm text-amber-700">
          {nobodyCount === 1 ? '1 email type reaches nobody' : `${nobodyCount} email types reach nobody`}:{' '}
          {data.events
            .filter(item => item.reaches_nobody)
            .map(item => item.label)
            .join(', ')}
          .
        </p>
      )}

      <div className="max-w-xl">
        <label htmlFor="email-notification-type" className="block text-sm font-medium text-surface-700 mb-1">
          Email type
        </label>
        <select
          id="email-notification-type"
          className="input w-full"
          value={eventKey}
          disabled={saving}
          onChange={e => {
            setEventKey(e.target.value);
            setSearch('');
            setSaveError('');
          }}
        >
          {Array.from(new Set(data.events.map(item => item.category))).map(category => (
            <optgroup key={category} label={category}>
              {data.events
                .filter(item => item.category === category)
                .map(item => (
                  <option key={item.event_key} value={item.event_key}>
                    {item.label}
                    {item.reaches_nobody ? ' (reaches nobody)' : ''}
                    {drafts[item.event_key] ? ' (unsaved)' : ''}
                  </option>
                ))}
            </optgroup>
          ))}
        </select>
      </div>

      <div className="rounded-lg border border-surface-200 p-4 space-y-4">
        <div>
          <h3 className="font-semibold text-surface-900">{event.label}</h3>
          <p className="text-sm text-surface-500 mt-1">{event.description}</p>
        </div>
        <div className="border border-surface-200 p-3 text-sm" data-testid="email-reach">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-surface-800">Reaches now</span>
            <span className="text-xs text-surface-500">
              {event.audience_source === 'selected'
                ? 'saved recipient list'
                : 'chosen automatically by role and department'}
            </span>
            {event.reaches_nobody && (
              <span className="inline-flex items-center border border-red-300 bg-red-50 px-2 py-0.5 text-xs font-semibold text-red-700">
                Reaches nobody
              </span>
            )}
          </div>
          <p className="mt-1 text-surface-700">
            {reachNames.length ? reachNames.join(', ') : 'No one with a deliverable email address'}
            {event.depends_on_record && <span className="text-surface-500"> — plus the record’s own people</span>}
          </p>
          {dirty && (
            <p className="mt-1 text-xs text-surface-500">
              Shows the saved settings; save to see who your changes reach.
            </p>
          )}
        </div>
        {event.missing_default_emails.length > 0 && !event.is_custom && (
          <p role="status" className="text-sm text-amber-700">
            These default addresses have no active user account in this company:{' '}
            {event.missing_default_emails.join(', ')}. Update the user accounts to enable delivery.
          </p>
        )}
        {selected === null ? (
          <div className="space-y-3">
            <p className="text-sm text-surface-600">
              Recipients are currently chosen automatically by role, department, or record ownership.
            </p>
            <button className="btn-secondary" onClick={() => setDrafts(previous => ({ ...previous, [eventKey]: [] }))}>
              Choose specific recipients
            </button>
          </div>
        ) : (
          <>
            <p className="text-sm text-surface-700" aria-live="polite">
              {selected.length
                ? `${selected.length} selected: ${selectedNames.join(', ')}`
                : 'Nobody selected. Saving this list turns off this email.'}
            </p>
            <label className="block">
              <span className="block text-sm font-medium text-surface-700 mb-1">Find a recipient</span>
              <input
                type="search"
                className="input w-full max-w-xl"
                placeholder="Search by name or email"
                value={search}
                onChange={e => setSearch(e.target.value)}
              />
            </label>
            <fieldset disabled={saving} className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-96 overflow-y-auto">
              <legend className="sr-only">Recipients for {event.label}</legend>
              {visibleUsers.map(user => {
                const checked = selected.includes(user.id);
                const unavailable = !user.is_active || !user.email_deliverable;
                return (
                  <label key={user.id} className="flex items-start gap-3 rounded-lg border border-surface-200 p-3">
                    <input
                      type="checkbox"
                      className="checkbox mt-1"
                      checked={checked}
                      disabled={unavailable && !checked}
                      aria-label={`${user.name} (${user.email})`}
                      onChange={e => toggle(user.id, e.target.checked)}
                    />
                    <span className="min-w-0 text-sm">
                      <span className="block font-medium text-surface-800">{user.name}</span>
                      <span className="block text-surface-500 break-all">{user.email}</span>
                      {unavailable && (
                        <span className="block text-amber-700">
                          {!user.is_active
                            ? 'Inactive account — no email delivery'
                            : 'Needs a deliverable email address'}
                        </span>
                      )}
                    </span>
                  </label>
                );
              })}
            </fieldset>
            {visibleUsers.length === 0 && <p className="text-sm text-surface-500">No matching recipients.</p>}
            {(selected ?? [])
              .filter(id => !data.users.some(user => user.id === id))
              .map(id => (
                <button key={id} className="btn-secondary" disabled={saving} onClick={() => toggle(id, false)}>
                  Remove unavailable user #{id}
                </button>
              ))}
          </>
        )}
        {saveError && (
          <p role="alert" className="text-sm text-red-600">
            {saveError}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-3 border-t border-surface-200 pt-4">
          <button className="btn-primary" disabled={saving || !dirty} onClick={() => void save(selected)}>
            {saving ? 'Saving…' : 'Save recipients'}
          </button>
          {event.is_custom && (
            <button className="btn-secondary" disabled={saving} onClick={() => void save(null)}>
              Restore default recipients
            </button>
          )}
          {dirty && <span className="text-sm text-amber-700">Unsaved changes for this email type</span>}
        </div>
      </div>
      {data.andon_always_notify && (
        <AndonAlwaysNotifyEditor
          users={data.users}
          settings={data.andon_always_notify}
          draft={andonDraft}
          search={andonSearch}
          saving={andonSaving}
          error={andonError}
          onSearch={setAndonSearch}
          onDraft={setAndonDraft}
          onSave={async ids => {
            setAndonSaving(true);
            setAndonError('');
            try {
              const next = await api.updateAndonAlwaysNotify(ids);
              setData(next);
              setAndonDraft(null);
              showToast('success', ids === null ? 'Default Andon always-notify list restored.' : 'Andon always-notify list saved.');
            } catch {
              setAndonError('Could not save the Andon always-notify list. Your selections are still here; please try again.');
            } finally {
              setAndonSaving(false);
            }
          }}
        />
      )}
      <p className="text-xs text-surface-500">
        Account security emails and manually sent documents use their own recipients.
      </p>
    </section>
  );
}

function AndonAlwaysNotifyEditor({
  users,
  settings,
  draft,
  search,
  saving,
  error,
  onSearch,
  onDraft,
  onSave,
}: {
  users: EmailRecipientsSettings['users'];
  settings: NonNullable<EmailRecipientsSettings['andon_always_notify']>;
  draft: number[] | null;
  search: string;
  saving: boolean;
  error: string;
  onSearch: (value: string) => void;
  onDraft: (ids: number[] | null) => void;
  onSave: (ids: number[] | null) => Promise<void>;
}) {
  const selected = draft ?? settings.user_ids;
  const dirty = draft !== null;
  const query = search.trim().toLowerCase();
  const visibleUsers = users.filter(
    user => (user.is_active || selected.includes(user.id)) && `${user.name} ${user.email}`.toLowerCase().includes(query)
  );
  const selectedNames = selected.map(id => users.find(user => user.id === id)?.name ?? `Unavailable user #${id}`);
  const toggle = (id: number, checked: boolean) => {
    onDraft(checked ? [...selected, id] : selected.filter(value => value !== id));
  };

  return (
    <div className="rounded-lg border border-surface-200 p-4 space-y-4" data-testid="andon-always-notify">
      <div>
        <h3 className="font-semibold text-surface-900">Andon always notify</h3>
        <p className="text-sm text-surface-500 mt-1">
          These people are pinged on every Andon call and every SLA escalation, in addition to that tier’s normal
          recipients. The Werco default is Jon Werthen Jr., matched by email.
        </p>
      </div>
      {settings.missing_default_emails.length > 0 && !settings.is_custom && (
        <p role="status" className="text-sm text-amber-700">
          These default addresses have no active user account in this company:{' '}
          {settings.missing_default_emails.join(', ')}.
        </p>
      )}
      <p className="text-sm text-surface-700" aria-live="polite">
        {selected.length ? `${selected.length} selected: ${selectedNames.join(', ')}` : 'Nobody selected. Saving this list turns off the extra Andon ping.'}
      </p>
      <label className="block">
        <span className="block text-sm font-medium text-surface-700 mb-1">Find a person</span>
        <input
          type="search"
          className="input w-full max-w-xl"
          placeholder="Search by name or email"
          value={search}
          onChange={e => onSearch(e.target.value)}
        />
      </label>
      <fieldset disabled={saving} className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-96 overflow-y-auto">
        <legend className="sr-only">Andon always-notify recipients</legend>
        {visibleUsers.map(user => {
          const checked = selected.includes(user.id);
          const unavailable = !user.is_active || !user.email_deliverable;
          return (
            <label key={user.id} className="flex items-start gap-3 rounded-lg border border-surface-200 p-3">
              <input
                type="checkbox"
                className="checkbox mt-1"
                checked={checked}
                disabled={unavailable && !checked}
                aria-label={`Andon always notify ${user.name} (${user.email})`}
                onChange={e => toggle(user.id, e.target.checked)}
              />
              <span className="min-w-0 text-sm">
                <span className="block font-medium text-surface-800">{user.name}</span>
                <span className="block text-surface-500 break-all">{user.email}</span>
              </span>
            </label>
          );
        })}
      </fieldset>
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3 border-t border-surface-200 pt-4">
        <button className="btn-primary" disabled={saving || !dirty} onClick={() => void onSave(selected)}>
          {saving ? 'Saving…' : 'Save Andon always notify'}
        </button>
        {settings.is_custom && (
          <button className="btn-secondary" disabled={saving} onClick={() => void onSave(null)}>
            Restore default Andon always notify
          </button>
        )}
      </div>
    </div>
  );
}
