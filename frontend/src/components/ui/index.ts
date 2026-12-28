// UI Components barrel export
export * from './Skeleton';
export * from './LoadingButton';
export * from './SelectField';
export * from './FormField';
export * from './Modal';
export { EmptyState } from './EmptyState';
export { ErrorState } from './ErrorState';
export { useToast, ToastProvider } from './Toast';

// Previously deep-import-only primitives — surfaced here so callers can import
// them from '@/components/ui' alongside the rest of the kit.
export { StatusBadge } from './StatusBadge';
export { Button } from './Button';
export { UnitBadge } from './UnitBadge';
export type { UnitBadgeProps, UnitBadgeSize } from './UnitBadge';
export { LaserNestBadge } from './LaserNestBadge';
export type { ButtonProps, ButtonVariant, ButtonSize } from './Button';
export {
  statusVariant,
  statusColor,
  statusColorMap,
  variantClass as statusVariantClass,
  UNKNOWN_STATUS_CLASS,
} from '../../utils/statusColors';
export type { StatusVariant } from '../../utils/statusColors';
export { Tabs } from './Tabs';
export type { Tab } from './Tabs';
export { ConfirmDialog } from './ConfirmDialog';
export { InputDialog } from './InputDialog';
export type { InputDialogProps } from './InputDialog';
export { Breadcrumbs } from './Breadcrumbs';
export type { Crumb } from './Breadcrumbs';

// Searchable single-select — the type-ahead alternative to a long <select>.
export { ComboBox } from './ComboBox';
export type { ComboBoxProps, ComboBoxOption } from './ComboBox';

// "⋯" row action menu, portaled so a table's overflow wrapper cannot clip it.
export { OverflowMenu } from './OverflowMenu';
export type { OverflowMenuProps, OverflowMenuItem } from './OverflowMenu';

// Generic data table (sort / paginate / select / CSV / responsive / grouped)
export { DataTable, buildCsv, partitionGroups } from './DataTable';
export type {
  DataTableProps,
  DataTableColumn,
  DataTableEmpty,
  DataTableSelection,
  DataTableServerPagination,
  DataTableGroupBy,
  SortDir,
  ColumnAlign,
} from './DataTable';

// Mobile-responsive components
export { MobileDataCard, MobileDataList, ResponsiveDataView } from './MobileDataCard';
export { default as BottomNav } from './BottomNav';
