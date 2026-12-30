(function () {
  const forms = document.querySelectorAll('form.report-delete-form');
  if (!forms.length) return;

  forms.forEach(function (form) {
    form.addEventListener('submit', function (event) {
      const fileName = form.getAttribute('data-file-name') || 'this report';
      const ok = window.confirm('Delete report "' + fileName + '"? This action cannot be undone.');
      if (!ok) {
        event.preventDefault();
      }
    });
  });
})();
