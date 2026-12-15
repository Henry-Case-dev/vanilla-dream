import { expect, test } from '@playwright/test';
import type { Locator, Page } from '@playwright/test';

const BASE = process.env.VD_TEST_BASE || 'http://127.0.0.1:4199';
const GIB = 1024 ** 3;

test.describe.configure({ mode: 'serial' });

test.beforeEach(async ({ context, request }) => {
  await request.get(`${BASE}/api/mock/reset`);
  await context.clearCookies();
  await context.addCookies([{ name: 'mock_session', value: '1', url: BASE }]);
});

async function openUploadDialog(page: Page): Promise<Locator> {
  await page.goto('/admin/stations/vanilla-dream/library');
  await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: 'Загрузка музыки' });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function setDisk(
  request: import('@playwright/test').APIRequestContext,
  params: Record<string, string | number>,
) {
  const query = new URLSearchParams(Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])));
  const response = await request.get(`${BASE}/api/mock/disk?${query.toString()}`);
  expect(response.ok()).toBe(true);
}

test('upload dialog shows shared disk state above the progress bar, segments and refreshes', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    total: 40 * GIB,
    used: 16 * GIB,
    free: 24 * GIB,
    reserved: 4 * GIB,
    system_reserve: 6 * GIB,
    available: 14 * GIB,
  });
  const dialog = await openUploadDialog(page);
  const disk = dialog.locator('.upload-disk');
  await expect(disk).toBeVisible();
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await expect(disk).toContainText('Всего 40,0 ГБ');
  await expect(disk).toContainText('Занято 16,0 ГБ');
  await expect(disk).toContainText('Доступно для загрузки 14,0 ГБ');
  await expect(disk).toContainText('Системный резерв 6,00 ГБ');
  await expect(disk).toContainText('Резервируется операциями 4,00 ГБ');
  await expect(dialog.locator('.upload-disk__seg--used')).toHaveAttribute('style', /width:\s*40%/);
  await expect(dialog.locator('.upload-disk__seg--available')).toHaveAttribute('style', /width:\s*35%/);
  await expect(dialog.locator('.upload-disk__seg--reserve')).toHaveAttribute('style', /width:\s*15%/);
  await expect(dialog.locator('.upload-disk__seg--reserved')).toHaveAttribute('style', /width:\s*10%/);
  await expect(dialog.locator('.upload-disk__bar')).toHaveAttribute('aria-label', /Всего 40,0 ГБ/);
  const order = await dialog.evaluate((element) => {
    const meter = element.querySelector('.upload-disk');
    const progress = element.querySelector('.upload-progress');
    if (!meter || !progress) return false;
    return Boolean(meter.compareDocumentPosition(progress) & Node.DOCUMENT_POSITION_FOLLOWING);
  });
  expect(order).toBe(true);

  // Refresh button picks up new parallel state without reopening the dialog.
  await setDisk(request, { reserved: 0, system_reserve: 2 * GIB, available: 22 * GIB });
  await disk.getByRole('button', { name: 'Обновить данные о месте на диске' }).click();
  await expect(disk).toContainText('Доступно для загрузки 22,0 ГБ');
  await expect(disk).toContainText('Системный резерв 2,00 ГБ');
  await expect(disk).not.toContainText('Резервируется операциями');
});

test('upload dialog warns before upload and shows concrete 507 available volume', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    total: 40 * GIB,
    used: 20 * GIB,
    free: 20 * GIB,
    reserved: 0,
    system_reserve: GIB,
    available: 1000,
    upload_507: 1,
    upload_delay_ms: 400,
  });
  let uploadRequests = 0;
  page.on('request', (req) => {
    if (req.url().includes('/tracks/upload')) uploadRequests += 1;
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'too-big.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 1),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toBeVisible();
  await expect(dialog.locator('.upload-item--queued')).toContainText('Ожидает подтверждения');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await expect(warning).toContainText('Сервер проверит место при загрузке');
  // The upload XHR must not start while the selection waits for confirmation.
  await page.waitForTimeout(300);
  expect(uploadRequests).toBe(0);
  const attemptsBefore = await (await request.get(`${BASE}/api/mock/upload-attempts`)).json();
  expect(attemptsBefore.attempts).toHaveLength(0);
  expect(await dialog.locator('.upload-item--error').count()).toBe(0);

  await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();
  await expect(dialog.locator('.upload-item--error')).toContainText(
    'Доступно для загрузки: 1000 Б',
    { timeout: 10_000 },
  );
  await expect(dialog.locator('.upload-item--error')).not.toContainText('{"detail"');
  expect(uploadRequests).toBeGreaterThan(0);
  const attemptsAfter = await (await request.get(`${BASE}/api/mock/upload-attempts`)).json();
  expect(attemptsAfter.attempts).toHaveLength(1);
  expect(attemptsAfter.attempts[0].filename).toBe('too-big.mp3');

  // When the server reports enough space after refresh, the warning disappears.
  await setDisk(request, { upload_507: 0, available: 4096 });
  await dialog.locator('.upload-disk').getByRole('button', { name: 'Обновить данные о месте на диске' }).click();
  await expect(warning).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Скрыть' }).click();
  await expect(dialog).toBeHidden();
});

test('preflight recalculates the warning when more files are added before confirmation', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    total: 40 * GIB,
    used: 20 * GIB,
    free: 20 * GIB,
    reserved: 0,
    system_reserve: GIB,
    available: 1000,
    upload_507: 0,
  });
  let uploadRequests = 0;
  page.on('request', (req) => {
    if (req.url().includes('/tracks/upload')) uploadRequests += 1;
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  const input = dialog.getByLabel('Выбрать аудиофайлы для загрузки');
  await input.setInputFiles({
    name: 'first-large.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 1),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await expect(dialog.getByRole('button', { name: 'Всё равно загрузить' })).toBeVisible();
  expect(uploadRequests).toBe(0);

  // Adding another file before confirmation recalculates the total.
  await input.setInputFiles({
    name: 'second-large.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1536, 2),
  });
  await expect(warning).toContainText('Выбрано 3,50 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await expect(dialog.locator('.upload-item--queued')).toHaveCount(2);
  await page.waitForTimeout(250);
  expect(uploadRequests).toBe(0);

  await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();
  await expect(dialog.getByText('Добавлено: 2')).toBeVisible({ timeout: 10_000 });
  expect(uploadRequests).toBeGreaterThan(0);
});

test('preflight starts uploads automatically when selected files fit', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1, available: 4096, upload_507: 0 });
  let uploadRequests = 0;
  page.on('request', (req) => {
    if (req.url().includes('/tracks/upload')) uploadRequests += 1;
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'fits.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1024, 3),
  });
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 10_000 });
  expect(uploadRequests).toBe(1);
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);
  await expect(dialog.getByRole('button', { name: 'Всё равно загрузить' })).toHaveCount(0);
});

test('server-recorded 507 keeps the concrete available volume in the batch error row', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1, available: 1000000, upload_507: 0 });
  const dialog = await openUploadDialog(page);
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'first-ok.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.from('audio-ok'),
  });
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 10_000 });
  await setDisk(request, { available: 1000, upload_507: 1 });
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'second-denied.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 1),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();
  const errorRow = dialog.locator('.upload-item--error');
  await expect(errorRow).toContainText('Доступно для загрузки: 1000 Б');
  await expect(errorRow).not.toContainText('{"detail"');
  // The server error item is shown once, without a duplicate local row.
  await expect(errorRow).toHaveCount(1);
  await page.waitForTimeout(400);
  await expect(errorRow).toHaveCount(1);
});

test('middleware 507 on an existing batch keeps the local error row and available volume', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    available: 1000000,
    upload_507: 0,
    upload_507_middleware: 0,
    upload_delay_ms: 0,
  });
  const dialog = await openUploadDialog(page);
  const input = dialog.getByLabel('Выбрать аудиофайлы для загрузки');
  await input.setInputFiles({
    name: 'first-ok.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.from('audio-ok'),
  });
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 10_000 });
  const storedBatchId = await page.evaluate(() => {
    const entry = Object.entries(window.localStorage).find(([key]) =>
      key.startsWith('vd.upload.batch'),
    );
    return entry ? entry[1] : null;
  });
  expect(storedBatchId).toBeTruthy();

  await setDisk(request, { available: 1000, upload_507: 0, upload_507_middleware: 1 });
  await input.setInputFiles({
    name: 'second-middleware.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 1),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();

  const errorRow = dialog.locator('.upload-item--error');
  await expect(errorRow).toHaveCount(1);
  await expect(errorRow).toContainText('second-middleware.mp3');
  await expect(errorRow).toContainText('Доступно для загрузки: 1000 Б');
  await expect(errorRow).not.toContainText('{"detail"');
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);
  await page.waitForTimeout(500);
  await expect(errorRow).toHaveCount(1);

  const attempts = await (await request.get(`${BASE}/api/mock/upload-attempts`)).json();
  expect(attempts.attempts).toHaveLength(2);
  expect(attempts.attempts[1].filename).toBe('second-middleware.mp3');
  expect(attempts.attempts[1].batch_id).toBe(storedBatchId);

  // The middleware rejection never reached the route: no server error item was added.
  const batchResponse = await request.get(`${BASE}/api/admin/uploads/${storedBatchId}`, {
    headers: { cookie: 'mock_session=1' },
  });
  expect(batchResponse.ok()).toBe(true);
  const batchData = await batchResponse.json();
  expect(batchData.batch.items).toHaveLength(1);
  expect(batchData.batch.items[0].filename).toBe('first-ok.mp3');
  expect(batchData.batch.items[0].state).toBe('added');
});

test('single middleware 507 without batch keeps local error row and clears warning', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    available: 1000,
    upload_507: 0,
    upload_507_middleware: 1,
    upload_delay_ms: 0,
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'single-middleware.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 2),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1000 Б');
  await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();

  const errorRow = dialog.locator('.upload-item--error');
  await expect(errorRow).toHaveCount(1);
  await expect(errorRow).toContainText('single-middleware.mp3');
  await expect(errorRow).toContainText('Доступно для загрузки: 1000 Б');
  await expect(errorRow).not.toContainText('{"detail"');
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);

  const storedBatchId = await page.evaluate(() => {
    const entry = Object.entries(window.localStorage).find(([key]) =>
      key.startsWith('vd.upload.batch'),
    );
    return entry ? entry[1] : null;
  });
  expect(storedBatchId).toBeNull();
  const attempts = await (await request.get(`${BASE}/api/mock/upload-attempts`)).json();
  expect(attempts.attempts).toHaveLength(1);
  expect(attempts.attempts[0].filename).toBe('single-middleware.mp3');
  expect(attempts.attempts[0].batch_id).toBeNull();
});

test('preflight includes ready queued files when a new file is added', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    available: 2048,
    upload_507: 0,
    upload_507_middleware: 0,
    upload_delay_ms: 5000,
  });
  let uploadRequests = 0;
  page.on('request', (req) => {
    if (req.url().includes('/tracks/upload')) uploadRequests += 1;
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  const input = dialog.getByLabel('Выбрать аудиофайлы для загрузки');
  await input.setInputFiles({
    name: 'a-uploading.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1024, 1),
  });
  await expect(dialog.locator('.upload-item--uploading')).toContainText('a-uploading.mp3');

  // Server ledger already accounts A, so B fits into the remaining volume and
  // waits as a ready queued file behind A.
  await setDisk(request, { available: 1536 });
  await input.setInputFiles({
    name: 'b-ready.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1024, 2),
  });
  await expect(dialog.locator('.upload-item--queued .upload-item__status')).toHaveText(
    'Ожидает',
    { timeout: 10_000 },
  );
  expect(uploadRequests).toBe(1);

  // B (ready, queued) + C = 2,00 КБ > 1,50 КБ available: the warning must
  // appear before either B or C starts.
  await input.setInputFiles({
    name: 'c-new.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1024, 3),
  });
  const warning = dialog.locator('.upload-disk-warning');
  await expect(warning).toContainText('Выбрано 2,00 КБ');
  await expect(warning).toContainText('доступно для загрузки 1,50 КБ');
  await expect(dialog.getByRole('button', { name: 'Всё равно загрузить' })).toBeVisible();
  await page.waitForTimeout(250);
  expect(uploadRequests).toBe(1);

  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 15_000 });
  expect(uploadRequests).toBe(1);
});

test('live warning excludes uploading file already accounted by server available and updates', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    available: 4096,
    upload_507: 0,
    upload_507_middleware: 0,
    upload_delay_ms: 5000,
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'slow.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(2048, 4),
  });
  await expect(dialog.locator('.upload-item--uploading')).toContainText('slow.mp3');

  // While the file is uploading, the server's available_bytes already excludes
  // its reserved/written bytes; it must not be counted again as a selection.
  await setDisk(request, { available: 500 });
  await dialog
    .locator('.upload-disk')
    .getByRole('button', { name: 'Обновить данные о месте на диске' })
    .click();
  await expect(dialog.locator('.upload-disk')).toContainText('Доступно для загрузки 500 Б');
  await expect(dialog.locator('.upload-item--uploading')).toBeVisible();
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);

  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 15_000 });
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);
});

test('upload dialog shows honest unavailable state with retry instead of fake zeros', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1, fail: 1 });
  const dialog = await openUploadDialog(page);
  const disk = dialog.locator('.upload-disk');
  await expect(disk.getByText('Не удалось получить данные о месте на диске')).toBeVisible();
  await expect(dialog.locator('.upload-disk__bar')).toHaveCount(0);
  await expect(disk).not.toContainText('Всего');
  await expect(disk).not.toContainText('0 Б');
  await setDisk(request, { fail: 0, system_reserve: 3 * GIB });
  await disk.getByRole('button', { name: 'Повторить' }).click();
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  await expect(disk).toContainText('Системный резерв 3,00 ГБ');
});

test('unavailable disk status never fakes space or blocks uploads in preflight', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1, fail: 1, upload_507: 0 });
  const dialog = await openUploadDialog(page);
  const disk = dialog.locator('.upload-disk');
  await expect(disk.getByText('Не удалось получить данные о месте на диске')).toBeVisible();
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'offline-disk.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.alloc(1024, 4),
  });
  await expect(dialog.locator('.upload-disk-warning')).toHaveCount(0);
  await expect(dialog.locator('.upload-disk__bar')).toHaveCount(0);
  await expect(disk).not.toContainText('Всего');
  await expect(disk).not.toContainText('0 Б');
  await expect(dialog.getByText('Добавлено: 1')).toBeVisible({ timeout: 10_000 });
});

test('upload dialog refreshes disk state on selection and periodic polling', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1, system_reserve: 3 * GIB, available: 30 * GIB });
  let requests = 0;
  page.on('request', (req) => {
    if (req.url().includes('/storage/disk')) requests += 1;
  });
  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
  const initial = requests;
  expect(initial).toBeGreaterThan(0);
  await setDisk(request, { available: 25 * GIB });
  await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
    name: 'refresh.mp3',
    mimeType: 'audio/mpeg',
    buffer: Buffer.from('audio-refresh'),
  });
  await expect(dialog.locator('.upload-disk').getByText('Доступно для загрузки 25,0 ГБ')).toBeVisible({
    timeout: 10_000,
  });
  const afterSelect = requests;
  // Periodic polling keeps shared state current while the window stays open.
  await expect
    .poll(() => requests, { timeout: 8_000, intervals: [500] })
    .toBeGreaterThan(afterSelect);
  await dialog.getByRole('button', { name: 'Закрыть' }).click();
  const closedCount = requests;
  await page.waitForTimeout(6000);
  expect(requests).toBe(closedCount);
});

test('owner changes shared system reserve in platform UI and station upload sees it', async ({
  page,
  request,
}) => {
  await setDisk(request, { reset: 1 });
  await page.goto('/admin/platform');
  const card = page.locator('.settings-panel').filter({ has: page.getByRole('heading', { name: 'Системный резерв диска' }) });
  await expect(card).toBeVisible();
  await expect(card).toContainText('Единый резерв для всех станций');
  const input = card.getByLabel('Резерв, ГБ');
  await expect(input).toHaveValue('3');
  await input.fill('5');
  await card.getByRole('button', { name: 'Сохранить резерв' }).click();
  await expect(card.getByText('Сохранено')).toBeVisible();
  const settings = await (await request.get(`${BASE}/api/platform/disk`, { headers: { cookie: 'mock_session=1' } })).json();
  expect(settings.reserve_bytes).toBe(5 * GIB);
  expect(settings.persisted).toBe(true);
  // Non-owner cannot change the owner setting.
  await request.get(`${BASE}/api/mock/set-user?username=admin&role=admin&can_create=0`);
  const denied = await request.put(`${BASE}/api/platform/disk/reserve`, {
    headers: { cookie: 'mock_session=1' },
    data: { reserve_bytes: 1 },
  });
  expect(denied.status()).toBe(403);
  await request.get(`${BASE}/api/mock/set-user?username=owner&role=owner`);

  const dialog = await openUploadDialog(page);
  await expect(dialog.locator('.upload-disk')).toContainText('Системный резерв 5,00 ГБ');
  await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
});

test('upload disk indicator is compact and readable on 390 and 320 widths', async ({
  page,
  request,
}) => {
  await setDisk(request, {
    reset: 1,
    total: 40 * GIB,
    used: 16 * GIB,
    free: 24 * GIB,
    reserved: 4 * GIB,
    system_reserve: 6 * GIB,
    available: 14 * GIB,
  });
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    const dialog = await openUploadDialog(page);
    await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow, `upload dialog at ${width}`).toBeLessThanOrEqual(1);
    const box = await dialog.locator('.upload-disk').boundingBox();
    expect(box?.width ?? 0).toBeLessThanOrEqual(width);
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  }
});

test('upload preflight warning and confirmation fit 390 and 320 widths without console errors', async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  await setDisk(request, { reset: 1, available: 1000, upload_507: 0 });
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 844 });
    await page.goto('/admin/stations/vanilla-dream/library');
    await page.getByRole('button', { name: 'Загрузить', exact: true }).click();
    const dialog = page.getByRole('dialog', { name: 'Загрузка музыки' });
    await expect(dialog.locator('.upload-disk__bar')).toBeVisible();
    await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
      name: 'too-big.mp3',
      mimeType: 'audio/mpeg',
      buffer: Buffer.alloc(2048, 1),
    });
    await expect(dialog.locator('.upload-disk-warning')).toContainText('Выбрано 2,00 КБ');
    await expect(dialog.getByRole('button', { name: 'Всё равно загрузить' })).toBeVisible();
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow, `upload warning at ${width}`).toBeLessThanOrEqual(1);
    const box = await dialog.locator('.upload-disk-warning').boundingBox();
    expect(box?.width ?? 0).toBeLessThanOrEqual(width);
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  }
  expect(errors).toEqual([]);
});

test('mobile 507 error text with available volume is fully visible without clipping', async ({
  page,
  request,
}) => {
  for (const [width, height] of [[390, 844], [320, 568]]) {
    await request.get(`${BASE}/api/mock/reset`);
    await page.setViewportSize({ width, height });
    await setDisk(request, {
      reset: 1,
      total: 40 * GIB,
      used: 20 * GIB,
      free: 20 * GIB,
      reserved: 0,
      system_reserve: 1000,
      available: 1000,
      upload_507: 1,
      upload_507_middleware: 0,
      upload_delay_ms: 200,
    });
    const dialog = await openUploadDialog(page);
    await dialog.getByLabel('Выбрать аудиофайлы для загрузки').setInputFiles({
      name: 'too-big.mp3',
      mimeType: 'audio/mpeg',
      buffer: Buffer.alloc(2048, 1),
    });
    await dialog.getByRole('button', { name: 'Всё равно загрузить' }).click();
    const meta = dialog.locator('.upload-item--error .upload-item__meta');
    await expect(meta).toContainText('Недостаточно свободного места на диске');
    await expect(meta).toContainText('Доступно для загрузки: 1000 Б');
    const metrics = await meta.evaluate((element) => {
      const rect = element.getBoundingClientRect();
      const style = window.getComputedStyle(element);
      return {
        clientWidth: element.clientWidth,
        scrollWidth: element.scrollWidth,
        whiteSpace: style.whiteSpace,
        overflow: style.overflow,
        top: rect.top,
        bottom: rect.bottom,
        viewportHeight: window.innerHeight,
      };
    });
    expect(metrics.whiteSpace, `${width}x${height}`).not.toBe('nowrap');
    expect(metrics.scrollWidth, `${width}x${height}`).toBeLessThanOrEqual(metrics.clientWidth + 1);
    expect(metrics.top, `${width}x${height}`).toBeGreaterThanOrEqual(0);
    expect(metrics.bottom, `${width}x${height}`).toBeLessThanOrEqual(metrics.viewportHeight + 1);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow, `${width}x${height}`).toBeLessThanOrEqual(1);
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  }
});
