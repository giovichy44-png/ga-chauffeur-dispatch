/* Approved 2026 passenger tariffs,; additional charges may apply. */
const GA_RATES = {
  s: {oneway:340, hourly:85, day10:850, day12:960, airport165:165, airport305:305},
  v: {oneway:380, hourly:95, day10:900, day12:1080, airport165:175, airport305:315},
  r: {oneway:460, hourly:115, day10:1150, day12:1380, airport165:225, airport305:405}
};
function calculateTariff(vehicle, service, hours) {
  const rates = GA_RATES[vehicle];
  if (!rates || !Object.hasOwn(rates, service)) return null;
  if (service === 'hourly' && (!Number.isInteger(hours) || hours < 4 || hours > 72)) {
    throw new Error('Please choose 4 to 72 whole hours.');
  }
  const base = service === 'hourly' ? rates.hourly * hours : rates[service];
  return {base, vat:Math.round(base * 100 / 6)/100, total:base,
    included:service === 'day10' ? 80 : service === 'day12' ? 100 : service === 'hourly' ? hours * 10 : 40};
}
function detectAirportService(pickup,destination){
 const find=value=>{
  const text=String(value||'');
  if(/\b(heathrow|london city)\b.*\b(airport|terminal)\b|\b(LHR|LCY)\b/i.test(text))return 'airport165';
  if(/\b(gatwick|luton|farnborough|biggin hill|stansted)\b.*\b(airport|terminal)\b|\b(LGW|LTN|STN|FAB|BQH)\b/i.test(text))return 'airport305';
  if(/\bairport\b/i.test(text))return 'unlisted';
  return null;
 };
 const from=find(pickup),to=find(destination);
 if(from&&to)return {service:null,label:'Airport-to-airport transfer',bookingService:'Airport arrival'};
 const airport=from||to;
 return {service:airport==='unlisted'?null:airport||'oneway',label:airport?'Airport transfer':'Journey estimate',bookingService:from?'Airport arrival':to?'Airport departure':'Point-to-point transfer'};
}
function departureWaiting(vehicle, minutes) {
  if (!GA_RATES[vehicle] || !Number.isFinite(minutes) || minutes < 0) throw new Error('Invalid waiting time');
  return (minutes <= 15 ? 0 : Math.max(30, minutes - 15)) * GA_RATES[vehicle].hourly / 60;
}
if (typeof module !== 'undefined') module.exports = {calculateTariff, departureWaiting, detectAirportService};
if (typeof document !== 'undefined') (() => {
  const form = document.querySelector('#quote-form');
  if (!form) return;
  const service = document.querySelector('#quote-service');
  const hours = document.querySelector('#quote-hours');
  const result = document.querySelector('#quote-result');
  const money = n => new Intl.NumberFormat('en-GB',{style:'currency',currency:'GBP'}).format(n);
  result.tabIndex = -1;
  function addresses() {
    return window.GAJourney?.addresses() || {
      pickup:document.querySelector('#pickup').value.trim(),
      destination:document.querySelector('#destination').value.trim()
    };
  }
  let quoteRevision=0;
  async function render(focus=false) {
    const revision=++quoteRevision;
    const stops = addresses();
    const vehicle = form.querySelector('[name=vehicle]:checked').value;
    result.replaceChildren();
    const line = (text, tag='p') => { const el=document.createElement(tag); el.textContent=text; result.append(el); };
    if(!stops.pickup || !stops.destination){line('Enter your pickup and destination to see your estimate.');return;}
    const detected=detectAirportService(stops.pickup,stops.destination);service.value=detected.service||'';
    try{
      const config=await window.GAServerQuote.config;
      if(revision!==quoteRevision)return;
      if(config.server_quotes){
        line('Verifying journey price…');
        const spec=window.GAServerQuote.homeSpec(),q=await window.GAServerQuote.get(spec);
        if(revision!==quoteRevision)return;
        result.replaceChildren();line(q.service_label,'h3');line(money(q.total_fare),'h2');
        line('Journey: '+money(q.base_fare));
        if(q.base_to_base_miles && q.billable_hours && !/airport/i.test(q.service_label||'')){
          line(`Base-to-base (Hyde Park Corner): ${Number(q.base_to_base_miles).toFixed(1)} miles · ${Number(q.billable_hours).toFixed(2).replace(/\.00$/,'')} hrs (${Number(q.included_miles||0).toFixed(0)} miles included, £3/mile thereafter)`);
        }
        if(q.parking_fee)line('Airport parking: '+money(q.parking_fee));
        if(q.dropoff_fee)line('Airport parking: '+money(q.dropoff_fee));
        if(q.congestion_charge)line('London congestion-zone surcharge: '+money(q.congestion_charge));
        if(q.vat_amount)line('VAT (20%): '+money(q.vat_amount));
        const link=document.createElement('a');link.textContent='Book this journey';link.className='text-link';
        link.href='/book/?'+new URLSearchParams({pickup:spec.pickup,destination:spec.dropoff,vehicle:vehicle==='s'?'Mercedes-Benz S-Class':vehicle==='v'?'Mercedes-Benz V-Class':'Range Rover Autobiography Long Wheelbase'});result.append(link);
        void window.GAJourney?.route();return;
      }
    }catch(error){if(revision===quoteRevision){result.replaceChildren();line(window.GAServerQuote?.sanitizeError?window.GAServerQuote.sanitizeError(error.message):'We couldn\u2019t verify that route automatically right now. Please check your addresses or call +44 7886 622082.');}return;}
    let tariff;
    try { tariff=calculateTariff(vehicle,service.value,Number(hours.value)); }
    catch(error) { line(error.message); return; }
    if (stops.pickup && stops.destination) line(`${stops.pickup} → ${stops.destination}`);
    if (!tariff) {
      line('Personal quote required', 'h3');
      line('Please contact us for a price for this one-way journey. Our published tariffs cover hourly and daily services, and listed airports to or from Central London.');
      line('Contact us to confirm the price for this route.');
    } else {
      if(service.value !== 'oneway') line(service.value.startsWith('airport') ? 'Airport tariff' : 'Base estimate', 'h3');
      line(money(tariff.total)+(service.value==='oneway'?' plus VAT':''),'h2');
      if (service.value === 'airport165') line('Applies only between Central London and Heathrow or London City Airport. Other pickup or destination points require a personal quote.');
      if (service.value === 'airport305') line('Applies only between Central London and Gatwick, Luton, Farnborough, Biggin Hill or Stansted. Other pickup or destination points require a personal quote.');
      if (service.value === 'oneway') line('Four-hour minimum hire · 10 miles included per hour. Final journey fee will be calculated at the end of the journey.');
      if (tariff.included !== null) line(`${tariff.included} miles included.`);
      line('Excludes excess mileage, parking, drop-off, congestion and waiting charges. This is not the final payable total.');
    }
    const link=document.createElement('a');
    const params=new URLSearchParams();
    if(stops.pickup) params.set('pickup',stops.pickup);
    if(stops.destination) params.set('destination',stops.destination);
    params.set('vehicle',vehicle==='s'?'Mercedes-Benz S-Class':vehicle==='v'?'Mercedes-Benz V-Class':'Range Rover Autobiography Long Wheelbase');
    if(document.querySelector('#quote-date').value) params.set('date',document.querySelector('#quote-date').value);
    if(document.querySelector('#quote-time').value) params.set('time',document.querySelector('#quote-time').value);
    params.set('service',detected.bookingService);
    link.href='/book/?'+params.toString();link.className='text-link';
    link.textContent='Request a booking for this journey';result.append(link);
    if(focus) { result.focus({preventScroll:true}); result.scrollIntoView({behavior:'smooth',block:'nearest'}); }
  }
  function update() {
    document.querySelector('#hours-field').hidden = service.value !== 'hourly';
    hours.required = service.value === 'hourly';
    render();
  }
  let timer;form.addEventListener('input',()=>{quoteRevision++;clearTimeout(timer);timer=setTimeout(update,650);});
  form.addEventListener('change',update);
  form.addEventListener('invalid',()=>{result.textContent='Please enter both stops and check the highlighted field to continue.';},true);
  document.addEventListener('ga-address-change',update);
  form.addEventListener('submit',event=>{
    event.preventDefault();
    render(true);
    void window.GAJourney?.route();
  });
})();
