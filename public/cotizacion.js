const leadForm = document.querySelector('[data-lead-form]');

if (leadForm) {
  const channel = leadForm.elements.channel;
  const contactFields = leadForm.querySelectorAll('[data-channel]');

  function updateContactFields() {
    for (const field of contactFields) {
      const active = field.dataset.channel === channel.value;
      const input = field.querySelector('input');
      field.hidden = !active;
      input.disabled = !active;
      input.required = active;
    }
  }

  channel.addEventListener('change', updateContactFields);
  window.addEventListener('pageshow', updateContactFields);
  updateContactFields();
}
