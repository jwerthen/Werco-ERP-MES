import React from 'react';
import { XMarkIcon } from '@heroicons/react/24/outline';
import { Button, Modal } from '../ui';
import LaserNestPdfPreview from './LaserNestPdfPreview';

export interface LaserNestPdfModalProps {
  /** Nest whose stored PDF is fetched. Null keeps the dialog closed and loads nothing. */
  laserNestId: number | null;
  /** Dialog title, e.g. "CNC# 06779". */
  title: string;
  fileName?: string | null;
  onClose: () => void;
}

/**
 * In-app preview of one nest's stored PDF.
 *
 * The PDF is fetched only while the dialog is open (`LaserNestPdfPreview` mounts
 * with the nest id). Closing unmounts the viewer, revokes the blob URL, and the
 * shared Modal returns focus to the control that opened it. A missing or
 * inaccessible PDF is reported by the preview as "Nest PDF not available"
 * rather than an empty frame. Access stays on GET /laser-nests/{id}/document
 * (tenant scope and document visibility); this dialog does not re-parse the file.
 */
export default function LaserNestPdfModal({ laserNestId, title, fileName, onClose }: LaserNestPdfModalProps) {
  const open = laserNestId != null;
  return (
    <Modal open={open} onClose={onClose} size="7xl" padded={false} ariaLabel={`Preview ${title}`}>
      {open && (
        <>
          <div className="flex items-start justify-between gap-3 border-b border-fd-line px-4 py-3 sm:px-6">
            <div className="min-w-0">
              <h2 className="break-words text-lg font-semibold text-fd-ink">{title}</h2>
              <p className="text-sm text-fd-mute">Laser nest PDF</p>
            </div>
            <Button variant="secondary" size="sm" onClick={onClose} aria-label="Close preview" className="shrink-0">
              <XMarkIcon className="h-5 w-5" aria-hidden="true" />
            </Button>
          </div>
          <div className="p-3 sm:p-4">
            <LaserNestPdfPreview laserNestId={laserNestId} fileName={fileName} heightClassName="h-[70vh]" />
          </div>
        </>
      )}
    </Modal>
  );
}
