import React, { useMemo } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { QuestionMarkCircleIcon } from '@heroicons/react/24/outline';
import { PageHeader } from '../components/ui/PageHeader';
import { DEFAULT_HELP_GUIDE_ID, HELP_GUIDES, getHelpGuide, type HelpGuideId } from '../help/catalog';
import MarkdownView from '../help/MarkdownView';
import { useHelp } from '../context/HelpContext';

export default function HelpCenter() {
  const { guideId } = useParams<{ guideId?: string }>();
  const navigate = useNavigate();
  const { openHelp } = useHelp();
  const selected = getHelpGuide(guideId) ?? getHelpGuide(DEFAULT_HELP_GUIDE_ID)!;

  const groups = useMemo(
    () => [
      { label: 'Role guides', ids: ['getting-started', 'operator', 'warehouse', 'planner', 'admin'] as HelpGuideId[] },
      { label: 'Reference', ids: ['glossary', 'refusals'] as HelpGuideId[] },
    ],
    []
  );

  return (
    <div className="space-y-4" data-testid="help-center">
      <PageHeader
        title="Help Center"
        description="Role guides, the glossary, and the kiosk refusal poster — the same text as the onboarding library."
        icon={<QuestionMarkCircleIcon className="h-7 w-7 text-fd-blue" />}
        actions={
          <button
            type="button"
            onClick={() => openHelp(selected.id)}
            className="rounded-[3px] border border-fd-line bg-fd-sunken px-3 py-1.5 text-sm text-fd-body hover:text-fd-ink"
          >
            Open in drawer
          </button>
        }
      />

      <div className="grid gap-4 lg:grid-cols-[16rem_minmax(0,1fr)]">
        <nav aria-label="Help guides" className="space-y-4 rounded border border-fd-line bg-fd-panel p-3">
          {groups.map(group => (
            <div key={group.label}>
              <p className="mb-1 font-mono text-[10px] uppercase tracking-[0.14em] text-fd-mute">{group.label}</p>
              <ul className="space-y-1">
                {group.ids.map(id => {
                  const guide = HELP_GUIDES.find(item => item.id === id)!;
                  const active = guide.id === selected.id;
                  return (
                    <li key={guide.id}>
                      <Link
                        to={`/help/${guide.id}`}
                        className={`block rounded px-2 py-1.5 text-sm ${
                          active ? 'bg-fd-blue/15 font-semibold text-fd-ink' : 'text-fd-body hover:bg-white/5'
                        }`}
                      >
                        {guide.title}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>

        <article className="rounded border border-fd-line bg-fd-panel p-4 sm:p-6">
          <p className="mb-3 text-xs text-fd-mute">{selected.audience}</p>
          <MarkdownView
            source={selected.markdown}
            onOpenGuide={id => navigate(`/help/${id}`)}
          />
        </article>
      </div>
    </div>
  );
}
