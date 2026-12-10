const cards = document.querySelectorAll('[data-catalog-card]');
const openedCard = document.querySelector('[data-open-card]');
openedCard?.scrollIntoView({block: 'start'});

function trackCatalog(card, event) {
  const body = new URLSearchParams({ficha: card.dataset.catalogCard, evento: event});
  if (!navigator.sendBeacon?.('/catalogo/actividad', body)) {
    fetch('/catalogo/actividad', {method: 'POST', body, keepalive: true}).catch(() => {});
  }
}

if ('IntersectionObserver' in window) {
  const visibility = new IntersectionObserver(entries => {
    for (const {target, isIntersecting, intersectionRatio} of entries) {
      if (isIntersecting && intersectionRatio >= .25 && !target.inert) {
        trackCatalog(target, 'view');
        visibility.unobserve(target);
      }
    }
  }, {threshold: .25});
  for (const card of cards) visibility.observe(card);
}

for (const card of cards) {
  card.querySelector('[data-card-quote]').addEventListener('click', () => trackCatalog(card, 'quote'));
  const share = card.querySelector('[data-card-share]');
  const status = card.querySelector('[data-share-status]');
  share.addEventListener('click', async event => {
    if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    if (!navigator.share && !navigator.clipboard?.writeText) return;
    event.preventDefault();
    const title = card.querySelector('h2').textContent.trim();
    try {
      if (navigator.share) {
        await navigator.share({title, url: share.href});
      } else {
        await navigator.clipboard.writeText(share.href);
        status.hidden = false;
        status.textContent = 'Enlace copiado.';
      }
    } catch (error) {
      if (error.name !== 'AbortError') location.assign(share.href);
    }
  });
}
