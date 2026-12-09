const input = document.querySelector('input[name="video_file"]');
const form = input.form;
const token = form.elements.carga;
const status = form.querySelector('[data-upload-status]');
const chunkSize = 4 * 1024 * 1024;
let offset = 0;
let busy = false;
input.addEventListener('change', () => {
  offset = 0;
  token.value = '';
  status.textContent = '';
});
form.addEventListener('submit', async event => {
  const file = input.files[0];
  if (!file) return;
  event.preventDefault();
  if (busy) return;
  busy = true;
  const button = form.querySelector('button');
  button.disabled = true;
  input.disabled = true;
  try {
    if (!file.size) throw new Error('El archivo está vacío.');
    if (!token.value) token.value = crypto.randomUUID().replaceAll('-', '') + '-' + file.size;
    while (offset < file.size) {
      status.textContent = 'Subiendo video · ' + Math.floor(offset / file.size * 100) + ' %';
      const params = new URLSearchParams({accion:'subir-video', carga:token.value, offset:String(offset)});
      const response = await fetch('/admin?' + params, {
        method:'POST',
        headers:{'X-CSRF-Token':form.elements.csrf.value},
        body:file.slice(offset, offset + chunkSize)
      });
      if (response.status === 401 || response.status === 403) throw new Error('Vuelve a iniciar sesión para subir el video.');
      if ([410,415,507].includes(response.status)) throw new Error(await response.text());
      if (!response.ok) throw new Error('Carga interrumpida. Pulsa Publicar ficha para reintentar.');
      const next = (await response.json()).offset;
      if (!Number.isSafeInteger(next) || next <= offset || next > file.size) throw new Error('No se pudo confirmar la carga.');
      offset = next;
    }
    status.textContent = 'Video cargado. Publicando ficha…';
    HTMLFormElement.prototype.submit.call(form);
  } catch (error) {
    status.textContent = error instanceof TypeError ? 'Conexión interrumpida. Pulsa Publicar ficha para continuar.' : error.message;
    input.disabled = false;
    button.disabled = false;
    busy = false;
  }
});
