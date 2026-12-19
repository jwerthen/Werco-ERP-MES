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
  it('pages until a short page so every active machine is listed', async () => {
    const first = Array.from({ length: 100 }, (_, index) => center(index + 1));
    mockGet
      .mockResolvedValueOnce({ status: 200, data: first, headers: {} })
      .mockResolvedValueOnce({ status: 200, data: [center(101)], headers: {} });

    const rows = await api.getWorkCenters();

    expect(rows).toHaveLength(101);
    expect(rows[100]).toMatchObject({ id: 101 });
    expect(mockGet).toHaveBeenNthCalledWith(1, '/work-centers/', {
      params: { active_only: true, skip: 0, limit: 100 },
    });
    expect(mockGet).toHaveBeenNthCalledWith(2, '/work-centers/', {
      params: { active_only: true, skip: 100, limit: 100 },
    });
  });
});
