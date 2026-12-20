import React from 'react';
import { QuestionMarkCircleIcon } from '@heroicons/react/24/outline';
import { useHelp } from '../../context/HelpContext';
import type { HelpGuideId } from '../../help/catalog';

interface HelpButtonProps {
  compact?: boolean;
  guideId?: HelpGuideId;
  className?: string;
}

export default function HelpButton({ compact = false, guideId, className = '' }: HelpButtonProps) {
  const { openHelp } = useHelp();
  return (
    <button
      type="button"
      onClick={() => openHelp(guideId)}
      className={`inline-flex items-center justify-center rounded-[3px] text-fd-mute transition-colors hover:text-fd-body ${
        compact ? 'h-11 min-w-11 px-2.5' : 'h-[34px] w-[34px]'
      } ${className}`}
      style={{ background: 'var(--fd-sunken)', border: '1px solid var(--fd-line)' }}
      aria-label="Help"
      data-testid="help-button"
      data-tour="help-center"
    >
      <QuestionMarkCircleIcon className={compact ? 'h-6 w-6' : 'h-5 w-5'} />
      {compact && <span className="ml-1.5 font-mono text-xs font-semibold uppercase tracking-[0.08em]">Help</span>}
    </button>
  );
}
