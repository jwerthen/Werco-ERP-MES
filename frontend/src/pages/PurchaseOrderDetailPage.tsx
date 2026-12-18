import React from 'react';
import { Navigate, useNavigate, useParams } from 'react-router-dom';
import PurchaseOrderDetail from '../components/operations/PurchaseOrderDetail';
import { Breadcrumbs } from '../components/ui/Breadcrumbs';
import { getBreadcrumbParent } from '../utils/routeMeta';

/**
 * Full-page purchase order. Notification clicks, the Purchasing list, and the
 * legacy `/purchasing?po=` query all land here so received lines and PO details
 * are on the page rather than in the old header-fields modal.
 */
export default function PurchaseOrderDetailPage() {
  const { poId } = useParams();
  const navigate = useNavigate();
  const id = poId && /^[1-9]\d*$/.test(poId) ? Number(poId) : 0;

  if (!id) {
    return <Navigate to="/purchasing" replace />;
  }

  const parent = getBreadcrumbParent(`/purchasing/${id}`) ?? {
    label: 'Purchase Orders',
    href: '/purchasing',
  };

  return (
    <div className="space-y-4">
      <Breadcrumbs crumbs={[parent, { label: `PO ${id}` }]} />
      <PurchaseOrderDetail
        id={id}
        layout="page"
        onClose={() => navigate('/purchasing')}
        onSaved={() => undefined}
        onLoaded={() => undefined}
      />
    </div>
  );
}
