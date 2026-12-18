import { test, expect } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync, openSync, closeSync, writeSync, ftruncateSync, statSync } from 'node:fs';
import { dirname } from 'node:path';

test('private preview never contacts production and converts on-device', async ({ page }, testInfo) => {
  const requests = [], errors = [];
  page.on('request', request => requests.push(request.url()));
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await expect(page.locator('#health-text')).toHaveText('On-device preview');
  await page.locator('[data-page="upload"]').click();
  const path = testInfo.outputPath('sample.mp4');
  mkdirSync(dirname(path), { recursive: true });
  execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=24', '-t', '1', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', path]);
  await page.locator('#video-file').setInputFiles(path);
  await page.locator('#video-encoder').selectOption('server');
  await page.locator('#upload-button').click();
  await expect(page.locator('#form-message')).toContainText('on-device conversion only');
  await page.locator('#video-encoder').selectOption('auto');
  await page.locator('#upload-button').click();
  await expect(page.locator('#library-page')).toHaveClass(/active-page/, { timeout: 45_000 });
  const card = page.locator('#video-grid .video-card');
  await expect(card).toContainText('Converted on this device');
  const downloadPromise = page.waitForEvent('download');
  await card.locator('[data-download-job]').click();
  const download = await downloadPromise;
  const info = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_streams', '-of', 'json', await download.path()], { encoding: 'utf8' }));
  expect(info.streams.some(stream => stream.codec_name === 'h264')).toBe(true);
  await page.locator('[data-page="profile"]:visible').click();
  await expect(page.locator('#profile-status')).toContainText('unavailable in this preview');
  expect(requests.every(url => !url.includes('mediatranscode2-api.onrender.com') && !url.includes('/api/'))).toBe(true);
  expect(errors).toEqual([]);
});

test('AV1 downscale previews a real video without uploading it', async ({ page }, testInfo) => {
  const requests = [];
  page.on('request', request => requests.push(request.url()));
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  const path = testInfo.outputPath('resize.mkv');
  mkdirSync(dirname(path), { recursive: true });
  execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=960x540:rate=24', '-t', '1', '-c:v', 'libvpx-vp9', '-deadline', 'realtime', '-cpu-used', '8', '-threads', '1', '-pix_fmt', 'yuv420p', path]);
  await page.locator('#video-file').setInputFiles(path);
  await page.locator('#video-encoder').selectOption('av1');
  await page.locator('input[name="quality"][value="720p"]').uncheck();
  await page.locator('input[name="quality"][value="480p"]').check();
  await page.locator('#upload-button').click();
  await expect(page.locator('#library-page')).toHaveClass(/active-page/, { timeout: 45_000 });
  const downloadPromise = page.waitForEvent('download');
  await page.locator('#video-grid [data-download-job]').click();
  const download = await downloadPromise;
  const info = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-show_streams', '-of', 'json', await download.path()], { encoding: 'utf8' }));
  const stream = info.streams.find(stream => stream.codec_type === 'video');
  expect(stream.width).toBeLessThanOrEqual(854);
  expect(stream.height).toBeLessThanOrEqual(480);
  expect(stream.codec_name).toBe('av1');
  expect(requests.every(url => !url.includes('/api/'))).toBe(true);
});

test('larger automatic AVC input is remuxed on-device with identical video and audio packets', async ({ page }, testInfo) => {
  const requests=[];
  page.on('request', request=>requests.push(request.url()));
  await page.addInitScript(()=>{
    Object.defineProperty(navigator,"deviceMemory",{value:8});
    Object.defineProperty(navigator,"hardwareConcurrency",{value:8});
  });
  await page.goto('/');
  await page.locator('[data-page="upload"]').click();
  const path=testInfo.outputPath('large-compatible.mp4');
  mkdirSync(dirname(path),{recursive:true});
  execFileSync('ffmpeg',['-v','error','-f','lavfi','-i','testsrc2=size=640x360:rate=24',
    '-f','lavfi','-i','sine=frequency=667:sample_rate=48000','-t','1',
    '-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac',path]);
  // A legal MP4 free box crosses the size threshold without huge CI media.
  const desired=105*1024*1024, length=statSync(path).size;
  const header=Buffer.alloc(8);header.writeUInt32BE(desired-length);header.write('free',4,'ascii');
  const descriptor=openSync(path,'r+');try{
    writeSync(descriptor,header,0,header.length,length);ftruncateSync(descriptor,desired);
  }finally{closeSync(descriptor);}
  await page.locator('#video-file').setInputFiles(path);
  await page.locator('#video-encoder').selectOption('auto');
  await page.locator('#upload-button').click();
  await expect(page.locator('#library-page')).toHaveClass(/active-page/,{timeout:45_000});
  const downloaded=page.waitForEvent('download');
  await page.locator('#video-grid [data-download-job]').click();
  const result=await downloaded;
  const hash=(file)=>execFileSync('ffmpeg',['-v','error','-i',file,'-map','0:v:0','-map','0:a:0',
    '-c','copy','-f','streamhash','-'],{encoding:'utf8'});
  expect(hash(await result.path())).toBe(hash(path));
  expect(requests.every(url=>!url.includes('/api/'))).toBe(true);
});
