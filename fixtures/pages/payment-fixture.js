/* Local payment-page preview only. Never read, persist or submit payment values. */
(() => {
  'use strict';
  const banner=document.createElement('div');
  banner.id='fixture-banner';
  banner.setAttribute('data-payment-handover','');
  banner.textContent='LOCAL PAYMENT PAGE PREVIEW — automation stopped; no booking or payment has been made.';
  banner.style.cssText='background:#203c59;color:white;padding:12px;font:16px Arial;position:relative;z-index:10000';
  document.body.prepend(banner);
  document.addEventListener('submit',event=>event.preventDefault(),true);
  for(const control of document.querySelectorAll('input[type="submit"],button[type="submit"]')) control.disabled=true;
})();
