import { installPdfjsPolyfills } from './pdfjsPolyfills';

/** A URL constructor with no URL.parse, so the polyfill has something to fill. */
function urlWithoutParse(): typeof URL {
  const RealURL = globalThis.URL;
  const URLCtor = function URL(this: URL, url: string | URL, base?: string | URL) {
    return new RealURL(url, base);
  } as unknown as typeof URL;
  URLCtor.prototype = RealURL.prototype;
  return URLCtor;
}

/** A Promise constructor with no withResolvers / try. */
function promiseWithoutHelpers(): PromiseConstructor {
  const RealPromise = globalThis.Promise;
  const PromiseCtor = function Promise<T>(
    this: Promise<T>,
    executor: (resolve: (value: T | PromiseLike<T>) => void, reject: (reason?: unknown) => void) => void
  ) {
    return new RealPromise(executor);
  } as unknown as PromiseConstructor;
  (PromiseCtor as unknown as { prototype: object }).prototype = RealPromise.prototype;
  return PromiseCtor;
}

describe('pdfjs polyfills', () => {
  it('fills URL.parse, Promise.withResolvers, Promise.try, and Iterator when they are missing', async () => {
    const scope = {
      URL: urlWithoutParse(),
      Promise: promiseWithoutHelpers(),
    } as typeof globalThis;
    installPdfjsPolyfills(scope);

    expect(scope.URL.parse('https://panel.example/nest.pdf')?.href).toBe('https://panel.example/nest.pdf');
    expect(scope.URL.parse('http://[')).toBeNull();

    const settled = scope.Promise.withResolvers<string>();
    settled.resolve('ok');
    await expect(settled.promise).resolves.toBe('ok');

    const promiseTry = scope.Promise as PromiseConstructor & {
      try: <T>(callback: () => T) => Promise<T>;
    };
    await expect(promiseTry.try(() => 'drawn')).resolves.toBe('drawn');
    await expect(
      promiseTry.try(() => {
        throw new Error('boom');
      })
    ).rejects.toThrow('boom');

    expect(typeof (scope as { Iterator?: unknown }).Iterator).toBe('function');
  });

  it('fills AbortSignal.any, structuredClone, Object.hasOwn, at, findLast, and replaceAll', () => {
    const arrayProto: { at?: (index: number) => unknown; findLast?: (...args: unknown[]) => unknown } = {};
    function ArrayCtor() {
      return [];
    }
    ArrayCtor.prototype = arrayProto;

    const stringProto: {
      at?: (index: number) => unknown;
      replaceAll?: (search: string, replacement: string) => string;
    } = {};
    function StringCtor() {
      return '';
    }
    StringCtor.prototype = stringProto;

    const typedProto: { at?: (index: number) => unknown } = {};
    function Uint8Ctor() {
      return new Uint8Array();
    }
    Uint8Ctor.prototype = Object.create(typedProto);

    function AbortSignalCtor() {
      return undefined;
    }

    const scope = {
      AbortSignal: AbortSignalCtor,
      Array: ArrayCtor,
      String: StringCtor,
      Uint8Array: Uint8Ctor,
      Object: {},
    } as unknown as typeof globalThis;

    installPdfjsPolyfills(scope);

    const controller = new AbortController();
    const signal = scope.AbortSignal.any([controller.signal]);
    expect(signal.aborted).toBe(false);
    controller.abort('stop');
    expect(signal.aborted).toBe(true);

    expect(scope.structuredClone({ nest: '06843', pages: [1, 2] })).toEqual({ nest: '06843', pages: [1, 2] });
    expect(scope.Object.hasOwn({ a: 1 }, 'a')).toBe(true);
    expect(scope.Object.hasOwn({ a: 1 }, 'b')).toBe(false);
    expect(arrayProto.at?.call(['a', 'b', 'c'], -1)).toBe('c');
    expect(arrayProto.findLast?.call([1, 2, 3], (value: number) => value < 3)).toBe(2);
    expect(stringProto.at?.call('06843', -1)).toBe('3');
    expect(stringProto.replaceAll?.call('a-a', 'a', 'b')).toBe('b-b');
    expect(typeof typedProto.at).toBe('function');
  });

  it('fills Math.sumPrecise, Set.intersection, and Uint8Array base64 when they are missing', () => {
    const setProto: { intersection?: (other: { has: (value: unknown) => boolean }) => Set<unknown> } = {};
    function SetCtor() {
      return new Set();
    }
    SetCtor.prototype = setProto;

    const bytesProto: { toBase64?: () => string; toHex?: () => string } = {};
    function Uint8Ctor(this: Uint8Array) {
      return new Uint8Array();
    }
    Uint8Ctor.prototype = bytesProto;

    const scope = {
      Math: {},
      Set: SetCtor,
      Uint8Array: Uint8Ctor,
    } as unknown as typeof globalThis;
    installPdfjsPolyfills(scope);

    const math = scope.Math as Math & { sumPrecise: (values: Iterable<number>) => number };
    expect(math.sumPrecise([10, 20, 3])).toBe(33);
    const intersection = setProto.intersection as (this: Set<number>, other: Set<number>) => Set<number>;
    expect(Array.from(intersection.call(new Set([1, 2, 3]), new Set([2, 4])))).toEqual([2]);
    expect(bytesProto.toBase64?.call(new Uint8Array([72, 105]))).toBe('SGk=');
    expect(bytesProto.toHex?.call(new Uint8Array([0, 15, 255]))).toBe('000fff');
    const bytes = scope.Uint8Array as unknown as {
      fromBase64: (value: string) => Uint8Array;
      fromHex: (value: string) => Uint8Array;
    };
    expect(Array.from(bytes.fromBase64('SGk='))).toEqual([72, 105]);
    expect(Array.from(bytes.fromHex('000fff'))).toEqual([0, 15, 255]);
  });

  it('leaves a method that already exists untouched', () => {
    const parse = jest.fn(() => null);
    const scope = { URL: { parse } } as unknown as typeof globalThis;
    installPdfjsPolyfills(scope);
    expect(scope.URL.parse).toBe(parse);
  });
});
