for (const carousel of document.querySelectorAll('[data-carousel]')) {
  const track = carousel.querySelector('[data-track]');
  const slides = Array.from(track.children);
  const local = selector => Array.from(carousel.querySelectorAll(selector))
    .filter(el => el.closest('[data-carousel]') === carousel);
  const buttons = local('[data-step]');
  const [jump] = local('[data-jump]');
  const [counter] = local('output');
  const current = () => Math.min(slides.length - 1, Math.round(track.scrollLeft / (track.clientWidth || 1)));
  function go(index) {
    const next = Math.max(0, Math.min(index, slides.length - 1));
    track.scrollTo({left: next * track.clientWidth, behavior: 'instant'});
  }
  function refresh() {
    const index = current();
    if (jump) jump.selectedIndex = index;
    if (counter) counter.value = (index + 1) + ' / ' + slides.length;
    for (const btn of buttons) btn.disabled = Number(btn.dataset.step) < 0 ? index === 0 : index === slides.length - 1;
  }
  for (const btn of buttons) btn.addEventListener('click', () => go(current() + Number(btn.dataset.step)));
  if (jump) jump.addEventListener('change', () => go(jump.selectedIndex));
  track.addEventListener('scroll', refresh, {passive: true});
  refresh();
}

