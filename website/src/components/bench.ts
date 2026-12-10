import data from '../data/blog-benchmark.json';

export type Values = Record<string, number>;
export const results = data.results as unknown as Record<string, Record<string, Values | number>>;

export const scenarios = [
  ['page', 'Open a post'],
  ['list', 'Browse a tag'],
  ['comment', 'Add a comment'],
] as const;

// [key, label, unit, lower is better]
export const metrics = [
  ['rps', 'Requests per second', '', false],
  ['p50_ms', 'Median latency', 'ms', true],
  ['p99_ms', 'Slowest 1% latency', 'ms', true],
  ['cpu_us', 'CPU per request', 'µs', true],
  ['memory_mb', 'Memory', 'MB', true],
] as const;

export function value(name: string, metric: string, scenario: string): number | undefined {
  const row = results[name];
  if (!row) return undefined;
  // The app and the database server it needs, one number.
  if (metric === 'memory_mb') return (row.memory_mb as number) + ((row.db_memory_mb as number | undefined) ?? 0);
  const values = row[scenario] as Values | undefined;
  if (metric === 'cpu_us') return values && values.cpu_us + (values.db_cpu_us ?? 0);
  return values?.[metric];
}

export function show(number: number | undefined): string {
  if (number === undefined) return '';
  return number >= 100 ? Math.round(number).toLocaleString('en') : number.toFixed(number >= 10 ? 0 : 1);
}

export const caption = (metric: string) =>
  metrics.find(([key]) => key === metric)![3] ? 'Lower is better.' : 'Higher is better.';
