import React, { createContext, useContext, useState, useEffect, useCallback, useRef, ReactNode } from 'react';
import { useAuth } from './AuthContext';
import { UserRole } from '../types';
import { Permission } from '../utils/permissions';
import api from '../services/api';

export interface TourStep {
  target: string;
  title: string;
  description: string;
  position?: 'top' | 'bottom' | 'left' | 'right' | 'auto';
  path?: string; // Optional path to navigate to for this step
  /** If set, this step is only shown to users with ANY of these permissions */
  requiredPermissions?: Permission[];
}

export interface Tour {
  id: string;
  name: string;
  description: string;
  startPath?: string; // Path to navigate to before starting the tour
  steps: TourStep[];
  /** Category for grouping in the help menu */
  category?: 'getting-started' | 'production' | 'engineering' | 'quality' | 'admin';
  /** Icon name hint for the help menu */
  icon?: string;
  /** Roles that should see this tour. If empty/undefined, visible to all. */
  roles?: UserRole[];
  /** Permission required to see this tour. If set, user needs ANY of these. */
  requiredPermissions?: Permission[];
  /** Role-specific description overrides */
  roleDescriptions?: Partial<Record<UserRole, string>>;
  /** Role-specific step overrides: tourStepIndex -> role -> partial step fields */
  roleStepOverrides?: Record<number, Partial<Record<UserRole, Partial<Pick<TourStep, 'title' | 'description'>>>>>;
}

interface TourContextType {
  activeTour: Tour | null;
  currentStepIndex: number;
  isActive: boolean;
  completedTours: string[];
  /** True once the server completion list has settled (or the read was skipped). */
  completionsReady: boolean;
  startTour: (tour: Tour, options?: { explicit?: boolean }) => void;
  endTour: () => void;
  nextStep: () => void;
  prevStep: () => void;
  goToStep: (index: number) => void;
  markTourComplete: (tourId: string) => void;
  isTourComplete: (tourId: string) => boolean;
  resetAllTours: () => void;
}

const TourContext = createContext<TourContextType | undefined>(undefined);

const STORAGE_KEY = 'werco-completed-tours';

function readLocalCompletions(storageKey: string): string[] {
  try {
    const saved = localStorage.getItem(storageKey);
    const parsed = saved ? JSON.parse(saved) : [];
    return Array.isArray(parsed) ? parsed.filter(item => typeof item === 'string') : [];
  } catch {
    return [];
  }
}

function writeLocalCompletions(storageKey: string, tours: string[]) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(tours));
  } catch {
    /* Optional cache. The server row is the record of completion. */
  }
}

export function TourProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const storageKey = `${STORAGE_KEY}:${user?.company_id ?? 'workspace'}:${user?.id ?? 'anonymous'}`;
  const [activeTour, setActiveTour] = useState<Tour | null>(null);
  const [currentStepIndex, setCurrentStepIndex] = useState(0);
  const [completedTours, setCompletedTours] = useState<string[]>(() => readLocalCompletions(storageKey));
  const [completionsReady, setCompletionsReady] = useState(() => !user?.id);
  // Help replay is a deliberate start. The completion fetch must not close it
  // just because the server already lists that tour as finished.
  const explicitStartRef = useRef(false);

  useEffect(() => {
    explicitStartRef.current = false;
    setActiveTour(null);
    setCurrentStepIndex(0);
    const local = readLocalCompletions(storageKey);
    setCompletedTours(local);
    if (!user?.id) {
      setCompletionsReady(true);
      return;
    }

    let cancelled = false;
    setCompletionsReady(false);
    const load = async () => {
      try {
        if (typeof api.getTourCompletions !== 'function') return;
        const remote = await api.getTourCompletions();
        if (cancelled) return;
        // Server is the record. A stale local cache must not restore a reset
        // performed on another device, and must not re-upload those ids.
        const remoteIds = (remote.completed ?? []).map(item => item.tour_id).filter(Boolean);
        setCompletedTours(remoteIds);
        writeLocalCompletions(storageKey, remoteIds);
        // Close only an auto-started tour the server already records as done.
        // A tour the operator opened from Help stays up, and a step they already
        // advanced is left where they put it — an empty list is not a reset.
        setActiveTour(current => {
          if (!current || explicitStartRef.current || !remoteIds.includes(current.id)) return current;
          return null;
        });
      } catch {
        /* Offline or a refused read: keep the local cache for this session. */
      } finally {
        if (!cancelled) setCompletionsReady(true);
      }
    };
    void load();
    return () => {
      cancelled = true;
    };
  }, [storageKey, user?.id]);

  const isActive = activeTour !== null;

  const startTour = useCallback((tour: Tour, options?: { explicit?: boolean }) => {
    explicitStartRef.current = options?.explicit === true;
    setActiveTour(tour);
    setCurrentStepIndex(0);
  }, []);

  const endTour = useCallback(() => {
    explicitStartRef.current = false;
    setActiveTour(null);
    setCurrentStepIndex(0);
  }, []);

  const markTourComplete = useCallback(
    (tourId: string) => {
      setCompletedTours(prev => {
        if (prev.includes(tourId)) return prev;
        const updated = [...prev, tourId];
        writeLocalCompletions(storageKey, updated);
        return updated;
      });
      void api.completeTour(tourId).catch(() => undefined);
    },
    [storageKey]
  );

  const nextStep = useCallback(() => {
    if (activeTour && currentStepIndex < activeTour.steps.length - 1) {
      setCurrentStepIndex(prev => prev + 1);
    } else if (activeTour) {
      markTourComplete(activeTour.id);
      endTour();
    }
  }, [activeTour, currentStepIndex, endTour, markTourComplete]);

  const prevStep = useCallback(() => {
    if (currentStepIndex > 0) {
      setCurrentStepIndex(prev => prev - 1);
    }
  }, [currentStepIndex]);

  const goToStep = useCallback(
    (index: number) => {
      if (activeTour && index >= 0 && index < activeTour.steps.length) {
        setCurrentStepIndex(index);
      }
    },
    [activeTour]
  );

  const isTourComplete = useCallback(
    (tourId: string) => completedTours.includes(tourId),
    [completedTours]
  );

  const resetAllTours = useCallback(() => {
    setCompletedTours([]);
    try {
      localStorage.removeItem(storageKey);
    } catch {
      /* Optional cache. */
    }
    void api.resetTourCompletions().catch(() => undefined);
  }, [storageKey]);

  return (
    <TourContext.Provider
      value={{
        activeTour,
        currentStepIndex,
        isActive,
        completedTours,
        completionsReady,
        startTour,
        endTour,
        nextStep,
        prevStep,
        goToStep,
        markTourComplete,
        isTourComplete,
        resetAllTours,
      }}
    >
      {children}
    </TourContext.Provider>
  );
}

export function useTour() {
  const context = useContext(TourContext);
  if (context === undefined) {
    throw new Error('useTour must be used within a TourProvider');
  }
  return context;
}
