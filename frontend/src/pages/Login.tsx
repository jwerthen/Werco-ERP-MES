import React, { useState, useEffect, useMemo } from 'react';
import { useNavigate, useLocation, Link } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { getDefaultLandingPath, safeReturnPath } from '../utils/defaultLanding';
import { passwordSessionMustChange } from '../utils/passwordChangeGate';
import { Modal } from '../components/ui/Modal';
import FloorPinPad from '../components/auth/FloorPinPad';
import { useFloorPinPrompt } from '../hooks/useFloorPinPrompt';
import {
  badgeSignOnErrorMessage,
  FLOOR_PIN_REAUTH_MESSAGE,
  isBadgeSignOnCancelled,
  signOnWithBadge,
} from '../services/badgeSignOn';
import { consumeSignInNotice, PIN_REAUTH_REASON } from '../utils/signInNotice';
import {
  ShieldCheckIcon,
  LockClosedIcon,
  UserIcon,
  EyeIcon,
  EyeSlashIcon,
  ArrowRightIcon,
} from '@heroicons/react/24/outline';

// Foundry blueprint grid texture
const gridTex: React.CSSProperties = {
  backgroundImage:
    'linear-gradient(rgba(36,48,68,.25) 1px,transparent 1px),linear-gradient(90deg,rgba(36,48,68,.25) 1px,transparent 1px)',
  backgroundSize: '28px 28px',
};

const LOGIN_FAILED = 'Login failed. Please try again.';

/**
 * The sign-in refusal to show. A string `detail` verbatim; a structured badge
 * refusal (`floor_pin_not_set`) by its `message` — never the raw object, which
 * would crash the render.
 */
function loginErrorText(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object') return badgeSignOnErrorMessage(err, LOGIN_FAILED) ?? LOGIN_FAILED;
  return LOGIN_FAILED;
}

export default function Login() {
  // `identifier` is the password mode's sign-in name: POST /auth/login resolves an
  // EMAIL OR AN EMPLOYEE ID, so this is deliberately not called `email`.
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [employeeId, setEmployeeId] = useState('');
  // 'employee' = passwordless badge (POST /auth/employee-login, no password field).
  // 'email'    = identifier + password (POST /auth/login). The literals are the
  //              pre-existing wire-agnostic mode keys; ?kiosk=1 pins 'employee'.
  const [loginMode, setLoginMode] = useState<'employee' | 'email'>('email');
  const [showPassword, setShowPassword] = useState(false);
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [focusedField, setFocusedField] = useState<string | null>(null);
  const { login, loginWithEmployeeId } = useAuth();
  // Badge Only: a badge with a floor PIN draws the PIN step in place of the form.
  const pinPrompt = useFloorPinPrompt();
  const [pinBadge, setPinBadge] = useState<string | null>(null);
  const navigate = useNavigate();
  const location = useLocation();
  const kioskParam = useMemo(() => new URLSearchParams(location.search).get('kiosk'), [location.search]);
  const forceEmployeeMode = kioskParam === '1';
  const idleReturn = new URLSearchParams(location.search).get('reason') === 'idle';
  // The API client ended a badge session over the floor-PIN rule (floor_pin_reauth_required).
  const pinReauthReturn = new URLSearchParams(location.search).get('reason') === PIN_REAUTH_REASON;
  const resumeEmployeeMode =
    (idleReturn || pinReauthReturn) && new URLSearchParams(location.search).get('mode') === 'employee';
  // The reason the client left for this screen (shown once), else this page's own copy.
  const [signInNotice, setSignInNotice] = useState<string | null>(null);
  useEffect(() => {
    const notice = consumeSignInNotice();
    if (notice) setSignInNotice(notice);
  }, []);
  const reauthNotice = signInNotice ?? (pinReauthReturn ? FLOOR_PIN_REAUTH_MESSAGE : null);

  useEffect(() => {
    if (forceEmployeeMode || resumeEmployeeMode) {
      setLoginMode('employee');
    }
  }, [forceEmployeeMode, resumeEmployeeMode]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError('');
    setLoading(true);

    try {
      if (loginMode === 'employee') {
        const rawEmployeeId = employeeId.trim();
        if (rawEmployeeId.length === 0) {
          throw new Error('Employee ID required');
        }

        // Numeric-only input is treated as a badge ID and normalized to 4 digits.
        const digitsOnly = rawEmployeeId.replace(/\D/g, '');
        const employeeLoginId = /^\d+$/.test(rawEmployeeId) ? digitsOnly.slice(-4).padStart(4, '0') : rawEmployeeId;

        setPinBadge(employeeLoginId);
        await signOnWithBadge((...pin) => loginWithEmployeeId(employeeLoginId, ...pin), pinPrompt.prompter);
      } else {
        await login(identifier, password);
      }

      // Role-based default landing (see utils/defaultLanding.ts). Only the post-login
      // DEFAULT is decided here; deep links elsewhere in the app are unaffected.
      let landingPath = '/';
      try {
        const storedUser = sessionStorage.getItem('user');
        const signedInUser = storedUser ? JSON.parse(storedUser) : null;
        landingPath = passwordSessionMustChange(signedInUser)
          ? '/change-password'
          : getDefaultLandingPath(signedInUser?.role);
      } catch {
        // Ignore parsing issues and fall back to the classic dashboard.
      }
      const requestedPath =
        safeReturnPath(location.state?.from) ?? safeReturnPath(new URLSearchParams(location.search).get('returnTo'));
      navigate(forceEmployeeMode ? landingPath : (requestedPath ?? landingPath), { replace: true });
    } catch (err: unknown) {
      // Back on the PIN step = back to the badge field, not a failed sign-in.
      if (isBadgeSignOnCancelled(err)) return;
      setError(loginErrorText(err));
    } finally {
      setLoading(false);
    }
  };

  const fieldFocusRing = (field: string): React.CSSProperties =>
    focusedField === field
      ? { borderColor: 'var(--fd-blue)', boxShadow: '0 0 0 3px rgba(47,129,247,0.12)' }
      : { borderColor: 'var(--fd-line)' };

  return (
    <div className="min-h-screen flex font-sans" style={{ background: 'var(--fd-canvas)' }}>
      <Modal open={recoveryOpen} onClose={() => setRecoveryOpen(false)} size="sm">
        <h2 className="text-lg font-semibold text-fd-ink">Reset your password</h2>
        <p className="mt-3 text-fd-body">
          Ask your Werco administrator or supervisor to reset your password in Users. Give them your employee ID or
          company email so they can find your account.
        </p>
        <p className="mt-3 text-sm text-fd-mute">
          This workspace uses administrator-assisted recovery. No reset email has been sent.
        </p>
        <button type="button" className="btn-primary mt-5" onClick={() => setRecoveryOpen(false)}>
          Back to sign in
        </button>
      </Modal>
      {/* Left — Brand instrument panel */}
      <div
        className="hidden lg:block lg:w-[52%] relative overflow-hidden"
        style={{ background: 'var(--fd-panel)', borderRight: '1px solid var(--fd-line)' }}
      >
        <div className="absolute inset-0 opacity-50" style={gridTex} />
        <div
          className="absolute"
          style={{
            top: '15%',
            left: '12%',
            width: 320,
            height: 320,
            borderRadius: '50%',
            background: 'rgba(47,129,247,.1)',
            filter: 'blur(90px)',
          }}
        />

        <div className="relative z-10 h-full p-12 flex flex-col justify-between box-border">
          {/* Logo + live chip */}
          <div className="flex items-center gap-3">
            <img src="/Werco_Logo-PNG.png" alt="Werco Manufacturing" className="h-[30px] brightness-0 invert" />
            <span
              className="font-mono text-[10px] tracking-[0.1em] text-fd-green px-1.5 py-1 rounded-[3px]"
              style={{ border: '1px solid var(--fd-line)' }}
            >
              SECURE SIGN-IN
            </span>
          </div>

          {/* Headline + metrics */}
          <div>
            <div className="font-mono text-xs text-fd-blue tracking-[0.2em] mb-[18px]">ERP // MES</div>
            <h1 className="text-[44px] font-extrabold leading-[1.05] tracking-[-0.02em] m-0 text-fd-ink">
              Built for What Flies,
              <br />
              Fights &amp; Powers
              <br />
              <span className="text-fd-blue">the Future.</span>
            </h1>

            <div className="grid grid-cols-3 gap-2.5 mt-8 max-w-[440px]">
              {[
                ['24H', 'RFQ RESPONSE'],
                ['95%+', 'ON-TIME'],
                ['99%+', 'FIRST-PASS'],
              ].map(([v, l]) => (
                <div
                  key={l}
                  className="p-3.5 rounded-[3px]"
                  style={{ border: '1px solid var(--fd-line)', background: 'var(--fd-raised)' }}
                >
                  <div className="font-mono text-2xl font-bold text-fd-ink tabular-nums">{v}</div>
                  <div className="font-mono text-[9.5px] text-fd-mute tracking-[0.1em] mt-1.5">{l}</div>
                </div>
              ))}
            </div>
          </div>

          <div className="font-mono text-[11px] text-fd-faint tracking-[0.12em]">
            AS9100D · ISO 9001 · CMMC L2 · ITAR
          </div>
        </div>
      </div>

      {/* Right — Form */}
      <div className="flex-1 flex items-center justify-center p-8 relative">
        <div className="absolute inset-0 opacity-[0.25]" style={gridTex} aria-hidden="true" />
        <div className="w-full max-w-[380px] relative z-10">
          {/* Mobile logo */}
          <div className="lg:hidden text-center mb-8">
            <img
              src="/Werco_Logo-PNG.png"
              alt="Werco Manufacturing"
              className="h-12 mx-auto mb-2 brightness-0 invert"
            />
            <p className="font-mono text-[11px] tracking-[0.18em] text-fd-mute uppercase">ERP // MES</p>
          </div>

          {/* Auth card */}
          <div
            className="relative p-9"
            style={{
              background: 'var(--fd-panel)',
              border: '1px solid var(--fd-line)',
              borderRadius: 'var(--fd-radius-lg)',
            }}
          >
            {/* Top accent bar */}
            <div
              className="absolute top-[-1px] left-[-1px] right-[-1px] h-0.5"
              style={{ background: 'var(--fd-blue)' }}
            />

            <div className="font-mono text-[11px] text-fd-mute tracking-[0.18em]">AUTHENTICATE</div>
            <h2 className="text-2xl font-bold text-fd-ink mt-2.5 mb-1">Sign in</h2>
            <p className="text-[13.5px] text-fd-mute mb-6">Access your production dashboard.</p>
            {idleReturn && (
              <p
                role="status"
                className="mb-5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-fd-body"
              >
                Signed out after inactivity. Sign in with your own badge or account to return to your work. This did not
                check you out of your job.
              </p>
            )}
            {reauthNotice && (
              <p
                role="status"
                className="mb-5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-fd-body"
              >
                {reauthNotice}
              </p>
            )}

            {pinPrompt.prompt && (
              <FloorPinPad
                variant="desk"
                error={pinPrompt.prompt.error}
                verifying={pinPrompt.prompt.verifying}
                attempt={pinPrompt.prompt.attempt}
                onSubmit={pinPrompt.submit}
                onCancel={pinPrompt.cancel}
                badgeLabel={pinBadge}
                final={pinPrompt.prompt.final}
              />
            )}

            {/* Hidden, not unmounted, while the PIN step is up: Back returns to the same form. */}
            <form onSubmit={handleSubmit} className={pinPrompt.prompt ? 'hidden' : 'flex flex-col gap-[18px]'}>
              {/* Mode toggle */}
              <div
                className={`grid grid-cols-2 overflow-hidden rounded-[3px] ${forceEmployeeMode ? 'opacity-70 pointer-events-none' : ''}`}
                style={{ border: '1px solid var(--fd-line)' }}
              >
                {(['employee', 'email'] as const).map(m => (
                  <button
                    key={m}
                    type="button"
                    onClick={() => setLoginMode(m)}
                    className="py-2.5 px-2 font-mono text-[11px] font-semibold tracking-[0.08em] uppercase transition-colors"
                    style={
                      loginMode === m
                        ? { background: 'var(--fd-blue)', color: '#04101f' }
                        : { background: 'transparent', color: 'var(--fd-mute)' }
                    }
                  >
                    {m === 'employee' ? 'Badge Only' : 'Password'}
                  </button>
                ))}
              </div>

              {error && (
                <div className="alert alert-danger animate-fade-in text-sm">
                  <span>{error}</span>
                </div>
              )}

              {loginMode === 'employee' ? (
                <div>
                  <label
                    htmlFor="employeeId"
                    className="block font-mono text-[10px] uppercase tracking-[0.14em] text-fd-body mb-1.5"
                  >
                    Employee / Badge ID
                  </label>
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <LockClosedIcon
                        className="h-[17px] w-[17px]"
                        style={{ color: focusedField === 'employeeId' ? 'var(--fd-blue)' : 'var(--fd-faint)' }}
                      />
                    </div>
                    <input
                      id="employeeId"
                      type="text"
                      aria-label="Employee / Badge ID"
                      inputMode="text"
                      maxLength={50}
                      required
                      value={employeeId}
                      aria-describedby="employeeIdFormatHint employeeIdBadgeOnlyHint"
                      onChange={e => setEmployeeId(e.target.value.replace(/[^A-Za-z0-9\-_]/g, '').slice(0, 50))}
                      onFocus={() => setFocusedField('employeeId')}
                      onBlur={() => setFocusedField(null)}
                      className="w-full font-mono text-base text-fd-ink rounded-[3px] pl-10 pr-4 py-2.5 outline-none transition-all min-h-[44px]"
                      style={{ background: 'var(--fd-sunken)', border: '1px solid', ...fieldFocusRing('employeeId') }}
                      placeholder="0000 or EMP-1001"
                      autoComplete="off"
                    />
                  </div>
                  <p id="employeeIdFormatHint" className="font-mono text-[9.5px] tracking-[0.1em] text-fd-mute mt-1.5">
                    Use your employee ID or 4-digit badge ID.
                  </p>
                  <p id="employeeIdBadgeOnlyHint" className="font-mono text-[9.5px] tracking-[0.1em] text-fd-mute mt-1">
                    No password — your badge signs you in. A badge with a floor PIN asks for it next.
                  </p>
                </div>
              ) : (
                <>
                  <div>
                    <label
                      htmlFor="email"
                      className="block font-mono text-[10px] uppercase tracking-[0.14em] text-fd-body mb-1.5"
                    >
                      Email or Employee ID
                    </label>
                    <div className="relative">
                      <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                        <UserIcon
                          className="h-[17px] w-[17px]"
                          style={{ color: focusedField === 'identifier' ? 'var(--fd-blue)' : 'var(--fd-faint)' }}
                        />
                      </div>
                      {/* `id`/`name` stay "email": they are the key browsers filed this
                          origin's saved credentials under, and the Playwright fixtures
                          select on input[name="email"]. `autoComplete="username"` is what
                          actually tells the password manager this is the sign-in name, and
                          type="text" is required — type="email" would make the browser
                          refuse to submit a bare employee ID. */}
                      <input
                        id="email"
                        name="email"
                        type="text"
                        aria-label="Email or Employee ID"
                        required
                        value={identifier}
                        onChange={e => setIdentifier(e.target.value)}
                        onFocus={() => setFocusedField('identifier')}
                        onBlur={() => setFocusedField(null)}
                        className="w-full font-mono text-base text-fd-ink rounded-[3px] pl-10 pr-4 py-2.5 outline-none transition-all min-h-[44px]"
                        style={{ background: 'var(--fd-sunken)', border: '1px solid', ...fieldFocusRing('identifier') }}
                        placeholder="you@werco.com or EMP-1001"
                        autoComplete="username"
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor="password"
                      className="block font-mono text-[10px] uppercase tracking-[0.14em] text-fd-body mb-1.5"
                    >
                      Password
                    </label>
                    <div className="relative">
                      <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                        <LockClosedIcon
                          className="h-[17px] w-[17px]"
                          style={{ color: focusedField === 'password' ? 'var(--fd-blue)' : 'var(--fd-faint)' }}
                        />
                      </div>
                      <input
                        id="password"
                        name="password"
                        type={showPassword ? 'text' : 'password'}
                        aria-label="Password"
                        required
                        value={password}
                        onChange={e => setPassword(e.target.value)}
                        onFocus={() => setFocusedField('password')}
                        onBlur={() => setFocusedField(null)}
                        className="w-full font-mono text-base text-fd-ink rounded-[3px] pl-10 pr-10 py-2.5 outline-none transition-all min-h-[44px]"
                        style={{ background: 'var(--fd-sunken)', border: '1px solid', ...fieldFocusRing('password') }}
                        placeholder="Enter your password"
                        autoComplete="current-password"
                      />
                      <button
                        type="button"
                        onClick={() => setShowPassword(!showPassword)}
                        aria-label={showPassword ? 'Hide password' : 'Show password'}
                        aria-pressed={showPassword}
                        className="absolute inset-y-0 right-0 pr-3 flex items-center text-fd-faint hover:text-fd-body transition-colors"
                      >
                        {showPassword ? (
                          <EyeSlashIcon className="h-[18px] w-[18px]" />
                        ) : (
                          <EyeIcon className="h-[18px] w-[18px]" />
                        )}
                      </button>
                    </div>
                  </div>
                </>
              )}

              {loginMode === 'email' && (
                <div className="flex justify-end -mt-2">
                  <button
                    type="button"
                    onClick={() => setRecoveryOpen(true)}
                    className="font-mono text-[11px] text-fd-blue hover:text-blue-400 transition-colors"
                  >
                    Forgot password?
                  </button>
                </div>
              )}

              <button type="submit" disabled={loading} className="btn-primary btn-block w-full">
                {loading ? (
                  <span className="flex items-center justify-center gap-2">
                    <span className="spinner h-4 w-4" aria-hidden="true" />
                    Signing in…
                  </span>
                ) : (
                  <span className="flex items-center justify-center gap-2">
                    Sign In
                    <ArrowRightIcon className="w-4 h-4" />
                  </span>
                )}
              </button>
            </form>

            {/* Create account */}
            <div className="mt-5 text-center">
              <p className="text-sm text-fd-mute">
                Don&apos;t have an account?{' '}
                <Link to="/register" className="text-fd-blue font-semibold hover:text-blue-400 transition-colors">
                  Create one
                </Link>
              </p>
            </div>

            {/* Security strip */}
            <div
              className="mt-5 pt-4 flex items-center justify-center gap-2 text-fd-mute"
              style={{ borderTop: '1px solid var(--fd-line)' }}
            >
              <ShieldCheckIcon className="h-[15px] w-[15px]" />
              <span className="font-mono text-[10.5px] tracking-[0.08em]">256-BIT ENCRYPTED</span>
            </div>
          </div>

          {/* Mobile compliance */}
          <div className="lg:hidden mt-6 text-center font-mono text-[10px] tracking-[0.14em] text-fd-faint">
            AS9100D · ISO 9001 · CMMC L2 · ITAR
          </div>
        </div>
      </div>
    </div>
  );
}
