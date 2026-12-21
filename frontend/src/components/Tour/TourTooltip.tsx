import React, { useEffect, useState, useRef } from 'react';
import { useTour, TourStep } from '../../context/TourContext';
import { XMarkIcon, ChevronLeftIcon, ChevronRightIcon } from '@heroicons/react/24/outline';

interface TargetRect {
  top: number;
  left: number;
  width: number;
  height: number;
}

interface TourTooltipProps {
  step: TourStep;
  targetRect: TargetRect | null;
  stepIndex: number;
  totalSteps: number;
}

export default function TourTooltip({ step, targetRect, stepIndex, totalSteps }: TourTooltipProps) {
  const { nextStep, prevStep, endTour } = useTour();
  const [position, setPosition] = useState({ top: 0, left: 0 });
  const tooltipRef = useRef<HTMLDivElement>(null);

  const tooltipWidth = Math.min(420, Math.max(280, window.innerWidth - 32));
  const gap = 16;
  const padding = 20; // Padding from viewport edges

  useEffect(() => {
    // Get actual tooltip height after render
    const tooltipHeight = tooltipRef.current?.offsetHeight || 250;
    
    if (!targetRect) {
      // Center in viewport when no target
      setPosition({
        top: Math.max(padding, (window.innerHeight - tooltipHeight) / 2),
        left: Math.max(padding, (window.innerWidth - tooltipWidth) / 2),
      });
      return;
    }

    const viewport = {
      width: window.innerWidth,
      height: window.innerHeight,
    };

    // Calculate best position based on available space
    let bestPlacement = step.position || 'auto';
    
    if (bestPlacement === 'auto') {
      const spaceTop = targetRect.top;
      const spaceBottom = viewport.height - (targetRect.top + targetRect.height);
      const spaceLeft = targetRect.left;
      const spaceRight = viewport.width - (targetRect.left + targetRect.width);

      // Prefer top if bottom would overflow
      if (spaceBottom >= tooltipHeight + gap + padding) {
        bestPlacement = 'bottom';
      } else if (spaceTop >= tooltipHeight + gap + padding) {
        bestPlacement = 'top';
      } else if (spaceRight >= tooltipWidth + gap + padding) {
        bestPlacement = 'right';
      } else if (spaceLeft >= tooltipWidth + gap + padding) {
        bestPlacement = 'left';
      } else {
        // Default to top if nothing fits well (prevents bottom overflow)
        bestPlacement = spaceTop > spaceBottom ? 'top' : 'bottom';
      }
    }

    let newTop = 0;
    let newLeft = 0;

    switch (bestPlacement) {
      case 'top':
        newTop = targetRect.top - tooltipHeight - gap;
        newLeft = targetRect.left + targetRect.width / 2 - tooltipWidth / 2;
        break;
      case 'bottom':
        newTop = targetRect.top + targetRect.height + gap;
        newLeft = targetRect.left + targetRect.width / 2 - tooltipWidth / 2;
        break;
      case 'left':
        newTop = targetRect.top + targetRect.height / 2 - tooltipHeight / 2;
        newLeft = targetRect.left - tooltipWidth - gap;
        break;
      case 'right':
        newTop = targetRect.top + targetRect.height / 2 - tooltipHeight / 2;
        newLeft = targetRect.left + targetRect.width + gap;
        break;
    }

    // Keep tooltip within viewport bounds with padding
    newLeft = Math.max(padding, Math.min(newLeft, viewport.width - tooltipWidth - padding));
    newTop = Math.max(padding, Math.min(newTop, viewport.height - tooltipHeight - padding));

    setPosition({ top: newTop, left: newLeft });
  }, [targetRect, step.position, stepIndex]); // Added stepIndex to recalculate on step change

  const isFirstStep = stepIndex === 0;
  const isLastStep = stepIndex === totalSteps - 1;

  return (
    <div
      ref={tooltipRef}
      className="fixed pointer-events-auto rounded-lg border border-fd-line bg-fd-panel shadow-md overflow-hidden animate-fade-in"
      style={{
        top: position.top,
        left: position.left,
        width: tooltipWidth,
        maxHeight: 'calc(100vh - 40px)',
        zIndex: 10000,
      }}
    >
      {/* Header */}
      <div className="bg-fd-raised text-fd-ink border-b border-fd-line px-5 py-4 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <div className="w-8 h-8 rounded-sm border border-fd-line bg-fd-sunken flex items-center justify-center text-fd-ink font-bold text-sm">
            {stepIndex + 1}
          </div>
          <span className="text-fd-mute text-sm font-medium">
            of {totalSteps}
          </span>
        </div>
        <button
          onClick={endTour}
          className="inline-flex min-h-11 min-w-11 items-center justify-center text-fd-mute hover:text-fd-ink p-1 rounded-lg hover:bg-white/5 transition-colors"
          aria-label="Close tour"
        >
          <XMarkIcon className="h-6 w-6" />
        </button>
      </div>

      {/* Content */}
      <div className="p-5">
        <h3 className="text-lg font-bold text-fd-ink mb-2">
          {step.title}
        </h3>
        <p className="text-fd-body text-base leading-relaxed">
          {step.description}
        </p>
      </div>

      {/* Footer */}
      <div className="px-5 pb-5 flex items-center justify-between">
        {/* Step dots */}
        <div className="flex gap-1.5">
          {Array.from({ length: totalSteps }).map((_, i) => (
            <div
              key={i}
              className={`w-2 h-2 rounded-full transition-colors ${
                i === stepIndex ? 'bg-fd-blue' : 'bg-fd-line'
              }`}
            />
          ))}
        </div>

        {/* Navigation buttons */}
        <div className="flex items-center gap-2">
          {!isFirstStep && (
            <button
              onClick={prevStep}
              className="flex min-h-11 items-center gap-1 px-4 py-2 text-base font-medium text-fd-body hover:text-fd-ink hover:bg-white/5 rounded-lg transition-colors"
            >
              <ChevronLeftIcon className="h-4 w-4" />
              Back
            </button>
          )}
          <button
            onClick={nextStep}
            className="flex min-h-11 items-center gap-1 px-5 py-2 text-base font-medium text-[#04101f] bg-fd-blue hover:bg-[#4a93f9] rounded-lg transition-colors shadow-sm"
          >
            {isLastStep ? 'Finish' : 'Next'}
            {!isLastStep && <ChevronRightIcon className="h-4 w-4" />}
          </button>
        </div>
      </div>
    </div>
  );
}
