import type { UploadBatch } from './types';

interface QueuedUploadCandidate {
  status: 'queued' | 'uploading' | 'error';
  file: { size: number };
}

/**
 * Files that have not started uploading yet (status === 'queued').
 *
 * Uploading files are excluded because the server's ``available_bytes`` is
 * already reduced by their ledger reservation/written bytes: counting them a
 * second time would produce a false warning. Error rows are excluded because
 * their bytes are not going to be sent again without an explicit retry.
 */
export function pendingUploadItems<T extends QueuedUploadCandidate>(items: readonly T[]): T[] {
  return items.filter((item) => item.status === 'queued');
}

/** Bytes of local files still waiting to be sent to the server. */
export function pendingUploadBytes(items: readonly QueuedUploadCandidate[]): number {
  return pendingUploadItems(items).reduce((sum, item) => sum + item.file.size, 0);
}

/**
 * Whether the refreshed server batch contains an error item created by this
 * upload attempt. Items already known before the upload started are ignored so
 * a previous failed attempt with the same filename cannot hide a middleware
 * rejection that never reached the route and wrote no error item.
 */
export function serverRecordedUploadError(
  batch: UploadBatch | null,
  filename: string,
  knownItemIds: ReadonlySet<string>,
): boolean {
  if (!batch) return false;
  return batch.items.some(
    (item) =>
      item.state === 'error' &&
      item.filename === filename &&
      !knownItemIds.has(item.id),
  );
}
