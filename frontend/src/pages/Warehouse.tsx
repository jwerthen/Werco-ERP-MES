import { PageHeader } from '../components/ui/PageHeader';
import { Tabs } from '../components/ui/Tabs';
import React from 'react';
import { useSearchParams } from 'react-router-dom';
import { ArchiveBoxIcon, InboxArrowDownIcon, PaperAirplaneIcon } from '@heroicons/react/24/outline';

import InventoryPage from './Inventory';
import ReceivingPage from './Receiving';
import ShippingPage from './Shipping';

type WarehouseTab = 'inventory' | 'receiving' | 'shipping';

const tabs = [
  { id: 'inventory' as const, label: 'Inventory', icon: ArchiveBoxIcon },
  { id: 'receiving' as const, label: 'Receiving & Inspection', icon: InboxArrowDownIcon },
  { id: 'shipping' as const, label: 'Shipping', icon: PaperAirplaneIcon },
];

export default function Warehouse() {
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = searchParams.get('tab');
  const activeTab: WarehouseTab =
    requestedTab === 'receiving' || requestedTab === 'shipping' ? requestedTab : 'inventory';

  const handleTabChange = (tab: WarehouseTab) => {
    if (activeTab === tab) return;
    const nextParams = new URLSearchParams(searchParams);
    nextParams.set('tab', tab);
    setSearchParams(nextParams);
  };

  const warehouseTabs = tabs.map(tab => ({
    ...tab,
    panelId: `warehouse-panel-${tab.id}`,
  }));
  const panelId = `warehouse-panel-${activeTab}`;

  return (
    <div className="space-y-4">
      <PageHeader title="Warehouse" description="Inventory, receiving, and shipping in one place" />

      <Tabs
        tabs={warehouseTabs}
        activeTab={activeTab}
        onChange={tabId => handleTabChange(tabId as WarehouseTab)}
      />

      <div role="tabpanel" id={panelId} aria-labelledby={`${panelId}-tab`}>
        {activeTab === 'inventory' && <InventoryPage embedded />}
        {activeTab === 'receiving' && <ReceivingPage embedded />}
        {activeTab === 'shipping' && <ShippingPage embedded />}
      </div>
    </div>
  );
}
