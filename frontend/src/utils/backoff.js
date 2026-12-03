
export const BACKOFF_DEFAULT_INITIAL_MS = 1000;
export const BACKOFF_DEFAULT_MAX_MS = 30000;
export const BACKOFF_DEFAULT_FACTOR = 2;

export const BACKOFF_DEFAULT_JITTER = 0.5;

export function computeBackoffDelay(attempt, options = {}) {
  const initialMs = options.initialMs ?? BACKOFF_DEFAULT_INITIAL_MS;
  const maxMs = options.maxMs ?? BACKOFF_DEFAULT_MAX_MS;
  const factor = options.factor ?? BACKOFF_DEFAULT_FACTOR;
  const jitter = options.jitter ?? BACKOFF_DEFAULT_JITTER;
  const random = options.random ?? Math.random;

  const safeAttempt = Math.max(0, Number(attempt) || 0);
  const base = Math.min(initialMs * factor ** safeAttempt, maxMs);
  const clampedJitter = Math.min(1, Math.max(0, Number(jitter) || 0));
  if (clampedJitter === 0) {
    return Math.floor(base);
  }

  return Math.floor(base * (1 - clampedJitter) + base * clampedJitter * random());
}
