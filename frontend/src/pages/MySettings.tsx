/**
 * My Settings — the per-user notification settings page (`/settings`).
 *
 * PR 4 ships the SMS slice only: mobile number capture, per-event SMS opt-ins,
 * and a test send, all in the self-contained `<SmsSettingsSection>`. PR 3 of the
 * notifications plan fills in the rest of this page — the full in-app / email /
 * digest preference matrix and digest scheduling — by adding sections alongside
 * it rather than rewriting it.
 *
 * The Password section (`<PasswordSettingsSection>`) lets each person change their
 * own password through `POST /users/change-password`.
 *
 * Auth-only: every authenticated role manages their own settings here; nothing on
 * this page reads or writes another user's data.
 */

import React from 'react';
import { Link } from 'react-router-dom';
import { BellIcon } from '@heroicons/react/24/outline';
import PasswordSettingsSection from '../components/settings/PasswordSettingsSection';
import SmsSettingsSection from '../components/settings/SmsSettingsSection';
import { Button } from '../components/ui';
import { PageHeader } from '../components/ui/PageHeader';

export default function MySettings() {
  return (
    <div className="space-y-4">
      <PageHeader
        title="My Settings"
        description="How and where Werco reaches you, and your password"
        actions={
          <Link to="/notifications">
            <Button variant="secondary" size="sm">
              <BellIcon className="mr-1.5 h-4 w-4" aria-hidden="true" />
              View notifications
            </Button>
          </Link>
        }
      />

      <SmsSettingsSection />

      <PasswordSettingsSection />
    </div>
  );
}
