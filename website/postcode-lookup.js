(() => {
 const form=document.querySelector('#booking-form')||document.querySelector('#quote-form');if(!form)return;
 const booking=form.id==='booking-form',cache=new Map();
 fetch('/api/forms-config',{cache:'no-store'}).then(r=>r.json()).then(config=>{
  if(!config.postcode)return;
  for(const field of ['pickup','destination']){
   const id=booking?'booking-'+field:field,input=document.getElementById(id);
   const box=document.createElement('div');box.className='property-options';box.hidden=true;
   const status=document.createElement('p');status.setAttribute('role','status');
   const label=document.createElement('label');label.textContent='Choose your house or flat';
   const select=document.createElement('select');select.id=field+'-property';label.htmlFor=select.id;
   const more=document.createElement('button');more.type='button';more.textContent='Show more addresses';more.hidden=true;
   box.append(status,label,select,more);input.after(box);
   let timer,version=0,last='',page=0;
   const value=()=>booking?input.value:(window.GAJourney?.addresses()[field]||input.value);
   async function lookup(postcode,append=false){
    const token=++version;const widget=document.getElementById(id+'-search');if(widget)widget.after(box);box.hidden=false;status.textContent='Looking up addresses…';more.disabled=true;
    if(!append){page=0;select.replaceChildren(new Option('Choose your house or flat',''));select.hidden=label.hidden=true;}
    const key=postcode+'/'+page;
    try{
     if(!cache.has(key))cache.set(key,fetch('/api/postcode?postcode='+encodeURIComponent(postcode)+'&page='+page,{cache:'no-store'}).then(async r=>{const data=await r.json();if(!r.ok)throw Error(data.error);return data;}).catch(e=>{cache.delete(key);throw e;}));
     const data=await cache.get(key);if(token!==version)return;
     data.addresses.forEach(a=>select.add(new Option(a,a)));select.hidden=label.hidden=false;more.hidden=!data.more;status.textContent='';last=postcode;if(!append)select.focus();
    }catch(e){if(token===version){status.textContent=e.message;more.hidden=true;}}
    finally{if(token===version)more.disabled=false;}
   }
   function changed(){clearTimeout(timer);const postcode=value().replace(/\s/g,'').toUpperCase();
    if(!/^[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}$/.test(postcode)){version++;box.hidden=true;last='';return;}
    if(postcode===last&&!box.hidden)return;
    version++;timer=setTimeout(()=>lookup(postcode),650);
   }
   input.addEventListener('input',changed);document.addEventListener('ga-address-change',changed);
   more.addEventListener('click',()=>{page++;lookup(last,true);});
   select.addEventListener('change',()=>{if(!select.value)return;const address=select.value;clearTimeout(timer);version++;box.hidden=true;last='';
    if(booking&&window.GABookingAddresses)window.GABookingAddresses.setAddress(id,address);
    else if(!booking&&window.GAJourney)window.GAJourney.setAddress(id,address);
    else{input.value=address;input.dispatchEvent(new Event('input',{bubbles:true}));}
   });
   form.addEventListener('reset',()=>{clearTimeout(timer);version++;last='';box.hidden=true;});
  }
 }).catch(()=>{});

 const heroInput=document.getElementById('hero-quick-pickup');
 if(heroInput){
  const wrap=document.createElement('div');
  wrap.style.position='relative';
  heroInput.parentNode.insertBefore(wrap,heroInput);
  wrap.append(heroInput);
  const drop=document.createElement('div');drop.className='hero-suggestions';drop.hidden=true;
  const pbox=document.createElement('div');pbox.className='property-options';pbox.hidden=true;
  const pstatus=document.createElement('p');pstatus.setAttribute('role','status');pstatus.style.cssText='margin:0 0 6px;font-size:12px;color:#475569';
  const plabel=document.createElement('label');plabel.textContent='Choose your house or flat';
  const pselect=document.createElement('select');pselect.id='hero-pickup-property';plabel.htmlFor=pselect.id;
  const pmore=document.createElement('button');pmore.type='button';pmore.textContent='Show more addresses';pmore.hidden=true;pmore.style.cssText='margin-top:6px;padding:6px 10px;font-size:12px;background:#f1f5f9;color:#171c1c;border:1px solid #cbd5e1;border-radius:4px;cursor:pointer';
  pbox.append(pstatus,plabel,pselect,pmore);
  wrap.append(drop);
  wrap.after(pbox);

  let pTimer,sTimer,pVer=0,sVer=0,lastPc='',page=0,postcodeReady=false;
  const pCache=new Map();
  fetch('/api/forms-config',{cache:'no-store'}).then(r=>r.json()).then(c=>{postcodeReady=Boolean(c&&c.postcode);}).catch(()=>{});

  async function lookupHeroPostcode(pc,append=false){
   if(!postcodeReady){lookupHeroSuggestions(pc);return;}
   const tok=++pVer;drop.hidden=true;pbox.hidden=false;pstatus.textContent='Looking up postcode addresses…';pmore.disabled=true;
   if(!append){page=0;pselect.replaceChildren(new Option('Choose your house or flat',''));pselect.hidden=plabel.hidden=true;}
   const key=pc+'/'+page;
   try{
    if(!pCache.has(key))pCache.set(key,fetch('/api/postcode?postcode='+encodeURIComponent(pc)+'&page='+page,{cache:'no-store'}).then(async r=>{const d=await r.json();if(!r.ok)throw Error(d.error||'No addresses found');return d;}).catch(e=>{pCache.delete(key);throw e;}));
    const data=await pCache.get(key);if(tok!==pVer)return;
    data.addresses.forEach(a=>pselect.add(new Option(a,a)));
    pselect.hidden=plabel.hidden=false;pmore.hidden=!data.more;pstatus.textContent='';lastPc=pc;
   }catch(e){if(tok===pVer){pbox.hidden=true;lookupHeroSuggestions(pc);}}
   finally{if(tok===pVer)pmore.disabled=false;}
  }

  async function lookupHeroSuggestions(q){
   const tok=++sVer;
   try{
    const r=await fetch('/api/suggestions?q='+encodeURIComponent(q),{cache:'no-store'});
    const d=await r.json();if(tok!==sVer)return;
    const items=(d&&d.suggestions)||[];
    drop.replaceChildren();
    if(!items.length){drop.hidden=true;return;}
    items.slice(0,8).forEach(item=>{
     const full=item.full_address||(item.subtitle?(item.subtitle.toLowerCase().includes((item.title||'').toLowerCase())?item.subtitle:item.title+', '+item.subtitle):(item.title||''));
     const btn=document.createElement('button');btn.type='button';btn.className='hero-suggestion-item';
     btn.textContent=item.title||full;
     if(item.subtitle){const sm=document.createElement('small');sm.textContent=item.subtitle;btn.append(sm);}
     btn.addEventListener('mousedown',ev=>{ev.preventDefault();heroInput.value=full;drop.hidden=true;pbox.hidden=true;});
     btn.addEventListener('click',()=>{heroInput.value=full;drop.hidden=true;pbox.hidden=true;});
     drop.append(btn);
    });
    drop.hidden=false;
   }catch(_){if(tok===sVer)drop.hidden=true;}
  }

  heroInput.addEventListener('input',()=>{
   clearTimeout(pTimer);clearTimeout(sTimer);
   const raw=heroInput.value.trim();
   const pc=raw.replace(/\s/g,'').toUpperCase();
   if(/^[A-Z]{1,2}\d[A-Z\d]?\d[A-Z]{2}$/.test(pc)){
    drop.hidden=true;
    if(pc===lastPc&&!pbox.hidden)return;
    pVer++;pTimer=setTimeout(()=>lookupHeroPostcode(pc),350);
    return;
   }
   pVer++;pbox.hidden=true;lastPc='';
   if(!raw){drop.hidden=true;return;}
   sTimer=setTimeout(()=>lookupHeroSuggestions(raw),160);
  });
  heroInput.addEventListener('focus',()=>{if(!heroInput.value.trim())lookupHeroSuggestions('');});
  document.addEventListener('click',e=>{if(!wrap.contains(e.target))drop.hidden=true;});
  pmore.addEventListener('click',()=>{page++;lookupHeroPostcode(lastPc,true);});
  pselect.addEventListener('change',()=>{if(!pselect.value)return;heroInput.value=pselect.value;pbox.hidden=true;lastPc='';});
 }
})();
