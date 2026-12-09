/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 */

/** Run async work with bounded concurrency and preserve item order. */
export async function mapPool<T, R>(
  items: readonly T[],
  concurrency: number,
  fn: (item: T, index: number) => Promise<R>,
): Promise<R[]> {
  if (items.length === 0) {
    return [];
  }
  const results = new Array<R>(items.length);
  let nextIndex = 0;
  const workerCount = Math.min(Math.max(1, concurrency), items.length);

  const workers = Array.from({ length: workerCount }, async () => {
    let index = nextIndex;
    nextIndex += 1;
    while (index < items.length) {
      results[index] = await fn(items[index], index); // NOSONAR - bounded worker pool concurrency
      index = nextIndex;
      nextIndex += 1;
    }
  });

  await Promise.all(workers);
  return results;
}
