import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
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
  await page.keyboard.press('Escape');
  await expect(page.locator('#library-page')).toBeVisible();
  expect(errors).toEqual([]);
});

test('automatic excerpt controls route a valid range to the server', async ({ page }, testInfo) => {
  const uploads = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes('/api/upload')) uploads.push(request.url());
  });
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  await page.locator('#video-file').setInputFiles(await sample(testInfo));
  await page.locator('#video-encoder').selectOption('auto');
  await page.locator('#trim-start').fill('0.8');
  await page.locator('#trim-end').fill('0.2');
  await page.locator('#upload-button').click();
  await expect(page.locator('#form-message')).toContainText('valid start and end time');
  expect(uploads).toEqual([]);
  await page.locator('#trim-start').fill('0.2');
  await page.locator('#trim-end').fill('0.8');
  await page.locator('#upload-button').click();
  await expect(page.locator('#queue-page')).toHaveClass(/active-page/);
  await expect(page.locator('#queue-list .status.Done')).toHaveCount(1, { timeout: 45_000 });
  expect(uploads.length).toBeGreaterThan(0);
});

test('visible Skip intro control opens the workspace', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto('/?intro=1');
  const skip = page.locator('#skip-intro');
  await expect(skip).toBeVisible();
  await skip.click();
  await expect(page.locator('#library-page')).toBeVisible();
  await expect(page.locator('#app')).not.toHaveClass(/is-entering/);
});

test('switching from a trim to compression ignores the hidden range', async ({ page }, testInfo) => {
  const uploads = [];
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes('/api/upload')) uploads.push(request.postData() || '');
  });
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  await page.locator('#video-file').setInputFiles(await sample(testInfo));
  await page.locator('#video-encoder').selectOption('server');
  await page.locator('#trim-start').fill('0.2');
  await page.locator('#trim-end').fill('0.8');
  await page.locator('#operation').selectOption('compress');
  await expect(page.locator('#trim-start')).toBeDisabled();
  await expect(page.locator('#trim-end')).toBeDisabled();
  await page.locator('#upload-button').click();
  await expect(page.locator('#queue-page')).toHaveClass(/active-page/);
  await expect(page.locator('#queue-list .status.Done')).toHaveCount(1, { timeout: 45_000 });
  expect(uploads.length).toBeGreaterThan(0);
  expect(uploads.join('')).not.toMatch(/name="trim_(start|end)"/);
});
