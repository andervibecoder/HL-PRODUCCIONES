const dialog = document.querySelector('.live-edit-dialog');
const frame = dialog.querySelector('iframe');
const title = dialog.querySelector('h2');

let editedCard;

for (const link of document.querySelectorAll('[data-live-edit]')) {
  link.addEventListener('click', event => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    editedCard = link.closest('article[id]');
    title.textContent = link.textContent.trim();
    frame.src = link.href;
    dialog.showModal();
  });
}

frame.addEventListener('load', () => {
  if (!frame.contentDocument?.querySelector('[data-edit-saved]')) return;
  const target = new URL(location.href);
  if (editedCard) target.hash = editedCard.id;
  target.searchParams.set('publicado', '1');
  location.replace(target);
});

const current = new URL(location.href);
if (current.searchParams.get('publicado') === '1') {
  current.searchParams.delete('publicado');
  history.replaceState(history.state, '', current);
  const status = document.querySelector('[data-live-status]');
  status.hidden = false;
  status.textContent = 'Cambios publicados.';
}

const card = location.hash.match(/^#ficha-\d+$/);
if (card) document.getElementById(card[0].slice(1))?.scrollIntoView({block: 'nearest', inline: 'start'});
