for (const editor of document.querySelectorAll('[data-photo-editor]')) {
  const form = editor.closest('form');
  const urls = form.elements.photos;
  const uploads = form.elements.photos_file;
  const payload = form.elements.photo_frames;
  const choice = editor.querySelector('[data-photo-choice]');
  const fit = editor.querySelector('[data-photo-fit]');
  const horizontal = editor.querySelector('[data-photo-x]');
  const vertical = editor.querySelector('[data-photo-y]');
  const image = editor.querySelector('[data-photo-preview] img');
  const imageError = editor.querySelector('[data-photo-error]');
  const saved = new Map(Object.entries(JSON.parse(editor.querySelector('[data-photo-frames]').textContent)));
  const center = {fit: 'contain', x: 50, y: 50};
  let newPhotos = [];
  let photos = [];
  let drag;

  function imageUrls() {
    return urls.value.split(/\r?\n/).map(url => url.trim()).filter(Boolean);
  }

  function frameOf(photo) {
    return (photo.file ? photo.frame : saved.get(photo.src)) || center;
  }

  function previewUrl(src) {
    if (/[\s\\]/.test(src)) return '';
    if (src.startsWith('/') && !src.startsWith('//')) return src;
    try {
      const url = new URL(src);
      if (url.protocol === 'https:' && !url.username && !url.password) return url.href;
    } catch {}
    return '';
  }

  function paint(frame) {
    image.style.objectFit = frame.fit;
    image.style.objectPosition = frame.x + '% ' + frame.y + '%';
  }

  function showPhoto() {
    drag = undefined;
    const photo = photos[choice.selectedIndex];
    if (!photo) {
      image.removeAttribute('src');
      return;
    }
    const frame = frameOf(photo);
    fit.value = frame.fit;
    horizontal.value = frame.x;
    vertical.value = frame.y;
    paint(frame);
    const src = photo.file ? photo.src : previewUrl(photo.src);
    imageError.hidden = Boolean(src);
    if (src) image.setAttribute('src', src);
    else image.removeAttribute('src');
  }

  function updateChoices(preferNew = false) {
    const previous = photos[choice.selectedIndex];
    const existing = imageUrls().map((src, index) => ({src, label: 'Foto ' + (index + 1)}));
    photos = existing.concat(newPhotos);
    choice.replaceChildren(...photos.map((photo, index) => new Option(photo.label, String(index))));
    editor.hidden = photos.length === 0;
    const previousIndex = previous ? photos.findIndex(photo => photo.src === previous.src) : -1;
    if (photos.length) choice.selectedIndex = preferNew && newPhotos.length ? existing.length : Math.max(0, previousIndex);
    showPhoto();
  }

  function recordFrame() {
    const photo = photos[choice.selectedIndex];
    if (!photo) return;
    const frame = {fit: fit.value, x: Number(horizontal.value), y: Number(vertical.value)};
    const custom = frame.fit !== center.fit || frame.x !== center.x || frame.y !== center.y;
    if (photo.file) photo.frame = custom ? frame : null;
    else if (custom) saved.set(photo.src, frame);
    else saved.delete(photo.src);
    paint(frame);
  }

  urls.addEventListener('change', () => updateChoices());
  uploads.addEventListener('change', () => {
    for (const photo of newPhotos) URL.revokeObjectURL(photo.src);
    newPhotos = Array.from(uploads.files, file => ({
      file, src: URL.createObjectURL(file), label: 'Nueva · ' + file.name, frame: null,
    }));
    updateChoices(true);
  });
  choice.addEventListener('change', showPhoto);
  for (const control of [fit, horizontal, vertical]) control.addEventListener('input', recordFrame);
  image.addEventListener('load', () => { imageError.hidden = true; });
  image.addEventListener('error', () => { imageError.hidden = false; });
  editor.querySelector('[data-photo-reset]').addEventListener('click', () => {
    horizontal.value = center.x;
    vertical.value = center.y;
    recordFrame();
  });

  image.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0 || !image.naturalWidth) return;
    const scale = Math[fit.value === 'cover' ? 'max' : 'min'](
      image.clientWidth / image.naturalWidth, image.clientHeight / image.naturalHeight,
    );
    drag = {
      pointer: event.pointerId, startX: event.clientX, startY: event.clientY,
      x: Number(horizontal.value), y: Number(vertical.value),
      spaceX: image.clientWidth - image.naturalWidth * scale,
      spaceY: image.clientHeight - image.naturalHeight * scale,
    };
    image.setPointerCapture(event.pointerId);
  });
  image.addEventListener('pointermove', event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    const position = (initial, delta, space) => Math.abs(space) < 1
      ? initial
      : Math.min(100, Math.max(0, Math.round(initial + delta * 100 / space)));
    horizontal.value = position(drag.x, event.clientX - drag.startX, drag.spaceX);
    vertical.value = position(drag.y, event.clientY - drag.startY, drag.spaceY);
    recordFrame();
  });
  image.addEventListener('lostpointercapture', () => { drag = undefined; });

  form.addEventListener('submit', () => {
    payload.value = JSON.stringify({
      saved: Object.fromEntries(imageUrls().filter(url => saved.has(url)).map(url => [url, saved.get(url)])),
      uploads: newPhotos.map(photo => photo.frame),
    });
  });
  updateChoices();
}
