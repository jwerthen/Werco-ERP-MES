import React, { createContext, useCallback, useContext, useMemo, useState } from 'react';
import { DEFAULT_HELP_GUIDE_ID, type HelpGuideId } from '../help/catalog';

interface HelpContextValue {
  isOpen: boolean;
  guideId: HelpGuideId;
  restoreHelpTours: boolean;
  openHelp: (guideId?: HelpGuideId, options?: { restoreHelpTours?: boolean }) => void;
  closeHelp: () => void;
  setGuideId: (guideId: HelpGuideId) => void;
}

const HelpContext = createContext<HelpContextValue>({
  isOpen: false,
  guideId: DEFAULT_HELP_GUIDE_ID,
  restoreHelpTours: false,
  openHelp: () => undefined,
  closeHelp: () => undefined,
  setGuideId: () => undefined,
});

export function HelpProvider({ children }: { children: React.ReactNode }) {
  const [isOpen, setIsOpen] = useState(false);
  const [guideId, setGuideId] = useState<HelpGuideId>(DEFAULT_HELP_GUIDE_ID);
  const [restoreHelpTours, setRestoreHelpTours] = useState(false);

  const openHelp = useCallback((next?: HelpGuideId, options?: { restoreHelpTours?: boolean }) => {
    if (next) setGuideId(next);
    setRestoreHelpTours(Boolean(options?.restoreHelpTours));
    setIsOpen(true);
  }, []);

  const closeHelp = useCallback(() => setIsOpen(false), []);

  const value = useMemo(
    () => ({ isOpen, guideId, restoreHelpTours, openHelp, closeHelp, setGuideId }),
    [isOpen, guideId, restoreHelpTours, openHelp, closeHelp]
  );

  return <HelpContext.Provider value={value}>{children}</HelpContext.Provider>;
}

export function useHelp() {
  return useContext(HelpContext);
}
