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

  it('older Android Chrome throws on Map.getOrInsertComputed until the polyfill is installed', () => {
    const proto = Map.prototype as Map<string, number> & {
      getOrInsert?: (key: string, value: number) => number;
      getOrInsertComputed?: (key: string, callback: (key: string) => number) => number;
    };
    const previousInsert = proto.getOrInsert;
    const previousComputed = proto.getOrInsertComputed;
    delete proto.getOrInsert;
    delete proto.getOrInsertComputed;
    const bare = new Map<string, number>() as typeof proto;
    expect(() => bare.getOrInsertComputed!('page', () => 1)).toThrow(TypeError);

    installPdfjsPolyfills();
    expect(bare.getOrInsertComputed!('page', () => 1)).toBe(1);
    expect(bare.getOrInsertComputed!('page', () => 9)).toBe(1);
    expect(bare.getOrInsert!('other', 2)).toBe(2);
    const key = {};
    const weak = new WeakMap<object, string>();
    const weakProto = WeakMap.prototype as WeakMap<object, string> & {
      getOrInsertComputed: (key: object, callback: (key: object) => string) => string;
    };
    expect(weakProto.getOrInsertComputed.call(weak, key, () => 'drawn')).toBe('drawn');
    expect(weakProto.getOrInsertComputed.call(weak, key, () => 'again')).toBe('drawn');

    if (previousInsert) proto.getOrInsert = previousInsert;
    if (previousComputed) proto.getOrInsertComputed = previousComputed;
  });

  it('fills Map and WeakMap upsert on a prototype that never had them', () => {
    const mapProto: {
      getOrInsert?: (this: Map<string, number>, key: string, value: number) => number;
      getOrInsertComputed?: (this: Map<string, number>, key: string, callback: (key: string) => number) => number;
    } = {};
    function MapCtor() {
      return new Map();
    }
    MapCtor.prototype = mapProto;
    const weakProto: {
      getOrInsertComputed?: (this: WeakMap<object, string>, key: object, callback: (key: object) => string) => string;
    } = {};
    function WeakMapCtor() {
      return new WeakMap();
    }
    WeakMapCtor.prototype = weakProto;
    const scope = { Map: MapCtor, WeakMap: WeakMapCtor } as unknown as typeof globalThis;
    installPdfjsPolyfills(scope);

    const map = new Map<string, number>();
    expect(mapProto.getOrInsertComputed?.call(map, 'page', () => 4)).toBe(4);
    let calls = 0;
    expect(
      mapProto.getOrInsertComputed?.call(map, 'page', () => {
        calls += 1;
        throw new Error('must not run');
      })
    ).toBe(4);
    expect(calls).toBe(0);
    expect(mapProto.getOrInsert?.call(map, 'fresh', 8)).toBe(8);
    const key = {};
    const weak = new WeakMap<object, string>();
    expect(weakProto.getOrInsertComputed?.call(weak, key, () => 'nest')).toBe('nest');
  });

  it('leaves a method that already exists untouched', () => {
    const parse = jest.fn(() => null);
    const scope = { URL: { parse } } as unknown as typeof globalThis;
    installPdfjsPolyfills(scope);
    expect(scope.URL.parse).toBe(parse);
  });
});
