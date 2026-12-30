(function () {
  const typeSelect = document.getElementById('security_type');
  const currencySelect = document.getElementById('currency_id');
  if (!typeSelect || !currencySelect) return;

  function syncCurrencyField() {
    const isTypeZero = typeSelect.value === '0';
    currencySelect.disabled = !isTypeZero;
    if (!isTypeZero) {
      currencySelect.value = '';
    }
  }

  typeSelect.addEventListener('change', syncCurrencyField);
  syncCurrencyField();
})();
