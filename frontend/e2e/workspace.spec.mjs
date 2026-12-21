import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, truncateSync } from 'node:fs';
import { dirname } from 'node:path';

async function sample(testInfo) {
  const path = testInfo.outputPath('sample.mp4');
  mkdirSync(dirname(path), { recursive: true });
  execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=24', '-t', '1', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', path]);
  return path;
}

test('server conversion, review, download and delete through the existing UI', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await expect(page.locator('#health-text')).toHaveText('System ready');
  await expect(page.locator('#page-title')).toHaveText('Video Library');
  await page.locator('[data-page="upload"]').click();
  await page.locator('#video-file').setInputFiles(await sample(testInfo));
  await page.locator('#video-encoder').selectOption('server');
  await page.locator('input[name="quality"][value="480p"]').check();
  await page.locator('#upload-button').click();
  await expect(page.locator('#queue-page')).toHaveClass(/active-page/);
  await expect(page.locator('#queue-list .status.Done')).toHaveCount(2, { timeout: 45_000 });
  await page.locator('[data-page="library"]').click();
  const card = page.locator('#video-grid .video-card').first();
  await expect(card).toContainText('sample.mp4');
  await card.locator('[data-review-job]').click();
  await expect(page.locator('#review-dialog')).toBeVisible();
  await expect(page.locator('#review-download')).toBeEnabled();
  const downloadPromise = page.waitForEvent('download');
  await page.locator('#review-download').click();
  const download = await downloadPromise;
  const path = await download.path();
  expect(download.suggestedFilename()).toMatch(/sample-(720p|480p)\.mp4/);
  const info = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_streams', '-of', 'json', path], { encoding: 'utf8' }));
  const stream = info.streams.find(stream => stream.codec_type === 'video');
  expect(stream.codec_name).toBe('h264');
  expect(stream.height).toBe(download.suggestedFilename().endsWith('-480p.mp4') ? 480 : 720);
  await page.keyboard.press('Escape');
  await expect(page.locator('#review-dialog')).not.toBeVisible();
  page.once('dialog', dialog => dialog.accept());
  await card.locator('[data-delete-job]').click();
  await expect(page.locator('#video-grid .video-card')).toHaveCount(1);
  await page.reload();
  await expect(page.locator('#video-grid .video-card')).toHaveCount(1);
  await page.locator('[data-page="profile"]:visible').click();
  await expect(page.locator('#profile-name')).toHaveText('Guest workspace');
  expect(errors).toEqual([]);
});

test('mobile navigation and the cinematic intro remain usable', async ({ page }) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await expect(page.locator('#page-title')).toHaveText('Video Library');
  await page.locator('[data-page="upload"]').click();
  await expect(page.locator('#upload-form')).toBeVisible();
  await page.locator('#operation').selectOption('compress');
  await expect(page.locator('#compression-controls')).toBeVisible();
  await page.locator('#compression').selectOption('target');
  await expect(page.locator('#target-size-field')).toBeVisible();
  await page.goto('/?intro=1');
  await expect(page.locator('#skip-intro')).toBeVisible();
  await page.locator('#skip-intro').click();
  await expect(page.locator('#library-page')).toBeVisible();
  expect(errors).toEqual([]);
});

test('processing path explains server-only choices before submission', async ({ page }, testInfo) => {
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  const samplePath = await sample(testInfo);
  await page.locator('#video-file').setInputFiles(samplePath);
  await expect(page.locator('#form-message')).toContainText('try this device first');
  await page.locator('#video-encoder').selectOption('server');
  await expect(page.locator('#form-message')).toContainText('will upload to the server');
  await page.locator('#video-encoder').selectOption('auto');
  await page.locator('#enhance-sharpness').check();
  await expect(page.locator('#form-message')).toContainText('will upload to the server');
  await page.locator('#enhance-sharpness').uncheck();
  await page.locator('input[name="quality"][value="480p"]').check();
  await expect(page.locator('#form-message')).toContainText('try this device first');
  await page.locator('#video-encoder').selectOption('av1');
  await expect(page.locator('#form-message')).toContainText('mixed outputs cannot use the server');
  await page.locator('#video-encoder').selectOption('auto');
  await page.locator('input[name="quality"][value="480p"]').uncheck();
  truncateSync(samplePath, 300 * 1024 * 1024);
  await page.locator('#video-file').setInputFiles([]);
  await page.locator('#video-file').setInputFiles(samplePath);
  await expect(page.locator('#form-message')).toContainText('will upload to the server');
});

test('failed browser conversion asks before uploading and cancellation sends no file', async ({ page }, testInfo) => {
  const uploads = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes('/api/')) uploads.push(request.url());
  });
  await page.addInitScript(() => {
    window.Worker = class { constructor() { throw new Error('Unsupported codec'); } };
  });
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  await page.locator('#video-file').setInputFiles(await sample(testInfo));
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('Unsupported codec');
    await dialog.dismiss();
  });
  await page.locator('#upload-button').click();
  await expect(page.locator('#form-message')).toContainText('Server upload cancelled');
  expect(uploads).toEqual([]);
});

test('accepting browser fallback uploads once and completes the server job', async ({ page }, testInfo) => {
  const uploads = [];
  page.on('request', request => {
    if (request.method() === 'POST' && /\/api\/upload-tickets\/[^/]+$/.test(request.url())) uploads.push(request.url());
  });
  await page.addInitScript(() => {
    window.Worker = class { constructor() { throw new Error('Unsupported codec'); } };
  });
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  await page.locator('#video-file').setInputFiles(await sample(testInfo));
  page.once('dialog', async dialog => {
    expect(dialog.message()).toContain('Unsupported codec');
    await dialog.accept();
  });
  await page.locator('#upload-button').click();
  await expect(page.locator('#queue-list .status.Done')).toHaveCount(1, { timeout: 45_000 });
  expect(uploads).toHaveLength(1);
});
