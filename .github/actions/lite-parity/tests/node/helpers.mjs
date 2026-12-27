// Shared synthetic report helpers for the offline gate tests.
import { createHash } from 'node:crypto';
export const sha256 = b => createHash('sha256').update(b).digest('hex');

export function ident() {
  return {
    version: '0.24.6', head: 'f'.repeat(40), tree: 'e'.repeat(40),
    'run-id': '48637608089', 'run-attempt': '1', 'head-branch': 'v0.24.6',
    'web-artifact-id': '149483587195', 'lite-artifact-id': '149483587196',
    'web-artifact-sha256': '1'.repeat(64),
    'lite-artifact-sha256': '2'.repeat(64),
  };
}

export function canonicalReport() {
  const names = ['blue', 'red', 'OLD', 'NEW', 'shadow', 'bevel', 'adjustments'];
  const assertions = ['visibility-toggle', 'uncached-text-redraw',
    'text-bounds', 'font-registration', 'reuse-after-error',
    'abi-interface-version', 'abi-engine-version', 'raw-size',
    'gzip9-size', 'brotli-q11-size', 'public-factory-web',
    'public-factory-lite', 'runtime-web', 'runtime-lite',
    'no-lite-marker-on-web', 'lite-marker-on-lite',
    'full-web-private-abi', 'consumer-smoke', 'compiled-module-web',
    'compiled-module-lite'];
  const cases = names.map((name, i) => ({
    name, png_equal: true, rgba_equal: true,
    'psd-sha256': sha256(Buffer.from('psd' + name)),
    'lite-png-sha256': sha256(Buffer.from('png' + name)),
    'web-png-sha256': sha256(Buffer.from('png' + name)),
    'rgba-sha256': sha256(Buffer.from('rgba' + name)),
    'different-pixels': 0, 'max-channel-delta': 0,
  }));
  const doc = {
    schema: 1, passed: true, version: '0.24.6', head: 'f'.repeat(40),
    tree: 'e'.repeat(40), 'run-id': '48637608089', 'run-attempt': '1',
    'web-artifact-id': '149483587195', 'lite-artifact-id': '149483587196',
    'consumer-commit': '28abc4eda40322866b55efbfd4f17d4e26c61f5e',
    'consumer': { head: '28abc4eda40322866b55efbfd4f17d4e26c61f5e',
      'package-sha256': '390b812a886516e771608c2703aac4f82b566f40dde2c1bc6167db47a86bc9c0',
      'lock-sha256': 'c4da209d6efb580ef7fc4d08061a007a7d90ef8b44dc574ed9d7bc9ee797c921',
      'dist-sha256': 'e'.repeat(64) },
    'web-restore': { format: 'photocraft-parts 1', parts: 2,
      'lite-marker': false, 'wasm-sha256': 'a'.repeat(64) },
    assertions: Object.fromEntries(assertions.map(a => [a, true])),
    cases,
    'web-artifact-sha256': '1'.repeat(64),
    'lite-artifact-sha256': '2'.repeat(64),
    'web-zip-sha256': '3'.repeat(64),
    'lite-zip-sha256': '4'.repeat(64),
    'web-wasm-sha256': 'a'.repeat(64),
    'lite-wasm-sha256': 'b'.repeat(64),
  };
  return doc;
}
