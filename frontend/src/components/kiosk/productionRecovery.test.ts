import { KioskApiError } from '../../services/kioskStationClient';
import { isTerminalProductionRefusal } from './productionRecovery';

test('only the in-progress production refusal unlocks Clear', () => {
  expect(
    isTerminalProductionRefusal(
      new KioskApiError(
        400,
        'Operation must be in progress to add completed quantity',
        'Operation must be in progress to add completed quantity'
      )
    )
  ).toBe(true);
  expect(isTerminalProductionRefusal(new KioskApiError(404, 'Operation not found', 'Operation not found'))).toBe(false);
  expect(isTerminalProductionRefusal(new KioskApiError(404, 'Badge not found', 'Badge not found'))).toBe(false);
  expect(isTerminalProductionRefusal(new Error('network lost'))).toBe(false);
});
