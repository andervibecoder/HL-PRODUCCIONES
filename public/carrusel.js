for (const carousel of document.querySelectorAll('[data-carousel]')) {
  const track = carousel.querySelector('[data-track]');
  const slides = () => Array.from(track.children).filter(slide => !slide.hidden);
  const local = selector => Array.from(carousel.querySelectorAll(selector))
    .filter(el => el.closest('[data-carousel]') === carousel);
  const buttons = local('[data-step]');
  const [jump] = local('[data-jump]');
  const [counter] = local('output');
  let activeSlide;
  let activeCount = -1;
  const current = () => Math.min(slides().length - 1, Math.round(track.scrollLeft / (track.clientWidth || 1)));
  function go(index) {
    const next = Math.max(0, Math.min(index, slides().length - 1));
    track.scrollTo({left: next * track.clientWidth, behavior: 'instant'});
    refresh();
  }
  function refresh() {
    const index = current();
    if (jump) jump.selectedIndex = index;
    const visible = slides();
    const nextSlide = visible[index];
    if (activeSlide !== nextSlide || activeCount !== visible.length) {
      activeSlide = nextSlide;
      activeCount = visible.length;
      for (const slide of track.children) {
        if (slide !== activeSlide && slide.contains(document.activeElement)) {
          track.focus({preventScroll: true});
        }
        slide.inert = slide !== activeSlide;
      }
      if (counter) {
        const title = activeSlide?.querySelector('h2')?.textContent.trim();
        const position = visible.length ? (index + 1) + ' / ' + visible.length : '0 / 0';
        counter.value = title ? title + ' · ' + position : position;
      }
    }
    for (const btn of buttons) {
      const unavailable = !visible.length || (Number(btn.dataset.step) < 0 ? index === 0 : index === visible.length - 1);
      if (btn === document.activeElement && unavailable) track.focus({preventScroll: true});
      btn.disabled = unavailable;
    }
  }
  for (const btn of buttons) btn.addEventListener('click', () => go(current() + Number(btn.dataset.step)));
  if (jump) jump.addEventListener('change', () => go(jump.selectedIndex));
  track.addEventListener('scroll', refresh, {passive: true});
  track.addEventListener('keydown', event => {
    if (event.target !== track || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const direction = {ArrowLeft: -1, ArrowRight: 1}[event.key];
    if (!direction) return;
    event.preventDefault();
    go(current() + direction);
  });
  for (const filter of local('[data-category]')) {
    filter.addEventListener('click', () => {
      for (const card of track.children) card.hidden = !!filter.dataset.category && card.dataset.categoryName !== filter.dataset.category;
      for (const option of local('[data-category]')) option.setAttribute('aria-pressed', String(option === filter));
      track.scrollLeft = 0;
      refresh();
    });
  }
  const selected = slides().findIndex(slide => slide.id === track.dataset.selectedCard);
  if (selected >= 0) go(selected);
  else refresh();
}


for (const copy of document.querySelectorAll('[data-scroll-copy]')) {
  const hint = copy.nextElementSibling;
  const updateHint = () => { hint.hidden = copy.scrollHeight <= copy.clientHeight + 1; };
  const observer = new ResizeObserver(updateHint);
  observer.observe(copy);
  for (const child of copy.children) observer.observe(child);
}
