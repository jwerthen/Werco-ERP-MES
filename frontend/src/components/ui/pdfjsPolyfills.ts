/**
 * Runtime gaps that crash pdfjs-dist 6 while the rest of the SPA still runs.
 * Older Android Chrome / WebView (roughly Chrome 94–127) parses the app, then
 * dies inside pdf.js on APIs that landed later. Syntax is fine — these are
 * missing methods. Only the ones this build actually calls are filled in:
 *
 *   Iterator            Chrome 122  (module init reads Iterator.prototype)
 *   URL.parse           Chrome 126
 *   Promise.withResolvers Chrome 119
 *   Promise.try         Chrome 128  (worker message path)
 *   AbortSignal.any     Chrome 116
 *   structuredClone     Chrome 98
 *   Object.hasOwn       Chrome 93
 *   findLast            Chrome 97
 *   replaceAll          Chrome 85
 *   .at()               Chrome 92   (Array, String, typed arrays)
 *   Set.intersection    Chrome 122  (named destinations in the worker)
 *   Math.sumPrecise     not in Chrome 145 either; pdf.js calls it for text
 *   Uint8Array base64   Chrome 140  (embedded-font data URLs)
 *   Uint8Array toHex    Chrome 140  (document fingerprints in the worker)
 *   Map / WeakMap       Chrome 145  (getOrInsert / getOrInsertComputed).
 *     The modern pdf.js 6 build calls these while opening a document. Missing
 *     them throws, and the viewer then offers Open / Download. The legacy
 *     build polyfills them too; this copy runs first, including in the worker.
 *
 * Installed on the main thread before pdfjs-dist is imported, and again at the
 * top of the bundled worker (a worker has its own global).
 */

type PolyfillScope = typeof globalThis;

function relativeAt(this: { length: number; [index: number]: unknown }, index: number) {
  const len = Number(this.length) || 0;
  let k = Math.trunc(Number(index)) || 0;
  if (k < 0) k += len;
  if (k < 0 || k >= len) return undefined;
  return this[k];
}

function defineMethod(target: object, name: string, value: unknown) {
  if (typeof (target as Record<string, unknown>)[name] === 'function') return;
  Object.defineProperty(target, name, { value, configurable: true, writable: true });
}

type UpsertMap = {
  has: (key: unknown) => boolean;
  get: (key: unknown) => unknown;
  set: (key: unknown, value: unknown) => unknown;
};

/** Map / WeakMap upsert (Chrome 145). A thrown callback leaves the map unchanged. */
function upsertGetOrInsert(this: UpsertMap, key: unknown, value: unknown) {
  if (this.has(key)) return this.get(key);
  this.set(key, value);
  return value;
}

function upsertGetOrInsertComputed(this: UpsertMap, key: unknown, callback: (key: unknown) => unknown) {
  if (this.has(key)) return this.get(key);
  const value = callback(key);
  this.set(key, value);
  return value;
}

function cloneStructured(value: unknown, seen: WeakMap<object, unknown>): unknown {
  if (value === null || typeof value !== 'object') {
    if (typeof value === 'function' || typeof value === 'symbol') {
      throw new DOMException('The object could not be cloned.', 'DataCloneError');
    }
    return value;
  }
  if (seen.has(value)) return seen.get(value);
  if (value instanceof Date) return new Date(value.getTime());
  if (value instanceof RegExp) return new RegExp(value.source, value.flags);
  if (value instanceof ArrayBuffer) return value.slice(0);
  if (ArrayBuffer.isView(value)) {
    const view = value as ArrayBufferView;
    const Ctor = value.constructor as new (buffer: ArrayBuffer) => ArrayBufferView;
    return new Ctor((view.buffer as ArrayBuffer).slice(view.byteOffset, view.byteOffset + view.byteLength));
  }
  if (value instanceof Map) {
    const out = new Map();
    seen.set(value, out);
    value.forEach((entry, key) => out.set(cloneStructured(key, seen), cloneStructured(entry, seen)));
    return out;
  }
  if (value instanceof Set) {
    const out = new Set();
    seen.set(value, out);
    value.forEach(entry => out.add(cloneStructured(entry, seen)));
    return out;
  }
  if (Array.isArray(value)) {
    const out: unknown[] = [];
    seen.set(value, out);
    for (let i = 0; i < value.length; i += 1) out[i] = cloneStructured(value[i], seen);
    return out;
  }
  const out: Record<string, unknown> = {};
  seen.set(value, out);
  for (const key of Object.keys(value as Record<string, unknown>)) {
    out[key] = cloneStructured((value as Record<string, unknown>)[key], seen);
  }
  return out;
}

export function installPdfjsPolyfills(scope: PolyfillScope = globalThis): void {
  const iteratorScope = scope as unknown as { Iterator?: unknown };
  if (typeof iteratorScope.Iterator !== 'function') {
    iteratorScope.Iterator = function Iterator() {
      throw new TypeError('Iterator is not a constructor');
    };
  }

  if (scope.URL && typeof scope.URL.parse !== 'function') {
    scope.URL.parse = (url: string | URL, base?: string | URL) => {
      try {
        return new scope.URL(url, base);
      } catch {
        return null;
      }
    };
  }

  if (scope.Promise && typeof scope.Promise.withResolvers !== 'function') {
    scope.Promise.withResolvers = function withResolvers<T>() {
      let resolve!: (value: T | PromiseLike<T>) => void;
      let reject!: (reason?: unknown) => void;
      const promise = new scope.Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
      });
      return { promise, resolve, reject };
    };
  }

  if (scope.Promise && typeof scope.Promise.try !== 'function') {
    defineMethod(
      scope.Promise,
      'try',
      function tryCall<T>(callback: (...args: unknown[]) => T | PromiseLike<T>, ...args: unknown[]) {
        return new scope.Promise<T>((resolve, reject) => {
          try {
            resolve(callback(...args));
          } catch (error) {
            reject(error);
          }
        });
      }
    );
  }

  if (scope.AbortSignal && typeof scope.AbortSignal.any !== 'function') {
    scope.AbortSignal.any = (signals: Iterable<AbortSignal>) => {
      const list = Array.from(signals);
      const controller = new AbortController();
      const onAbort = () => {
        const reason = list.find(signal => signal.aborted)?.reason;
        controller.abort(reason);
      };
      if (list.some(signal => signal.aborted)) onAbort();
      else {
        for (const signal of list) signal.addEventListener('abort', onAbort, { once: true });
      }
      return controller.signal;
    };
  }

  if (typeof scope.structuredClone !== 'function') {
    scope.structuredClone = ((value: unknown) => cloneStructured(value, new WeakMap())) as typeof structuredClone;
  }

  if (scope.Object && typeof scope.Object.hasOwn !== 'function') {
    scope.Object.hasOwn = (object, property) => Object.prototype.hasOwnProperty.call(object, property);
  }

  if (scope.Array?.prototype) {
    defineMethod(scope.Array.prototype, 'at', relativeAt);
    defineMethod(
      scope.Array.prototype,
      'findLast',
      function findLast<T>(
        this: T[],
        predicate: (value: T, index: number, array: T[]) => boolean,
        thisArg?: unknown
      ) {
        for (let i = this.length - 1; i >= 0; i -= 1) {
          if (i in this && predicate.call(thisArg, this[i], i, this)) return this[i];
        }
        return undefined;
      }
    );
  }

  if (scope.String?.prototype) {
    defineMethod(scope.String.prototype, 'at', relativeAt);
    defineMethod(
      scope.String.prototype,
      'replaceAll',
      function replaceAll(this: string, search: string | RegExp, replacement: string | ((...args: never[]) => string)) {
        if (search instanceof RegExp) {
          if (!search.global) {
            throw new TypeError('String.prototype.replaceAll must be called with a global RegExp');
          }
          return this.replace(search, replacement as string);
        }
        return this.split(String(search)).join(String(replacement));
      }
    );
  }

  const typedProto = scope.Uint8Array ? (Object.getPrototypeOf(scope.Uint8Array.prototype) as object | null) : null;
  if (typedProto) defineMethod(typedProto, 'at', relativeAt);

  const math = scope.Math as Math & { sumPrecise?: (values: Iterable<number>) => number };
  if (math && typeof math.sumPrecise !== 'function') {
    math.sumPrecise = (values: Iterable<number>) => {
      const list = Array.isArray(values) ? values : Array.from(values);
      let sum = 0;
      for (let index = 0; index < list.length; index += 1) sum += Number(list[index]);
      return sum;
    };
  }

  if (scope.Map?.prototype) {
    defineMethod(scope.Map.prototype, 'getOrInsert', upsertGetOrInsert);
    defineMethod(scope.Map.prototype, 'getOrInsertComputed', upsertGetOrInsertComputed);
  }
  if (scope.WeakMap?.prototype) {
    defineMethod(scope.WeakMap.prototype, 'getOrInsert', upsertGetOrInsert);
    defineMethod(scope.WeakMap.prototype, 'getOrInsertComputed', upsertGetOrInsertComputed);
  }

  if (scope.Set?.prototype) {
    defineMethod(
      scope.Set.prototype,
      'intersection',
      function intersection(this: Iterable<unknown>, other: { has: (value: unknown) => boolean }) {
        const out = new Set<unknown>();
        const values = Array.from(this);
        for (let index = 0; index < values.length; index += 1) {
          if (other.has(values[index])) out.add(values[index]);
        }
        return out;
      }
    );
  }

  if (scope.Uint8Array) {
    defineMethod(scope.Uint8Array.prototype, 'toHex', function toHex(this: Uint8Array) {
      let hex = '';
      for (let index = 0; index < this.length; index += 1) {
        hex += this[index].toString(16).padStart(2, '0');
      }
      return hex;
    });
    defineMethod(scope.Uint8Array, 'fromHex', (value: string) => {
      const normalized = value.length % 2 === 0 ? value : `0${value}`;
      const bytes = new Uint8Array(normalized.length / 2);
      for (let index = 0; index < bytes.length; index += 1) {
        const pair = normalized.slice(index * 2, index * 2 + 2);
        const parsed = Number.parseInt(pair, 16);
        if (!/^[0-9a-fA-F]{2}$/.test(pair)) throw new SyntaxError('Invalid hex');
        bytes[index] = parsed;
      }
      return bytes;
    });
    defineMethod(scope.Uint8Array.prototype, 'toBase64', function toBase64(this: Uint8Array) {
      const chunk = 0x8000;
      let binary = '';
      for (let index = 0; index < this.length; index += chunk) {
        const slice = this.subarray(index, index + chunk);
        binary += String.fromCharCode.apply(null, slice as unknown as number[]);
      }
      return btoa(binary);
    });
    defineMethod(scope.Uint8Array, 'fromBase64', (value: string) => {
      const binary = atob(value);
      const bytes = new Uint8Array(binary.length);
      for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
      return bytes;
    });
  }
}

installPdfjsPolyfills();
