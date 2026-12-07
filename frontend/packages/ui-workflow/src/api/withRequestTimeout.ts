/** Bound the response and body read even if a host adapter ignores cancellation. */
export async function withRequestTimeout<T>(
  request: (signal: AbortSignal) => Promise<T>,
  milliseconds: number,
  error: Error,
): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const expiration = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(error);
      controller.abort();
    }, milliseconds);
  });
  try {
    return await Promise.race([request(controller.signal), expiration]);
  } finally {
    clearTimeout(timer);
  }
}
