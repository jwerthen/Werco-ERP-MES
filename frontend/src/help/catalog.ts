import gettingStarted from './content/01-getting-started.md';
import operator from './content/02-operator-shop-floor.md';
import warehouse from './content/03-warehouse.md';
import planner from './content/04-planner-supervisor-manager.md';
import admin from './content/05-administrator-it.md';
import glossary from './content/glossary.md';
import refusals from './content/refusal-poster.md';

export type HelpGuideId =
  | 'getting-started'
  | 'operator'
  | 'warehouse'
  | 'planner'
  | 'admin'
  | 'glossary'
  | 'refusals';

export interface HelpGuide {
  id: HelpGuideId;
  title: string;
  summary: string;
  audience: string;
  markdown: string;
}

export const HELP_GUIDES: HelpGuide[] = [
  {
    id: 'getting-started',
    title: 'Getting Started',
    summary: 'Sign in, find your way around, Dashboard, search, and sessions.',
    audience: 'Everyone',
    markdown: gettingStarted,
  },
  {
    id: 'operator',
    title: 'Operator / Shop-Floor',
    summary: 'Kiosk, clocking time, starting and completing work, quantities and scrap.',
    audience: 'Operators',
    markdown: operator,
  },
  {
    id: 'warehouse',
    title: 'Warehouse',
    summary: 'Receiving, lots, inventory, transfers, and shipping.',
    audience: 'Receiving, shipping, inventory',
    markdown: warehouse,
  },
  {
    id: 'planner',
    title: 'Planner, Supervisor & Manager',
    summary: 'Work orders, scheduling, purchasing, quoting, and quality.',
    audience: 'Planners, supervisors, managers, quality',
    markdown: planner,
  },
  {
    id: 'admin',
    title: 'Administrator & IT',
    summary: 'Users, Employee ID kiosk accounts, Unlock, settings, audit log, and imports.',
    audience: 'Administrators',
    markdown: admin,
  },
  {
    id: 'glossary',
    title: 'Glossary',
    summary: 'Plain-language definitions of shop terms and acronyms.',
    audience: 'Everyone',
    markdown: glossary,
  },
  {
    id: 'refusals',
    title: 'Five things the system will refuse',
    summary: 'Kiosk poster: scrap reasons, tolerance, gauges, sequence, and complete.',
    audience: 'Shop floor',
    markdown: refusals,
  },
];

export function getHelpGuide(id: string | null | undefined): HelpGuide | undefined {
  return HELP_GUIDES.find(guide => guide.id === id);
}

export const DEFAULT_HELP_GUIDE_ID: HelpGuideId = 'getting-started';
