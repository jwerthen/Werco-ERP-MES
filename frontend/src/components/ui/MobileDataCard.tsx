import React from 'react';
import { ChevronRightIcon } from '@heroicons/react/24/outline';

interface DataField {
  label: string;
  value: React.ReactNode;
  className?: string;
  fullWidth?: boolean;
}

interface MobileDataCardProps {
  title: string;
  subtitle?: string;
  badge?: React.ReactNode;
  /** Identity chips under the title (Laser Nest, unit). Not truncated. */
  meta?: React.ReactNode;
  fields: DataField[];
  actions?: React.ReactNode;
  onClick?: () => void;
  className?: string;
  highlight?: boolean;
}

export function MobileDataCard({
  title,
  subtitle,
  badge,
  meta,
  fields,
  actions,
  onClick,
  className = '',
  highlight = false,
}: MobileDataCardProps) {
  const isClickable = !!onClick;

  const wrapperClass = `
        bg-fd-panel rounded-lg border border-fd-line overflow-hidden
        ${highlight ? 'ring-2 ring-werco-navy-600 ring-offset-2 ring-offset-[#0d1117]' : ''}
        ${isClickable ? 'cursor-pointer active:bg-slate-800 active:scale-[0.99]' : ''}
        transition-all duration-200
        ${className}
      `;

  const cardBody = (
    <>
      {/* Header */}
      <div className="px-4 py-3 border-b border-fd-line flex items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h3 className="font-semibold text-white truncate">{title}</h3>
            {badge}
          </div>
          {meta ? <div className="mt-1 min-w-0">{meta}</div> : null}
          {subtitle && (
            <p className="text-sm text-slate-400 truncate mt-0.5">{subtitle}</p>
          )}
        </div>
        {isClickable && (
          <ChevronRightIcon className="h-5 w-5 text-slate-400 flex-shrink-0" />
        )}
      </div>

      {/* Fields Grid */}
      <div className="px-4 py-3 grid grid-cols-2 gap-x-4 gap-y-2">
        {fields.map((field, index) => (
          <div
            key={index}
            className={`${field.fullWidth ? 'col-span-2' : ''} ${field.className || ''}`}
          >
            <dt className="text-xs text-slate-400 uppercase tracking-wide">
              {field.label}
            </dt>
            <dd className="text-sm font-medium text-slate-100 mt-0.5">
              {field.value}
            </dd>
          </div>
        ))}
      </div>

      {/* Actions */}
      {actions && (
        <div className="px-4 py-3 bg-slate-800/50 border-t border-fd-line flex items-center justify-end gap-2">
          {actions}
        </div>
      )}
    </>
  );

  // A literal role="button" (not a dynamic ternary) is required for the keyboard
  // contract to be statically verifiable; the card holds interactive children
  // (actions), so it can't be a native <button>.
  if (isClickable) {
    return (
      <div
        className={wrapperClass}
        role="button"
        tabIndex={0}
        onClick={onClick}
        onKeyDown={(e) => {
          // Only activate when the card itself is focused — keystrokes bubbling up
          // from focusable children (action buttons) must reach those controls.
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onClick?.();
          }
        }}
      >
        {cardBody}
      </div>
    );
  }

  return <div className={wrapperClass}>{cardBody}</div>;
}

interface MobileDataListProps {
  children: React.ReactNode;
  className?: string;
}

export function MobileDataList({ children, className = '' }: MobileDataListProps) {
  return (
    <div className={`space-y-3 ${className}`}>
      {children}
    </div>
  );
}

interface ResponsiveDataViewProps<T> {
  data: T[];
  renderCard: (item: T, index: number) => React.ReactNode;
  renderTable: () => React.ReactNode;
  loading?: boolean;
  loadingCard?: React.ReactNode;
  loadingTable?: React.ReactNode;
  emptyMessage?: string;
  breakpoint?: 'sm' | 'md' | 'lg';
}

export function ResponsiveDataView<T>({
  data,
  renderCard,
  renderTable,
  loading = false,
  loadingCard,
  loadingTable,
  emptyMessage = 'No data available',
  breakpoint = 'md',
}: ResponsiveDataViewProps<T>) {
  const breakpointClass = {
    sm: 'sm:hidden',
    md: 'md:hidden',
    lg: 'lg:hidden',
  }[breakpoint];

  const tableBreakpointClass = {
    sm: 'hidden sm:block',
    md: 'hidden md:block',
    lg: 'hidden lg:block',
  }[breakpoint];

  if (loading) {
    return (
      <>
        {/* Mobile Loading */}
        <div className={breakpointClass}>
          {loadingCard || (
            <MobileDataList>
              {[...Array(3)].map((_, i) => (
                <div key={i} className="bg-fd-panel rounded-lg border border-fd-line p-4 animate-pulse">
                  <div className="h-5 bg-slate-700 rounded w-1/2 mb-3" />
                  <div className="grid grid-cols-2 gap-3">
                    <div className="h-4 bg-slate-700/50 rounded" />
                    <div className="h-4 bg-slate-700/50 rounded" />
                    <div className="h-4 bg-slate-700/50 rounded" />
                    <div className="h-4 bg-slate-700/50 rounded" />
                  </div>
                </div>
              ))}
            </MobileDataList>
          )}
        </div>

        {/* Desktop Loading */}
        <div className={tableBreakpointClass}>
          {loadingTable || (
            <div className="bg-fd-panel rounded-lg border border-fd-line p-4 animate-pulse">
              <div className="h-8 bg-slate-700 rounded mb-4" />
              {[...Array(5)].map((_, i) => (
                <div key={i} className="h-12 bg-slate-700/50 rounded mb-2" />
              ))}
            </div>
          )}
        </div>
      </>
    );
  }

  if (data.length === 0) {
    return (
      <div className="bg-fd-panel rounded-lg border border-fd-line p-8 text-center">
        <p className="text-slate-400">{emptyMessage}</p>
      </div>
    );
  }

  return (
    <>
      {/* Mobile Card View */}
      <div className={breakpointClass}>
        <MobileDataList>
          {data.map((item, index) => renderCard(item, index))}
        </MobileDataList>
      </div>

      {/* Desktop Table View */}
      <div className={tableBreakpointClass}>{renderTable()}</div>
    </>
  );
}

export default MobileDataCard;
