import json, pathlib, subprocess, time, re, os
video_rate=500000
byte_limit=510000
common=['ffmpeg','-hide_banner','-loglevel','error','-y']
for name in ['cinema','motion','screen']:
 src=f'{name}.mp4'
 for mode in ['baseline-veryfast','medium-1pass','medium-2pass']:
  dst=f'{name}-{mode}.mp4'; st=time.perf_counter()
  flags=['-i',src,'-an','-c:v','libx264','-threads','2','-pix_fmt','yuv420p','-preset','veryfast' if 'baseline' in mode else 'medium','-b:v',str(video_rate)]
  if mode.endswith('2pass'):
   log=f'{name}-pass'
   subprocess.run(common+flags+['-pass','1','-passlogfile',log,'-f','null',os.devnull],check=True)
   flags+=['-pass','2','-passlogfile',log]
  else:
   flags+=['-maxrate',str(int(video_rate*1.25)),'-bufsize',str(video_rate*2)]
  subprocess.run(common+flags+['-movflags','+faststart',dst],check=True)
  secs=time.perf_counter()-st; size=pathlib.Path(dst).stat().st_size
  r=subprocess.run(['ffmpeg','-hide_banner','-nostats','-threads','2','-i',dst,'-threads','2','-i',src,'-filter_complex_threads','2','-lavfi','ssim','-an','-f','null',os.devnull],capture_output=True,text=True,check=True)
  m=re.search(r'All:([0-9.]+)',r.stderr)
  print(json.dumps(dict(clip=name,mode=mode,bytes=size,within=size<=byte_limit,ssim=float(m[1]),seconds=round(secs,3))),flush=True)
