import { operationMoveBlocker } from './routingChange';

describe('operationMoveBlocker', () => {
  it('does not block a partly run (in_progress) step: the server refuses only while someone is clocked in', () => {
    expect(operationMoveBlocker({ status: 'in_progress' })).toBeNull();
  });

  it('still blocks finished and skipped steps', () => {
    expect(operationMoveBlocker({ status: 'complete' })).toMatch(/Finished/);
    expect(operationMoveBlocker({ status: 'skipped' })).toMatch(/Skipped/);
  });

  it('does not block ready or pending steps', () => {
    expect(operationMoveBlocker({ status: 'ready' })).toBeNull();
    expect(operationMoveBlocker({ status: 'pending' })).toBeNull();
  });
});
