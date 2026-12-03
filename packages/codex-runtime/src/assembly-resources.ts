export function stableJson(value: unknown): string {
  return JSON.stringify(value, (_key, item:unknown) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a],[b]) => a < b ? -1 : a === b ? 0 : 1))
      : item);
}

