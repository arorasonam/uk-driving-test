/* Local navigation adapter only. Production automation never injects this file. */
(() => {
  'use strict';
  const key='excelTestFlow', page=location.pathname.split('/').pop()||'start.html';
  const read=()=>JSON.parse(sessionStorage.getItem(key)||'{}');
  const save=state=>sessionStorage.setItem(key,JSON.stringify(state));
  const go=target=>{remember();location.href=target;};
  const requestedCentre=new URLSearchParams(location.search).get('centre');
  if(requestedCentre&&window.CAPTURED_CENTRES?.[requestedCentre]){
    const state=read();state.selectedCentre=window.CAPTURED_CENTRES[requestedCentre].name;state.selectedCentreCode=requestedCentre;save(state);
  }
  for(const link of document.querySelectorAll('a.test-centre-details-link')){
    const code=link.id.replace('centre-name-','');
    link.href=(code==='100'?'/available.html':'/unavailable.html')+'?centre='+encodeURIComponent(code);
  }
  function remember(){
    const state=read();
    for(const el of document.querySelectorAll('input,select,textarea')){
      if(!el.name||['hidden','submit','button'].includes(el.type))continue;
      if(el.type==='checkbox'){state[el.id]=el.checked;continue;}
      if(el.type==='radio'&&!el.checked)continue;
      state[el.name]=el.value;
    }
    save(state);
  }
  const banner=document.createElement('div');
  banner.id='fixture-banner';banner.textContent='LOCAL SAVED-PAGE TEST — no official access, booking or payment';
  banner.style.cssText='background:#203c59;color:white;padding:12px;font:16px Arial;position:relative;z-index:10000';
  document.body.prepend(banner);
  const demoBatches=[['121','482'],['1056','143'],['98','125'],['105','100']];
  const demoBatch=window.localShowMoreDemo&&(page==='centres-nearby.html'?1:
    page==='centres-more.html'?Number(new URLSearchParams(location.search).get('batch')):0);
  const batchCentres=demoBatches[demoBatch-1];
  if(batchCentres){
    for(const link of document.querySelectorAll('a.test-centre-details-link')){
      if(!batchCentres.includes(link.id.replace('centre-name-','')))link.closest('li')?.remove();
    }
    banner.textContent+=` | Centre list ${demoBatch} of ${demoBatches.length}`;
  }
  if(demoBatch===2&&window.localShowMorePause){
    const pause=document.createElement('dialog');
    pause.id='fixture-wifi-pause';
    pause.setAttribute('aria-labelledby','fixture-wifi-heading');
    pause.innerHTML=`<h2 id="fixture-wifi-heading">Paused for Wi-Fi switch</h2>
      <p role="status"></p>
      <button type="button" class="demo-action">Continue after Wi-Fi switch</button>`;
    const message=pause.querySelector('p');
    const button=pause.querySelector('button');
    pause.openWifiPause=(network,error)=>{
      delete pause.dataset.confirmed;
      pause.querySelector('h2').textContent=network?'Switching Wi-Fi…':'Paused for Wi-Fi switch';
      message.textContent=network?`Joining ${network}. The search will refresh and continue when macOS confirms the connection.`:
        `${error?error+' ':''}Switch Wi-Fi in your system menu. After it reconnects, continue.`;
      button.hidden=Boolean(network);
      button.disabled=false;
      if(!pause.open)pause.showModal();
      if(!button.hidden)button.focus();
    };
    pause.addEventListener('cancel',event=>{if(button.hidden)event.preventDefault();});
    button.addEventListener('click',()=>{
      button.disabled=true;
      pause.dataset.confirmed='true';
    });
    document.body.append(pause);
  }
  if(page==='centres-more.html'&&(!batchCentres||demoBatch===demoBatches.length)){
    document.getElementById('fetch-more-centres')?.remove();
  }
  if(page==='available.html'){
    // Captured markup contains multiple months. Restore only the month of the captured slot.
    const day=document.querySelector('.SlotPicker-day[id^="date-"]')?.id.replace('date-','');
    if(day)for(const row of document.querySelectorAll('.BookingCalendar-datesBody tr')){
      if(!row.querySelector(`a[data-date^="${day.slice(0,7)}"]`))row.remove();
    }
  }
  for(const el of document.querySelectorAll('#cookie-banner,#manage-cookies-message,.govuk-cookie-banner,.underlay-wrapper'))el.remove();
  const centreName=read().selectedCentre;
  if(page==='unavailable.html'){
    const heading=[...document.querySelectorAll('h1')].find(e=>e.textContent.includes('Test centre -'));
    if(heading&&centreName)heading.textContent='Test centre - '+centreName;
    const note=document.createElement('p');note.id='fixture-missing-calendar';
    note.textContent='No calendar was captured for this centre. This is a fixture limitation, not a live availability result.';
    document.querySelector('main,#main,.main')?.prepend(note);
  }
  if(page==='candidate.html'){
    const licence=document.querySelector('#candidate-details dd');if(licence)licence.textContent=read().driverLicenceNumber||'Local test';
    for(const field of document.querySelectorAll('#candidate-details-form input,#candidate-details-form select')){
      let parent=field.parentElement;
      while(parent&&parent.tagName!=='FORM'){
        if(parent.style.display==='none')parent.style.display='';
        parent.classList.remove('visuallyhidden');parent=parent.parentElement;
      }
    }
  }
  const required={
    'licence.html':['driving-licence'], 'preferred-date.html':['test-choice-calendar'],
    'candidate.html':['details-suffix','details-first-names','details-surname','details-address-1','details-town','details-postcode','details-email','details-confirm-email','details-contact-number'],
  };
  for(const id of required[page]||[])document.getElementById(id)?.setAttribute('required','');
  const date=document.getElementById('test-choice-calendar');if(date){date.maxLength=8;date.pattern='[0-9]{2}/[0-9]{2}/[0-9]{2}';}
  if(page==='licence.html'){
    const reveal=()=>{for(const el of document.querySelectorAll('#welsh-examiner,input[name="specialNeedTypes"]')){
      let parent=el.parentElement;while(parent&&parent.tagName!=='FORM'){parent.style.display='';parent.classList.remove('visuallyhidden');parent=parent.parentElement;}
    }};
    document.querySelector('#special-needs-add')?.addEventListener('change',reveal);
  }
  document.addEventListener('click',event=>{
    const a=event.target.closest('a');if(!a)return;
    event.preventDefault();
    if(page==='start.html'&&/Start now/i.test(a.textContent))return go('/type.html');
    if(a.id==='fetch-more-centres'){
      return go(batchCentres?`/centres-more.html?batch=${demoBatch+1}`:'/centres-more.html');
    }
    if(a.id==='change-test-centre')return go('/centres.html');
    if(a.classList.contains('BookingCalendar-dateLink')&&a.closest('td')?.classList.contains('BookingCalendar-date--bookable')){
      const selected=document.getElementById('date-'+a.dataset.date);
      if(selected){
        document.querySelector('.SlotPicker-timeSlots')?.classList.add('is-active');
        for(const item of document.querySelectorAll('.SlotPicker-day'))item.classList.toggle('is-active',item===selected);
      }
      return;
    }
    if(a.classList.contains('test-centre-details-link')){
      const state=read();state.selectedCentre=a.querySelector('h4')?.textContent.trim()||a.textContent.trim();state.selectedCentreCode=a.id.replace('centre-name-','');save(state);
      return go((state.selectedCentreCode==='100'?'/available.html':'/unavailable.html')+'?centre='+encodeURIComponent(state.selectedCentreCode));
    }
  },true);
  document.addEventListener('submit',event=>{
    event.preventDefault();event.stopImmediatePropagation();
    if(!event.target.checkValidity()){event.target.reportValidity();return;}
    if(page==='declaration.html'&&!document.querySelector('#candidate-declaration')?.checked)return;
    if(page==='candidate.html'){
      const a=document.querySelector('#details-email'),b=document.querySelector('#details-confirm-email');
      if(a.value!==b.value){b.setCustomValidity('Emails must match');b.reportValidity();return;}
    }
    remember();
    if(page==='available.html'){
      const slot=document.querySelector('input[name=slotTime]:checked');if(!slot)return;
      const dialog=document.createElement('div');dialog.setAttribute('role','dialog');
      dialog.style.cssText='position:fixed;inset:25%;background:white;border:3px solid #203c59;padding:24px;z-index:20000';
      dialog.innerHTML='<h1>Warning!</h1><p>Please complete your booking within 15 minutes.</p><button id="slot-warning-continue" type="button">Continue</button>';
      document.body.append(dialog);
      dialog.querySelector('button').onclick=()=>{const state=read();state.selectedSlot=slot.value;state.holdStarted=Date.now();save(state);go('/candidate.html');};
      return;
    }
    const next={'type.html':'/declaration.html','declaration.html':'/licence.html','licence.html':'/date-guidance.html','date-guidance.html':'/preferred-date.html','preferred-date.html':'/centres.html','candidate.html':'/payment.html'};
    if(page.startsWith('centres'))return go(/chelmsford/i.test(document.querySelector('#test-centres-input').value)?'/centres-chelmsford.html':'/centres-nearby.html');
    if(next[page])go(next[page]);
  },true);
  document.querySelector('#candidate-declaration')?.addEventListener('change',event=>{
    const submit=document.querySelector('#candidate-declaration-submit');if(submit){submit.disabled=!event.target.checked;submit.classList.toggle('cta-lookdisabled',!event.target.checked);}
  });
  document.addEventListener('change',event=>{
    if(event.target.matches('input[type=radio]'))for(const radio of document.querySelectorAll('input[type=radio]')){
      const label=radio.closest('label');if(label){label.classList.toggle('checked',radio.checked);label.classList.toggle('unchecked',!radio.checked);}
    }
    if(event.target.name==='slotTime'){
      const submit=document.getElementById('slot-chosen-submit');
      if(submit){submit.disabled=false;submit.classList.remove('button-lookdisabled','cta-lookdisabled');}
    }
    remember();
  });
})();
