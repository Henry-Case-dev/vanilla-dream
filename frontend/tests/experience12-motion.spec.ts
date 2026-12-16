import { expect, test } from '@playwright/test';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const BASE = 'http://127.0.0.1:4199';
const EVIDENCE_DIR = process.env.VD_EVIDENCE_DIR ?? '';
if (EVIDENCE_DIR) mkdirSync(EVIDENCE_DIR, { recursive: true });

function evidenceFile(name: string): string | null {
  return EVIDENCE_DIR ? path.join(EVIDENCE_DIR, name) : null;
}

async function screenshot(page: import('@playwright/test').Page, name: string): Promise<string | null> {
  const file = evidenceFile(name);
  if (!file) return null;
  await page.screenshot({ path: file, fullPage: false });
  return file;
}

function matrixX(transform: string): number | null {
  const match = /^matrix(?:3d)?\(([^)]+)\)$/.exec(transform.trim());
  if (!match) return null;
  const parts = (match[1] ?? '').split(',').map((part) => Number.parseFloat(part.trim()));
  if (parts.length === 16) return parts[12] ?? 0;
  return parts[4] ?? 0;
}

async function addStation(
  request: import('@playwright/test').APIRequestContext,
  slug: string,
  name: string,
): Promise<void> {
  await request.get(
    `${BASE}/api/mock/station-extra?slug=${slug}&name=${encodeURIComponent(name)}&desired=playing`,
  );
}

async function sampleFrames(
  page: import('@playwright/test').Page,
  durationMs: number,
  stepMs = 25,
): Promise<Array<Record<string, unknown>>> {
  const frames: Array<Record<string, unknown>> = [];
  const start = Date.now();
  for (;;) {
    const sample = await page.evaluate(() => {
      const current = document.querySelector<HTMLElement>('.player-deck__slide--current');
      const outgoing = document.querySelector<HTMLElement>('.player-deck__slide--outgoing');
      const sheet = document.querySelector<HTMLElement>('.player-sheet');
      const root = document.querySelector<HTMLElement>('.player');
      return {
        url: location.pathname,
        transform: current ? getComputedStyle(current).transform : null,
        outgoing: outgoing ? getComputedStyle(outgoing).transform : null,
        outgoingPresent: Boolean(outgoing),
        sheetTop: sheet ? Math.round(sheet.getBoundingClientRect().top) : null,
        sheetOffset: root ? getComputedStyle(root).getPropertyValue('--sheet-offset').trim() : null,
        snap: root?.dataset.sheetSnap ?? null,
        now: Math.round(performance.now()),
      };
    });
    frames.push(sample);
    if (Date.now() - start >= durationMs) break;
    await page.waitForTimeout(stepMs);
  }
  return frames;
}

test('motion evidence: drag follows pointer, cancel and commit frames, sheet travel and reduced motion', async ({
  browser,
  request,
}) => {
  await request.get(`${BASE}/api/mock/reset`);
  await addStation(request, 'second-radio', 'Второе радио');
  await addStation(request, 'third-radio', 'Третье радио');
  const context = await browser.newContext({
    viewport: { width: 1366, height: 768 },
    permissions: ['clipboard-read', 'clipboard-write'],
  });
  const page = await context.newPage();
  const evidence: Record<string, unknown> = {};
  await page.goto(`${BASE}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  evidence.desktop_main = await screenshot(page, 'desktop-main.png');

  const stage = await page.locator('.player-deck__stage').boundingBox();
  const center = {
    x: (stage?.x ?? 0) + (stage?.width ?? 0) / 2,
    y: (stage?.y ?? 0) + (stage?.height ?? 0) / 2,
  };
  const width = stage?.width ?? 1200;

  // 1. Drag follows pointer 1:1 before release.
  const dragSamples: Array<Record<string, unknown>> = [];
  await page.mouse.move(center.x, center.y);
  await page.mouse.down();
  for (const dx of [-30, -70, -110, -160]) {
    await page.mouse.move(center.x + dx, center.y, { steps: 3, delay: 16 });
    const transform = await page
      .locator('.player-deck__slide--current')
      .evaluate((element) => getComputedStyle(element).transform);
    dragSamples.push({ dx, transform, x: matrixX(transform) });
  }
  evidence.drag_follow = dragSamples;
  const dragTransformX = dragSamples.at(-1)?.x;
  expect(typeof dragTransformX).toBe('number');
  expect(Math.abs((dragTransformX as number) + 160)).toBeLessThan(3);
  await screenshot(page, 'desktop-drag-intermediate.png');

  // 2. Cancel settle from dragged position: intermediate frames return smoothly to 0.
  await page.waitForTimeout(170);
  await page.mouse.up();
  const cancelFrames = await sampleFrames(page, 420, 25);
  evidence.cancel_frames = cancelFrames;
  const cancelXs = cancelFrames
    .map((frame) => matrixX(String(frame.transform ?? 'none')))
    .filter((value): value is number => value !== null);
  expect(cancelXs.some((x) => x < -4 && x > -170)).toBe(true);
  await page.waitForTimeout(80);
  const finalCancelTransform = await page
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  expect(finalCancelTransform === 'none' || Math.abs(matrixX(finalCancelTransform) ?? 0) < 1).toBe(true);
  expect(page.url()).not.toContain('second-radio');

  // 3. Commit slide: outgoing/incoming intermediate frames + URL change once.
  await page.mouse.move(center.x, center.y);
  await page.mouse.down();
  await page.mouse.move(center.x - width * 0.3, center.y, { steps: 8, delay: 16 });
  await page.mouse.up();
  const commitFrames = await sampleFrames(page, 380, 22);
  evidence.commit_frames = commitFrames;
  const midCommit = commitFrames.find(
    (frame) => frame.outgoingPresent && frame.url !== '/',
  );
  expect(midCommit).toBeTruthy();
  const outgoingX = matrixX(String(midCommit?.outgoing ?? 'none'));
  const incomingX = matrixX(String(midCommit?.transform ?? 'none'));
  expect(outgoingX).not.toBeNull();
  expect(incomingX).not.toBeNull();
  expect(Math.abs(outgoingX as number)).toBeGreaterThan(10);
  expect(Math.abs(incomingX as number)).toBeGreaterThan(10);
  await expect(page).toHaveURL(/\/second-radio\/$/);
  expect(
    commitFrames.filter((frame, index) => index > 0 && frame.url !== (commitFrames[index - 1]?.url ?? '')).length,
  ).toBeLessThanOrEqual(1);
  await page.waitForTimeout(250);

  // 4. Sheet handle click -> half, drag 1:1 to full, settle frames, escape.
  const halfStart = Date.now();
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  const halfFrames = await sampleFrames(page, 380, 25);
  evidence.half_frames = halfFrames;
  expect(Date.now() - halfStart).toBeGreaterThan(200);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  evidence.desktop_half = await screenshot(page, 'desktop-half.png');

  const handle = await page.locator('.player-sheet__handle').boundingBox();
  const hx = (handle?.x ?? 0) + (handle?.width ?? 0) / 2;
  const hy = (handle?.y ?? 0) + (handle?.height ?? 0) / 2;
  const sheetDragSamples: Array<Record<string, unknown>> = [];
  await page.mouse.move(hx, hy);
  await page.mouse.down();
  for (const dy of [-30, -70, -120, -180, -240]) {
    await page.mouse.move(hx, hy + dy, { steps: 3, delay: 16 });
    const top = await page
      .locator('.player-sheet')
      .evaluate((element) => Math.round(element.getBoundingClientRect().top));
    sheetDragSamples.push({ dy, top });
  }
  evidence.sheet_drag_follow = sheetDragSamples;
  const firstTop = Number(sheetDragSamples[0]?.top ?? 0);
  const lastTop = Number(sheetDragSamples.at(-1)?.top ?? 0);
  expect(firstTop - lastTop).toBeGreaterThan(120);
  await page.mouse.up();
  const fullFrames = await sampleFrames(page, 360, 22);
  evidence.full_frames = fullFrames;
  await page.waitForTimeout(150);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  evidence.desktop_full = await screenshot(page, 'desktop-full.png');
  await page.keyboard.press('Escape');
  await page.waitForTimeout(380);

  // 5. Reduced motion: instant snap without slide/travel.
  const reduced = await context.newPage();
  await reduced.emulateMedia({ reducedMotion: 'reduce' });
  await reduced.goto(`${BASE}/`);
  await expect(reduced.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  await reduced.getByRole('button', { name: 'Открыть подробности' }).click();
  await expect(reduced.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const reducedSheetTop = await reduced
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  expect(Math.abs(reducedSheetTop - 768 * 0.55)).toBeLessThan(4);
  await reduced.keyboard.press('Escape');
  const reducedStage = await reduced.locator('.player-deck__stage').boundingBox();
  const rc = {
    x: (reducedStage?.x ?? 0) + (reducedStage?.width ?? 0) / 2,
    y: (reducedStage?.y ?? 0) + (reducedStage?.height ?? 0) / 2,
  };
  await reduced.mouse.move(rc.x, rc.y);
  await reduced.mouse.down();
  await reduced.mouse.move(rc.x - 420, rc.y, { steps: 8, delay: 10 });
  const reducedDragTransform = await reduced
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  await reduced.mouse.up();
  await expect(reduced).toHaveURL(/\/second-radio\/$/);
  await expect(reduced.locator('.player-deck__slide--outgoing')).toHaveCount(0);
  evidence.reduced_motion = {
    sheetTop: reducedSheetTop,
    dragTransform: reducedDragTransform,
    outgoingAfterCommit: await reduced.locator('.player-deck__slide--outgoing').count(),
  };
  await screenshot(reduced, 'reduced-motion.png');
  await reduced.close();

  // 6. Mobile touch emulation: real touch swipe commit + sheet drag.
  const mobileContext = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });
  const mobile = await mobileContext.newPage();
  await mobile.goto(`${BASE}/`);
  await expect(mobile.locator('.public-hero__title')).toHaveText('Ночной трамвай');
  evidence.mobile_main = await screenshot(mobile, 'mobile-main.png');
  const mobileStage = await mobile.locator('.player-deck__stage').boundingBox();
  const mc = {
    x: (mobileStage?.x ?? 0) + (mobileStage?.width ?? 0) / 2,
    y: (mobileStage?.y ?? 0) + (mobileStage?.height ?? 0) / 2,
  };
  const cdp = await mobileContext.newCDPSession(mobile);
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchStart',
    touchPoints: [{ x: mc.x, y: mc.y }],
  });
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchMove',
    touchPoints: [{ x: mc.x - 190, y: mc.y }],
  });
  await mobile.waitForTimeout(40);
  const mobileDragTransform = await mobile
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  evidence.mobile_touch_drag = mobileDragTransform;
  expect(Math.abs(matrixX(mobileDragTransform) ?? 0)).toBeGreaterThan(100);
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await expect(mobile).toHaveURL(/\/second-radio\/$/, { timeout: 4000 });
  await mobile.waitForTimeout(380);
  await mobile.getByRole('button', { name: 'Открыть подробности' }).click();
  await mobile.waitForTimeout(380);
  const mh = await mobile.locator('.player-sheet__handle').boundingBox();
  const mx = (mh?.x ?? 0) + (mh?.width ?? 0) / 2;
  const my = (mh?.y ?? 0) + (mh?.height ?? 0) / 2;
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchStart',
    touchPoints: [{ x: mx, y: my }],
  });
  await cdp.send('Input.dispatchTouchEvent', {
    type: 'touchMove',
    touchPoints: [{ x: mx, y: my - 220 }],
  });
  await mobile.waitForTimeout(60);
  const mobileSheetTop = await mobile
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await mobile.waitForTimeout(380);
  await expect(mobile.locator('.player')).toHaveAttribute('data-sheet-snap', 'full');
  evidence.mobile_sheet = { duringDragTop: mobileSheetTop };
  evidence.mobile_full = await screenshot(mobile, 'mobile-full.png');
  await mobileContext.close();

  const file = evidenceFile('motion-evidence.json');
  if (file) writeFileSync(file, JSON.stringify(evidence, null, 2));
  await context.close();
});

test('second pointer and zoom-like cancel drags, sheet axis-locks horizontal travel and two-station previews follow direction', async ({
  page,
  request,
}) => {
  await request.get(`${BASE}/api/mock/reset`);
  await addStation(request, 'second-radio', 'Второе радио');
  await page.goto(`${BASE}/`);
  await expect(page.locator('.public-hero__title')).toHaveText('Ночной трамвай');

  // Две станции: превью следует направлению стрелки (prev входит слева -> preview слева).
  await expect(page.locator('.player-deck__preview')).toHaveCount(1);
  await page.getByRole('button', { name: 'Предыдущая станция' }).click();
  await expect(page).toHaveURL(/\/second-radio\/$/);
  await page.waitForTimeout(380);
  await expect(page.locator('.player-deck__preview')).toHaveCount(1);
  await expect(page.locator('.player-deck__preview')).toHaveClass(/player-deck__preview--single-left/);
  await expect(page.locator('.player-deck__preview')).not.toHaveClass(/player-deck__preview--single-right/);

  // Следующая стрелка входит справа -> preview снова справа.
  await page.getByRole('button', { name: 'Следующая станция' }).click();
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  await page.waitForTimeout(380);
  await expect(page.locator('.player-deck__preview')).toHaveClass(/player-deck__preview--single-right/);

  // Свайп вправо (prev) переставляет preview на левую сторону ещё во время drag.
  const stage = await page.locator('.player-deck__stage').boundingBox();
  const center = {
    x: (stage?.x ?? 0) + (stage?.width ?? 0) / 2,
    y: (stage?.y ?? 0) + (stage?.height ?? 0) / 2,
  };
  await page.mouse.move(center.x, center.y);
  await page.mouse.down();
  await page.mouse.move(center.x + 140, center.y, { steps: 6, delay: 14 });
  await expect(page.locator('.player-deck__preview')).toHaveClass(/player-deck__preview--single-left/);
  // Второй pointer (zoom/второй палец) отменяет активный drag и возвращает карточку.
  await page.dispatchEvent('.player-deck__stage', 'pointerdown', {
    pointerId: 2,
    pointerType: 'touch',
    isPrimary: false,
    button: 0,
    clientX: center.x,
    clientY: center.y,
  });
  await page.mouse.up();
  await page.waitForTimeout(320);
  await expect(page).toHaveURL(/\/vanilla-dream\/$/);
  const restTransform = await page
    .locator('.player-deck__slide--current')
    .evaluate((element) => getComputedStyle(element).transform);
  expect(restTransform === 'none' || Math.abs(matrixX(restTransform) ?? 0) < 1).toBe(true);
  await expect(page.locator('.player-deck__stage')).not.toHaveClass(/is-dragging/);

  // Шторка: горизонтальный drag по ручке не двигает её и не меняет snap.
  await page.getByRole('button', { name: 'Открыть подробности' }).click();
  await page.waitForTimeout(380);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const halfTop = await page
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  const handle = await page.locator('.player-sheet__handle').boundingBox();
  const hx = (handle?.x ?? 0) + (handle?.width ?? 0) / 2;
  const hy = (handle?.y ?? 0) + (handle?.height ?? 0) / 2;
  await page.mouse.move(hx, hy);
  await page.mouse.down();
  await page.mouse.move(hx + 120, hy + 4, { steps: 6, delay: 14 });
  const topDuringHorizontal = await page
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  expect(Math.abs(topDuringHorizontal - halfTop)).toBeLessThanOrEqual(1);
  await page.mouse.up();
  await page.waitForTimeout(380);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const topAfterHorizontal = await page
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  expect(Math.abs(topAfterHorizontal - halfTop)).toBeLessThanOrEqual(1);

  // Второй pointer во время вертикального drag ручки отменяет его и возвращает snap.
  await page.mouse.move(hx, hy);
  await page.mouse.down();
  await page.mouse.move(hx, hy - 150, { steps: 6, delay: 14 });
  await page.dispatchEvent('.player-sheet', 'pointerdown', {
    pointerId: 2,
    pointerType: 'touch',
    isPrimary: false,
    button: 0,
    clientX: hx,
    clientY: hy - 60,
  });
  await page.mouse.up();
  await page.waitForTimeout(420);
  await expect(page.locator('.player')).toHaveAttribute('data-sheet-snap', 'half');
  const topAfterCancel = await page
    .locator('.player-sheet')
    .evaluate((element) => Math.round(element.getBoundingClientRect().top));
  expect(Math.abs(topAfterCancel - halfTop)).toBeLessThanOrEqual(2);
});
