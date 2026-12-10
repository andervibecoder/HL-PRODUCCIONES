const leadAlerts = document.querySelector('[data-lead-alerts]');
const leadCount = leadAlerts.querySelector('[data-lead-count]');
const leadEnable = leadAlerts.querySelector('[data-lead-enable]');
const inboxUrl = leadAlerts.querySelector('a').href;
const baseTitle = document.title;
const canNotify = 'Notification' in window;
let lastNotice = 0;

if (canNotify && Notification.permission === 'default') {
  leadEnable.hidden = false;
  leadEnable.addEventListener('click', async () => {
    try {
      await Notification.requestPermission();
      leadEnable.hidden = Notification.permission !== 'default';
      await refreshLeads();
    } catch {
      leadEnable.hidden = true;
    }
  });
}

async function refreshLeads() {
  try {
    const response = await fetch(leadAlerts.dataset.url, {cache: 'no-store'});
    if (response.status === 401) {
      clearInterval(pollLeads);
      return;
    }
    if (!response.ok) return;
    const {count, latest} = await response.json();
    leadCount.textContent = count ? '(' + count + (count === 1 ? ' nueva)' : ' nuevas)') : '';
    document.title = count ? '(' + count + ') ' + baseTitle : baseTitle;
    if (latest > lastNotice && canNotify && Notification.permission === 'granted') {
      lastNotice = latest;
      const notice = new Notification('Nueva solicitud de cotización', {
        body: 'Abre Administración para ver los detalles.',
        tag: 'hl-solicitudes'
      });
      notice.onclick = () => {
        window.focus();
        location.assign(inboxUrl);
        notice.close();
      };
    }
  } catch {
    // A temporary network failure should not interrupt the editor.
  }
}

const pollLeads = setInterval(refreshLeads, 30000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refreshLeads();
});
refreshLeads();
