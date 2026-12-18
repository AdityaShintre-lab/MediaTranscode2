import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, statSync, appendFileSync } from 'node:fs';
import { dirname } from 'node:path';

test('resumes a real multi-part upload after a page reload and downloads the conversion', async ({page}, testInfo) => {
  test.setTimeout(90_000);
  await page.addInitScript(() => { window.MEDIATRANSCODE_RESUMABLE = true; });
  const path = testInfo.outputPath('resumable.mp4');
  mkdirSync(dirname(path), {recursive:true});
  execFileSync('ffmpeg',['-v','error','-f','lavfi','-i','testsrc2=size=960x540:rate=24','-t','1','-c:v','libx264','-threads','1','-pix_fmt','yuv420p',path]);
  const amount = 4*1024*1024+65536-statSync(path).size;
  const box = Buffer.alloc(amount);
  box.writeUInt32BE(amount); box.write('free',4);
  appendFileSync(path,box);
  const partRequests = [];
  page.on('request', request => {
    if (request.method()==='PUT' && request.url().includes('/api/chunked-uploads/')) partRequests.push(request.url().split('/').at(-1));
  });
  async function select() {
    await page.locator('[data-page="upload"]').click();
    await page.locator('#video-file').setInputFiles(path);
    await page.locator('#video-encoder').selectOption('server');
    await page.locator('input[name="quality"][value="720p"]').uncheck();
    await page.locator('input[name="quality"][value="480p"]').check();
  }
  await page.goto('/');
  await expect(page.locator('#health-text')).toHaveText('System ready');
  await page.route('**/api/chunked-uploads/*/*/1', route => route.abort());
  await select();
  await page.locator('#upload-button').click();
  await expect(page.locator('#form-message')).toContainText('Could not reach', {timeout:30_000});
  // The bounded parallel lanes may acknowledge the smaller final part first.
  // Assert the exact attempts without depending on scheduling order.
  expect([...partRequests].sort()).toEqual(['0','1','1']);
  await page.unroute('**/api/chunked-uploads/*/*/1');
  await page.reload();
  await select();
  await page.locator('#upload-button').click();
  await expect(page.locator('#queue-page')).toHaveClass(/active-page/, {timeout:30_000});
  await expect(page.locator('#queue-list .status.Done')).toHaveCount(1, {timeout:45_000});
  expect([...partRequests].sort()).toEqual(['0','1','1','1']);
  await page.locator('[data-page="library"]').click();
  const card = page.locator('#video-grid .video-card');
  await expect(card).toContainText('resumable.mp4');
  const pending = page.waitForEvent('download');
  await card.locator('[data-download-job]').click();
  const download = await pending;
  const info = JSON.parse(execFileSync('ffprobe',['-v','error','-show_streams','-of','json',await download.path()],{encoding:'utf8'}));
  const video = info.streams.find(stream => stream.codec_type==='video');
  expect(video.height).toBe(480);
  expect(video.codec_name).toBe('h264');
  await page.reload();
  await expect(page.locator('#video-grid .video-card')).toHaveCount(1);
  page.once('dialog', dialog=>dialog.accept());
  await page.locator('#video-grid [data-delete-job]').click();
  await expect(page.locator('#video-grid .video-card')).toHaveCount(0);
});
