/**
 * Work-center list paging. The list route defaults to 100 rows, and a picker
 * that stops there cannot offer a machine past that first page.
 */

const mockGet = jest.fn();

const mockAxiosInstance = {
  get: mockGet,
  post: jest.fn(),
  patch: jest.fn(),
  delete: jest.fn(),
  defaults: { headers: { common: {} as Record<string, string> } },
  interceptors: {
    request: { use: jest.fn() },
    response: { use: jest.fn() },
  },
};

jest.mock('axios', () => {
  const create = jest.fn(() => mockAxiosInstance);
  return {
    __esModule: true,
    default: { create, post: jest.fn() },
    create,
  };
});

import api from './api';

const center = (id: number) => ({ id, code: `WC-${id}`, name: `Center ${id}` });

beforeEach(() => {
  mockGet.mockReset();
});

describe('getWorkCenters', () => {
  it('asks for the route maximum and pages until a short page', async () => {
    const first = Array.from({ length: 5000 }, (_, index) => center(index + 1));
    mockGet
      .mockResolvedValueOnce({ status: 200, data: first, headers: {} })
      .mockResolvedValueOnce({ status: 200, data: [center(5001)], headers: {} });

    const rows = await api.getWorkCenters();

    expect(rows).toHaveLength(5001);
    expect(rows[5000]).toMatchObject({ id: 5001 });
    expect(mockGet).toHaveBeenNthCalledWith(1, '/work-centers/', {
      params: { active_only: true, skip: 0, limit: 5000 },
    });
    expect(mockGet).toHaveBeenNthCalledWith(2, '/work-centers/', {
      params: { active_only: true, skip: 5000, limit: 5000 },
    });
  });
});
