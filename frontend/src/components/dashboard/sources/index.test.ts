/**
 * The keyed loader calls every spec as `spec.fetch({ forced })`. A spec that passed an api
 * method by reference (`fetch: api.getActiveDowntime`) would hand that object to the
 * endpoint as its first argument — a filter or a page size the user never chose. Every
 * spec must wrap its call, so the options never reach the request.
 */
import api from '../../../services/api';
import { SOURCE_SPECS, dashboardWindow, getSourceSpec } from './index';

jest.mock('../../../services/api', () => {
  const methods = [
    'getQualitySummary',
    'getCapacityHeatmap',
    'getWallboard',
    'browseWorkOrders',
    'getActiveDowntime',
    'getKPIDashboard',
    'getWorkOrderDueDates',
  ];
  return {
    __esModule: true,
    default: Object.fromEntries(methods.map(name => [name, jest.fn(() => Promise.resolve(name))])),
  };
});

const apiMocks = api as unknown as Record<string, jest.Mock>;

beforeEach(() => {
  jest.clearAllMocks();
});

describe('SOURCE_SPECS', () => {
  it.each(Object.keys(SOURCE_SPECS))('%s sends the same request whether or not the call is forced', async key => {
    const spec = getSourceSpec(key)!;
    await spec.fetch();
    await spec.fetch({ forced: true });
    await spec.fetch({ forced: false });
    const called = Object.entries(apiMocks).filter(([, mock]) => mock.mock.calls.length > 0);
    // Each source reads exactly one endpoint, and the loader's options never become its arguments.
    expect(called).toHaveLength(1);
    const [, mock] = called[0];
    const [plain, ...rest] = mock.mock.calls;
    rest.forEach(args => expect(args).toEqual(plain));
    mock.mock.calls
      .flat()
      .forEach(arg => expect(arg).not.toEqual(expect.objectContaining({ forced: expect.anything() })));
  });

  it('asks the due-dates read for the Due Dates page shape over the 7-day window', async () => {
    await SOURCE_SPECS.dueDates.fetch();
    const { start, end } = dashboardWindow();
    expect(apiMocks.getWorkOrderDueDates).toHaveBeenCalledWith({
      start,
      end,
      basis: 'promise',
      include_overdue: true,
      include_complete: false,
    });
  });

  it('asks for only the oldest overdue work order, COTS included like the tile count', async () => {
    await SOURCE_SPECS.workOrdersOverdue.fetch();
    expect(apiMocks.browseWorkOrders).toHaveBeenCalledWith({
      scope: 'overdue',
      sort: 'due_date',
      direction: 'asc',
      limit: 1,
      hide_cots: false,
    });
  });

  it("counts held-or-blocked work orders with the list link's filters, one row fetched", async () => {
    await SOURCE_SPECS.workOrdersHeldOrBlocked.fetch();
    expect(apiMocks.browseWorkOrders).toHaveBeenCalledWith({ scope: 'held_or_blocked', limit: 1, hide_cots: false });
    expect(SOURCE_SPECS.workOrdersHeldOrBlocked.minIntervalMs).toBe(SOURCE_SPECS.workOrdersOverdue.minIntervalMs);
  });

  it('cannot be looked up through Object.prototype names', () => {
    expect(getSourceSpec('constructor')).toBeUndefined();
    expect(getSourceSpec('toString')).toBeUndefined();
    expect(getSourceSpec('__proto__')).toBeUndefined();
  });
});
