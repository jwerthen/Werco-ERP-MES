import React, { createContext, useCallback, useContext, useMemo, useState } from 'react';
import { DEFAULT_HELP_GUIDE_ID, type HelpGuideId } from '../help/catalog';

interface HelpContextValue {
  isOpen: boolean;
  guideId: HelpGuideId;
  openHelp: (guideId?: HelpGuideId) => void;
  closeHelp: () => void;
  setGuideId: (guideId: HelpGuideId) => void;
}

const HelpContext = createContext<HelpContextValue>({
  isOpen: false,
  guideId: DEFAULT_HELP_GUIDE_ID,
  openHelp: () => undefined,
  closeHelp: () => undefined,
  setGuideId: () => undefined,
});

export function HelpProvider({ children }: { children: React.ReactNode }) {
  const [isOpen, setIsOpen] = useState(false);
  const [guideId, setGuideId] = useState<HelpGuideId>(DEFAULT_HELP_GUIDE_ID);

  const openHelp = useCallback((next?: HelpGuideId) => {
    if (next) setGuideId(next);
    setIsOpen(true);
  }, []);

  const closeHelp = useCallback(() => setIsOpen(false), []);

  const value = useMemo(
    () => ({ isOpen, guideId, openHelp, closeHelp, setGuideId }),
    [isOpen, guideId, openHelp, closeHelp]
  );

  return <HelpContext.Provider value={value}>{children}</HelpContext.Provider>;
}

export function useHelp() {
  return useContext(HelpContext);
}
