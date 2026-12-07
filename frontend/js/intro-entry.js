// Only an explicit intro request loads the animation libraries or media.
const root = document.documentElement;

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = src;
    script.onload = resolve;
    script.onerror = () => reject(new Error('The cinematic intro could not load.'));
    document.head.append(script);
  });
}

try {
  await loadScript('/assets/vendor/gsap.min.js');
  await loadScript('/assets/vendor/ScrollTrigger.min.js');
  const still = document.querySelector('.stage-still');
  still.src = still.dataset.src;
  root.classList.remove('intro-skipped', 'in-workspace');
  root.classList.add('js');
  await import('./main.js');
} catch (error) {
  root.classList.remove('js', 'is-entering');
  root.classList.add('intro-skipped', 'in-workspace');
  console.warn(error);
}
