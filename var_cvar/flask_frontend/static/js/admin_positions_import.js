(function () {
  const btn = document.getElementById('positions-format-help');
  const box = document.getElementById('positions-format-box');
  if (!btn || !box) return;

  btn.addEventListener('click', function () {
    box.style.display = box.style.display === 'none' ? 'block' : 'none';
  });
})();
