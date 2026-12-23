/**
 * GA Chauffeur Services Limited - Multi-Step Instant Booking Engine
 * Elegant Light Luxury Design (Trouv Style) - 4-Step Streamlined Flow
 * Base Office: 1 Glebe Road, Stanmore, Greater London, HA7 4EJ
 * Direct 24/7 Desk: +44 7886 622082 | enquiries@gachauffeurs.co.uk
 */

(() => {
  const form = document.querySelector('#booking-form');
  if (!form) return;

  const stops = GAJourneyStops.mount(document.getElementById('web-stops'), () => {
    updateRouteAndMetrics();
    updatePricingAndReview();
  });
  GAJourneyStops.address(document.getElementById('booking-destination'), {suggestions:false});
  const status = document.querySelector('#booking-status');
  const submitBtn = document.querySelector('#booking-submit-btn');
  const reviewConfirmed = document.querySelector('#booking-review-confirmed');
  const query = new URLSearchParams(location.search);
  let serverQuotes=false, verifiedQuote=null, verifiedKey='', routeError='';

  const quoteNotice = document.createElement('aside');
  quoteNotice.className = 'booking-quote-notice';
  quoteNotice.hidden = true;
  const quoteReason = document.createElement('p');
  quoteReason.setAttribute('role', 'status');
  const quoteAction = document.createElement('button');
  quoteAction.type = 'button';
  quoteNotice.append(quoteReason, quoteAction);
  form.prepend(quoteNotice);

  function cleanQuoteMessage(message) {
    const raw = String(message || '').trim();
    if (!raw) return '';
    if (window.GAServerQuote?.sanitizeError) return window.GAServerQuote.sanitizeError(raw);
    if (/google|geocod|geofenc|request_denied|over_query|over_daily|invalid_request|unknown_error|permission_denied|http status|api key/i.test(raw)) {
      return 'We couldn\u2019t verify that route automatically right now. Please check your addresses or call +44 7886 622082.';
    }
    return raw;
  }

  function showQuoteProblem(message) {
    const clean = cleanQuoteMessage(message);
    routeError = clean;
    quoteNotice.hidden = !clean;
    quoteReason.textContent = clean;
    if (!clean) return;
    const stop = clean.match(/^Stop ([0-9]+):/i);
    const target = /^Collection point:/i.test(clean) ? '#booking-pickup'
      : /^Destination:/i.test(clean) ? '#booking-destination'
      : /hours|duration/i.test(clean) ? '#booking-duration select'
      : null;
    const editable = Boolean(stop || target || /address|choose|no driving route|complete road route/i.test(clean));
    quoteAction.textContent = editable ? 'Edit journey details' : 'Retry quote';
    quoteAction.onclick = async () => {
      if (!editable) {
        try {
          const config = await window.GAServerQuote.config;
          serverQuotes = Boolean(config.server_quotes);
          return updateRouteAndMetrics();
        } catch(error) { showQuoteProblem(error.message); return; }
      }
      setStep(1);
      const field = stop ? document.querySelectorAll('#web-stops input')[Number(stop[1]) - 1]
        : form.querySelector(target || '#booking-pickup');
      field?.focus();
    };
  }

  // Approved Corporate Client Account Emails (No Credit Card Required — Billed by Invoice)
  const CORPORATE_EMAILS = new Set([
    'makiko.thomas@suntory.com',
    'garaqishvili@gmail.com'
  ]);
  let serverCorporateVerified = false;

  function getEnteredEmail() {
    return (form.elements.email?.value || '').trim().toLowerCase();
  }

  function isCorporateAccount() {
    const em = getEnteredEmail();
    return Boolean(em && (CORPORATE_EMAILS.has(em) || serverCorporateVerified));
  }

  function updateCorporateUI() {
    const corp = isCorporateAccount();
    const deferred = quoteSpec().service === 'Open hours chauffeur service';
    const em = getEnteredEmail();
    const badge = document.querySelector('#corporate-account-badge');
    const cardFieldset = document.querySelector('#booking-card-fieldset');
    const corpBox = document.querySelector('#booking-corporate-box');
    const corpEmailSpan = document.querySelector('#corporate-email-display');
    const cardholderInput = document.querySelector('#booking-cardholder');
    const totalLabel = document.querySelector('#review-total-label');

    if (badge) badge.style.display = corp ? 'block' : 'none';
    if (cardFieldset) cardFieldset.style.display = corp || deferred ? 'none' : 'block';
    if (corpBox) corpBox.style.display = corp ? 'block' : 'none';
    if (corpEmailSpan) corpEmailSpan.textContent = em;
    if (cardholderInput) cardholderInput.required = !corp && !deferred;
    if (totalLabel) totalLabel.textContent = deferred ? 'Billing' : corp ? 'Total Corporate Invoice:' : 'Total Pre-Authorised Hold:';
  }
  function quoteSpec() {
    const service = form.elements.serviceType.value;
    const hourly = service === 'Hourly chauffeur service';
    const pickup = getAddressVal('booking-pickup');
    const dropoff = getAddressVal('booking-destination') || (hourly ? 'As directed' : '');
    const select = form.elements.hours;
    const durationBox = document.querySelector('#booking-duration');
    if (durationBox) durationBox.hidden = !hourly;
    if (select && hourly && (!select.value || select.value === '2' || select.value === '3')) {
      select.value = '4';
    }
    const duration = hourly && select ? (select.value || '4') : '0';
    return {pickup, dropoff, vehicle: form.elements.vehicle.value || 'Mercedes-Benz S-Class',
      service: duration === 'open' ? 'Open hours chauffeur service' : service,
      hours: duration === 'open' ? '0' : duration, stops: JSON.stringify(stops.values())};
  }
  function currentQuote(){return verifiedQuote && verifiedKey===window.GAServerQuote.key(quoteSpec()) && verifiedQuote.expires>Date.now()/1000+10 ? verifiedQuote:null;}
  window.GAServerQuote?.config.then(config=>{serverQuotes=Boolean(config.server_quotes);if(serverQuotes)updateRouteAndMetrics();}).catch(error=>showQuoteProblem(error.message));


  // 4 Streamlined Steps
  let currentStep = 1;
  let editingFromStep4 = false;
  const totalSteps = 4;
  const stepPanels = document.querySelectorAll('.booking-step-panel');
  const stepIndicators = document.querySelectorAll('.step-indicator');
  const whatsappLinks = document.querySelectorAll('.ga-whatsapp-trigger');

  function syncReturnReviewBanner() {
    const banner = document.getElementById('ga-return-review-banner');
    if (banner) banner.style.display = (editingFromStep4 && currentStep < 4) ? 'flex' : 'none';
  }

  function setStep(step) {
    if (step < 1 || step > totalSteps) return;
    currentStep = step;
    if (step === 4) editingFromStep4 = false;
    syncReturnReviewBanner();
    if (reviewConfirmed) {
      reviewConfirmed.checked = false;
      reviewConfirmed.required = step === totalSteps;
    }

    stepPanels.forEach(panel => {
      const panelStep = parseInt(panel.dataset.step, 10);
      panel.style.display = panelStep === step ? 'block' : 'none';
    });

    stepIndicators.forEach(ind => {
      const indStep = parseInt(ind.dataset.step, 10);
      if (indStep === step) {
        ind.classList.add('active');
        ind.style.borderColor = '#c9b894';
        ind.style.background = '#ffffff';
        ind.style.boxShadow = '0 2px 8px rgba(201,184,148,0.2)';
        const num = ind.querySelector('.step-num');
        if (num) { num.style.background = '#c9b894'; num.style.color = '#171c1c'; }
        const label = ind.querySelector('.step-label');
        if (label) label.style.color = '#171c1c';
      } else if (indStep < step) {
        ind.classList.add('completed');
        ind.classList.remove('active');
        ind.style.borderColor = '#34d399';
        ind.style.background = '#f9fbf9';
        ind.style.boxShadow = 'none';
        const num = ind.querySelector('.step-num');
        if (num) { num.style.background = '#34d399'; num.style.color = '#ffffff'; }
        const label = ind.querySelector('.step-label');
        if (label) label.style.color = '#065f46';
      } else {
        ind.classList.remove('active', 'completed');
        ind.style.borderColor = '#e2e8f0';
        ind.style.background = '#f8fafc';
        ind.style.boxShadow = 'none';
        const num = ind.querySelector('.step-num');
        if (num) { num.style.background = '#e2e8f0'; num.style.color = '#64748b'; }
        const label = ind.querySelector('.step-label');
        if (label) label.style.color = '#64748b';
      }
    });

    // Smooth scroll to top of booking container
    const widgetTop = document.querySelector('#ga-chauffeur-booking-widget');
    if (widgetTop) widgetTop.scrollIntoView({ behavior: 'smooth', block: 'start' });

    if (step === 1) {
      setTimeout(() => triggerMapResize(), 150);
    }
    updatePricingAndReview();
    updateWhatsAppLinks();
    updateConditionalFlightDisplay();
  }

  // Allow clicking on completed or visited steps
  stepIndicators.forEach(ind => {
    ind.style.cursor = 'pointer';
    ind.addEventListener('click', () => {
      const targetStep = parseInt(ind.dataset.step, 10);
      if (targetStep < currentStep || validateCurrentStep(currentStep)) {
        if (currentStep === 4 && targetStep < 4) editingFromStep4 = true;
        setStep(targetStep);
      }
    });
  });

  window.jumpFromStep4ToStep = function(targetStep) {
    editingFromStep4 = true;
    ['route', 'vehicle', 'datetime', 'passenger'].forEach(k => {
      const el = document.getElementById('step4-edit-' + k);
      if (el) el.hidden = true;
    });
    setStep(targetStep);
  };

  window.returnToStep4Review = function() {
    editingFromStep4 = false;
    setStep(4);
  };

  window.toggleStep4QuickEdit = function(section) {
    const panel = document.getElementById('step4-edit-' + section);
    if (!panel) return;
    const willOpen = panel.hidden;
    ['route', 'vehicle', 'datetime', 'passenger'].forEach(k => {
      const el = document.getElementById('step4-edit-' + k);
      if (el) el.hidden = true;
    });
    if (!willOpen) return;
    if (section === 'route') {
      const pu = document.getElementById('s4-pickup');
      const dr = document.getElementById('s4-dropoff');
      if (pu) pu.value = document.getElementById('booking-pickup')?.value || '';
      if (dr) dr.value = document.getElementById('booking-destination')?.value || '';
    } else if (section === 'vehicle') {
      const sv = document.getElementById('s4-vehicle');
      if (sv && form.elements.vehicle) sv.value = form.elements.vehicle.value;
    } else if (section === 'datetime') {
      const sd = document.getElementById('s4-date');
      const st = document.getElementById('s4-time');
      if (sd && dateInput) sd.value = dateInput.value;
      if (st && timeInput) st.value = timeInput.value;
    } else if (section === 'passenger') {
      const nm = document.getElementById('s4-name');
      const ph = document.getElementById('s4-phone');
      const em = document.getElementById('s4-email');
      const fl = document.getElementById('s4-flight');
      const nt = document.getElementById('s4-notes');
      if (nm) nm.value = form.elements.name?.value || '';
      if (ph) ph.value = form.elements.phone?.value || '';
      if (em) em.value = form.elements.email?.value || '';
      if (fl) fl.value = form.querySelector('#booking-flight')?.value || '';
      if (nt) nt.value = form.elements.requests?.value || '';
    }
    panel.hidden = false;
  };

  window.saveStep4QuickEdit = function(section) {
    const panel = document.getElementById('step4-edit-' + section);
    if (section === 'route') {
      const newPu = (document.getElementById('s4-pickup')?.value || '').trim();
      const newDo = (document.getElementById('s4-dropoff')?.value || '').trim();
      const puInput = document.getElementById('booking-pickup');
      const doInput = document.getElementById('booking-destination');
      if (newPu && puInput) {
        puInput.value = newPu;
        delete puInput.dataset.lat; delete puInput.dataset.lng;
      }
      if (newDo && doInput) {
        doInput.value = newDo;
        delete doInput.dataset.lat; delete doInput.dataset.lng;
      }
      detectAutoService();
      updateRouteAndMetrics();
    } else if (section === 'vehicle') {
      const sv = document.getElementById('s4-vehicle')?.value;
      if (sv) selectVehicle(sv);
    } else if (section === 'datetime') {
      const sd = document.getElementById('s4-date')?.value;
      const st = document.getElementById('s4-time')?.value;
      if (sd && dateInput) dateInput.value = sd;
      if (st && timeInput) timeInput.value = st;
      syncDateTime();
    } else if (section === 'passenger') {
      if (form.elements.name) form.elements.name.value = (document.getElementById('s4-name')?.value || '').trim();
      if (form.elements.phone) form.elements.phone.value = (document.getElementById('s4-phone')?.value || '').trim();
      if (form.elements.email) {
        form.elements.email.value = (document.getElementById('s4-email')?.value || '').trim();
        form.elements.email.dispatchEvent(new Event('input', { bubbles: true }));
      }
      const flEl = form.querySelector('#booking-flight');
      if (flEl) flEl.value = (document.getElementById('s4-flight')?.value || '').trim();
      if (form.elements.requests) form.elements.requests.value = (document.getElementById('s4-notes')?.value || '').trim();
      updatePricingAndReview();
      updateWhatsAppLinks();
    }
    if (panel) panel.hidden = true;
  };

  function getAddressVal(id) {
    const input = document.getElementById(id);
    const value = (input ? input.value : '').trim();
    return window.GABookingAddresses?.canonical(value) ?? value;
  }

  // Pre-fill from URL query
  for (const key of ['pickup', 'destination', 'vehicle']) {
    if (query.has(key) && form.elements[key]) form.elements[key].value = query.get(key).slice(0, 300);
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(query.get('date') || '') && /^\d{2}:\d{2}$/.test(query.get('time') || '')) {
    if (form.elements.datetime) form.elements.datetime.value = query.get('date') + 'T' + query.get('time');
  }
  if (query.has('service') && form.elements.serviceType && [...form.elements.serviceType.options].some(o => o.value === query.get('service'))) {
    form.elements.serviceType.value = query.get('service');
  }

  // Date and Time Syncing
  const dateInput = document.querySelector('#booking-date');
  const timeInput = document.querySelector('#booking-time');
  const datetimeHidden = form.elements.datetime;

  const syncDateTime = () => {
    if (dateInput && timeInput && datetimeHidden) {
      if (dateInput.value && timeInput.value) {
        datetimeHidden.value = `${dateInput.value}T${timeInput.value}`;
      }
    }
    updateWhatsAppLinks();
    updatePricingAndReview();
  };

  if (dateInput && timeInput) {
    const tomorrow = new Date();
    tomorrow.setDate(tomorrow.getDate() + 1);
    const yyyy = tomorrow.getFullYear();
    const mm = String(tomorrow.getMonth() + 1).padStart(2, '0');
    const dd = String(tomorrow.getDate()).padStart(2, '0');
    if (!dateInput.value) dateInput.value = `${yyyy}-${mm}-${dd}`;
    if (!timeInput.value) timeInput.value = '10:00';
    dateInput.addEventListener('change', syncDateTime);
    timeInput.addEventListener('change', syncDateTime);
  }

  // Auto-Detected Service & Optional Hourly / Private Jet Toggles
  const chips = document.querySelectorAll('.ga-service-chip');
  const flightGroup = document.querySelector('#booking-flight-group');
  const hourlyToggle = document.getElementById('booking-hourly-toggle');
  const autoServiceNote = document.getElementById('booking-auto-service-note');
  const privateJetToggle = document.getElementById('booking-private-jet-toggle');

  const aviationPanel = document.getElementById('private-aviation-locations');
  const aviationSelect = document.getElementById('private-aviation-location');
  let aviationLocationsLoaded = false;
  let privateJetManuallyOpened = false;
  const privateAviationLocation = /\b(?:harrods aviation|signature (?:aviation|flight support)|netjets|flexjet|universal aviation|inflite|jetex|jet cent(?:re|er)|oxfordjet|farnborough airport|biggin hill|(?:raf )?northolt|denham (?:aerodrome|airfield)|blackbushe airport|elstree aerodrome|fairoaks airport|wycombe air park)\b/i;

  async function loadAviationLocations() {
    if (!aviationSelect || aviationLocationsLoaded) return;
    aviationLocationsLoaded = true;
    try {
      const response = await fetch('/private-aviation.json?v=2');
      if (!response.ok) throw Error('Locations unavailable');
      const airports = await response.json();
      for (const [airport, locations] of Object.entries(airports)) {
        const group = document.createElement('optgroup');
        group.label = airport;
        for (const location of locations) {
          const label = location.label || location;
          group.append(new Option(label, location.address || label));
        }
        aviationSelect.append(group);
      }
    } catch {
      aviationLocationsLoaded = false;
      aviationSelect.options[0].text = 'Enter the pickup address above';
    }
  }

  aviationSelect?.addEventListener('change', () => {
    if (aviationSelect.value) window.GABookingAddresses.setAddress('booking-pickup', aviationSelect.value);
  });
  form.elements.pickup?.addEventListener('input', () => {
    if (aviationSelect) aviationSelect.value = '';
  });

  if (privateJetToggle && aviationPanel) {
    privateJetToggle.addEventListener('click', () => {
      privateJetManuallyOpened = aviationPanel.hidden;
      aviationPanel.hidden = !privateJetManuallyOpened;
      privateJetToggle.textContent = privateJetManuallyOpened ? 'Hide private jet terminals ▴' : 'Private jet terminal? ▾';
      if (privateJetManuallyOpened) loadAviationLocations();
    });
  }

  function detectAutoService() {
    if (!form.elements.serviceType) return 'Point-to-point transfer';
    const pVal = getAddressVal('booking-pickup');
    const dVal = getAddressVal('booking-destination');
    const combined = `${pVal} ${dVal}`.trim();
    let detected = 'Point-to-point transfer';
    let noteText = 'Service type is detected automatically from your route';

    if (hourlyToggle?.checked) {
      detected = 'Hourly chauffeur service';
      noteText = '⏱️ Hourly chauffeur service · 10 miles/hr included';
    } else if (privateAviationLocation.test(combined)) {
      detected = 'Private aviation';
      noteText = '🛩️ Private aviation transfer detected';
    } else if (isAirportLocation(pVal)) {
      detected = 'Airport arrival';
      noteText = '✈️ Airport arrival detected · Meet & Greet included';
    } else if (isAirportLocation(dVal)) {
      detected = 'Airport departure';
      noteText = '✈️ Airport departure detected';
    } else if (pVal || dVal) {
      detected = 'Point-to-point transfer';
      noteText = '📍 Direct point-to-point transfer';
    }

    form.elements.serviceType.value = detected;
    if (autoServiceNote) autoServiceNote.textContent = noteText;
    return detected;
  }

  const onServiceChange = (skipDetect = false) => {
    const s = skipDetect ? form.elements.serviceType.value : detectAutoService();
    const isHourly = s === 'Hourly chauffeur service';
    if (hourlyToggle && hourlyToggle.checked !== isHourly && skipDetect) {
      hourlyToggle.checked = isHourly;
    }
    if (aviationPanel) {
      aviationPanel.hidden = !(s === 'Private aviation' || privateJetManuallyOpened);
    }
    if (s === 'Private aviation') loadAviationLocations();

    chips.forEach(chip => {
      const match = chip.dataset.service === s || (s.startsWith('Airport') && chip.dataset.service === 'Airport arrival');
      if (match) {
        chip.classList.add('active');
        chip.style.background = '#17201b';
        chip.style.borderColor = '#17201b';
        chip.style.color = '#ffffff';
      } else {
        chip.classList.remove('active');
        chip.style.background = '#ffffff';
        chip.style.borderColor = '#cbd5e1';
        chip.style.color = '#475569';
      }
    });

    if (isHourly) {
      form.elements.destination.required = false;
      form.elements.destination.placeholder = 'As directed (or enter first destination)';
    } else {
      form.elements.destination.required = true;
      form.elements.destination.placeholder = 'Enter destination address, postcode, or airport';
    }

    const durationBox = document.querySelector('#booking-duration');
    if (durationBox) durationBox.hidden = !isHourly;

    updateConditionalFlightDisplay();
    updateRouteAndMetrics();
    updatePricingAndReview();
    updateWhatsAppLinks();
  };

  if (hourlyToggle) {
    hourlyToggle.addEventListener('change', () => onServiceChange(false));
  }

  chips.forEach(chip => {
    chip.addEventListener('click', () => {
      form.elements.serviceType.value = chip.dataset.service;
      onServiceChange(true);
    });
  });

  if (form.elements.serviceType) {
    form.elements.serviceType.addEventListener('change', () => onServiceChange(true));
  }

  // Vehicle Selection in Step 2
  const vehicleCards = document.querySelectorAll('.ga-vehicle-card');
  const vehicleInput = form.elements.vehicle;

  const selectVehicle = (name) => {
    if (vehicleInput) vehicleInput.value = name;
    vehicleCards.forEach(card => {
      const isSel = card.dataset.vehicle === name;
      card.classList.toggle('selected', isSel);
      card.style.borderColor = isSel ? '#c9b894' : '#e2e8f0';
      card.style.background = isSel ? '#faf8f3' : '#ffffff';
      card.style.boxShadow = isSel ? '0 8px 24px rgba(201,184,148,0.2)' : 'none';
      const checkBadge = card.querySelector('.vehicle-select-badge');
      if (checkBadge) {
        checkBadge.textContent = isSel ? '✓ Selected' : 'Select Vehicle';
        checkBadge.style.background = isSel ? '#c9b894' : '#f1f5f9';
        checkBadge.style.color = isSel ? '#171c1c' : '#475569';
      }
    });
    checkCapacity();
    if(serverQuotes)updateRouteAndMetrics();
    updatePricingAndReview();
    updateWhatsAppLinks();
  };

  vehicleCards.forEach(card => {
    card.addEventListener('click', () => {
      selectVehicle(card.dataset.vehicle);
    });
  });

  // Coordinates Database for Key UK Hubs & London Postcodes
  const LOCATION_COORDS = {
    'lhr': { lat: 51.4700, lng: -0.4543 },
    'heathrow': { lat: 51.4700, lng: -0.4543 },
    't5': { lat: 51.4700, lng: -0.4840 },
    'terminal 5': { lat: 51.4700, lng: -0.4840 },
    't2': { lat: 51.4696, lng: -0.4506 },
    't3': { lat: 51.4716, lng: -0.4578 },
    't4': { lat: 51.4585, lng: -0.4452 },
    'lgw': { lat: 51.1537, lng: -0.1821 },
    'gatwick': { lat: 51.1537, lng: -0.1821 },
    'lcy': { lat: 51.5048, lng: 0.0495 },
    'london city': { lat: 51.5048, lng: 0.0495 },
    'fab': { lat: 51.2758, lng: -0.7763 },
    'farnborough': { lat: 51.2758, lng: -0.7763 },
    'bqh': { lat: 51.3308, lng: 0.0325 },
    'biggin hill': { lat: 51.3308, lng: 0.0325 },
    'ltn': { lat: 51.8763, lng: -0.3717 },
    'luton': { lat: 51.8763, lng: -0.3717 },
    'stn': { lat: 51.8860, lng: 0.2389 },
    'stansted': { lat: 51.8860, lng: 0.2389 },
    'northolt': { lat: 51.5531, lng: -0.4181 },
    'battersea': { lat: 51.4700, lng: -0.1786 },
    'mayfair': { lat: 51.5090, lng: -0.1470 },
    'westminster': { lat: 51.4995, lng: -0.1333 },
    'knightsbridge': { lat: 51.5015, lng: -0.1610 },
    'canary wharf': { lat: 51.5054, lng: -0.0235 },
    'city of london': { lat: 51.5123, lng: -0.0918 },
    'stanmore': { lat: 51.6167, lng: -0.3167 },
    'glebe road': { lat: 51.6167, lng: -0.3167 },
    'ha7 4ej': { lat: 51.6167, lng: -0.3167 }
  };

  function guessCoordinates(text) {
    if (!text) return null;
    const lower = text.toLowerCase();
    for (const [key, coords] of Object.entries(LOCATION_COORDS)) {
      if (lower.includes(key)) return coords;
    }
    if (/w1|sw1|wc1|ec1|se1|nw1|london/i.test(text)) {
      return { lat: 51.5074, lng: -0.1278 };
    }
    return null;
  }

  function calculateGeoDistance(lat1, lon1, lat2, lon2) {
    const R = 3958.8; // Earth radius in miles
    const dLat = (lat2 - lat1) * Math.PI / 180;
    const dLon = (lon2 - lon1) * Math.PI / 180;
    const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
              Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
              Math.sin(dLon / 2) * Math.sin(dLon / 2);
    const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
    return Math.round((R * c * 1.35) * 10) / 10;
  }

  let journeyDistanceMiles = 17.0;
  let journeyDurationMinutes = 45;

  const isAirportLocation = text => /\b(airport|lhr|heathrow|t5|t2|t3|t4|terminal|lgw|gatwick|lcy|london city|stn|stansted|ltn|luton|fab|farnborough|bqh|biggin|northolt|aviation|fbo)\b/i.test(text || '');
  const isHeathrowOrAirportDropoff = text => /\b(airport|lhr|heathrow|t5|t2|t3|t4|terminal|lgw|gatwick|lcy|stn|ltn|fab|bqh)\b/i.test(text || '');
  const isCongestionLocation = text => /\b(ec1|ec2|ec3|ec4|wc1|wc2|w1|sw1|se1|nw1|mayfair|soho|westminster|covent garden|fitzrovia|marylebone|city of london|bank|st paul|st james|belgravia|knightsbridge|victoria|waterloo|southwark|london bridge)\b/i.test(text || '');

  // Conditional Flight Number Field (pops out ONLY if airport is detected in pickup or dropoff or service category)
  function updateConditionalFlightDisplay() {
    if (!flightGroup) return;
    const pVal = getAddressVal('booking-pickup');
    const dVal = getAddressVal('booking-destination');
    const sType = form.elements.serviceType?.value || '';
    const needsFlight = isAirportLocation(pVal) || isAirportLocation(dVal) || sType.startsWith('Airport') || sType === 'Private aviation';

    flightGroup.style.display = needsFlight ? 'block' : 'none';
  }

  // Google Maps in Hybrid / Satellite Mode with Live Traffic Layer & Start/End Pins
  let gMap = null;
  let trafficLayer = null;
  let pickupMarker = null;
  let dropoffMarker = null;
  let stopMarkers = [];
  let routeLines = [];

  function drawBookingRoute(path) {
    const shared = {map: gMap, path, strokeOpacity: 1, clickable: false};
    routeLines = [
      new google.maps.Polyline({...shared, strokeColor: '#ffffff', strokeWeight: 10, zIndex: 100}),
      new google.maps.Polyline({...shared, strokeColor: '#1768ff', strokeWeight: 6, zIndex: 101})
    ];
  }

  let routeRequestId = 0;
  let leafletMap = null;

  function initGoogleMap() {
    const mapEl = document.querySelector('#booking-map');
    if (!mapEl || gMap || leafletMap) return;

    window.gm_authFailure = () => {
      console.warn('Google Maps auth failure, switching to satellite fallback');
      gMap = null;
      mapEl.innerHTML = '';
      initLeafletFallback(mapEl);
    };

    if (window.google && window.google.maps) {
      try {
        gMap = new google.maps.Map(mapEl, {
          center: { lat: 51.5074, lng: -0.1278 }, // Central London
          zoom: 11,
          minZoom: 5,
          maxZoom: 19,
          restriction: {
            latLngBounds: { north: 61.0, south: 49.5, west: -8.6, east: 2.5 },
            strictBounds: false
          },
          mapTypeId: google.maps.MapTypeId.ROADMAP, // Live road map showing green free-flowing roads & live traffic
          mapTypeControl: true,
          mapTypeControlOptions: {
            style: google.maps.MapTypeControlStyle.DROPDOWN_MENU,
            mapTypeIds: [google.maps.MapTypeId.ROADMAP, google.maps.MapTypeId.HYBRID, google.maps.MapTypeId.SATELLITE]
          },
          streetViewControl: false,
          fullscreenControl: true,
          zoomControl: true
        });

        // Add real-time live traffic overlay
        trafficLayer = new google.maps.TrafficLayer();
        trafficLayer.setMap(gMap);

        updateRouteAndMetrics();
        return;
      } catch (err) {
        console.warn('Google Maps setup failed, loading Leaflet fallback:', err);
      }
    }

    initLeafletFallback(mapEl);
  }

  function initLeafletFallback(mapEl) {
    if (leafletMap || !mapEl) return;
    mapEl.innerHTML = '';
    const setupL = () => {
      try {
        leafletMap = L.map(mapEl, { attributionControl: false }).setView([51.5074, -0.1278], 11);
        L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', { maxZoom: 19 }).addTo(leafletMap);
        L.tileLayer('https://{s}.basemaps.cartocdn.com/light_only_labels/{z}/{x}/{y}{r}.png', { maxZoom: 19 }).addTo(leafletMap);
        updateRouteAndMetrics();
      } catch (e) {
        console.warn('Leaflet map error:', e);
      }
    };

    if (!window.L) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css';
      document.head.appendChild(link);

      const script = document.createElement('script');
      script.src = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
      script.onload = setupL;
      document.head.appendChild(script);
    } else {
      setupL();
    }
  }

  function triggerMapResize() {
    if (gMap && window.google && window.google.maps) {
      google.maps.event.trigger(gMap, 'resize');
    }
    if (leafletMap) {
      leafletMap.invalidateSize();
    }
  }

  window.onGoogleMapsReady = initGoogleMap;

  // Custom Markers for Satellite Hybrid Map
  function getPinIcon(label, color, bg) {
    const svg = `
      <svg xmlns="http://www.w3.org/2000/svg" width="34" height="44" viewBox="0 0 34 44">
        <path d="M17 0C7.6 0 0 7.6 0 17c0 12.5 17 27 17 27s17-14.5 17-27C34 7.6 26.4 0 17 0z" fill="${bg}" stroke="#ffffff" stroke-width="2"/>
        <circle cx="17" cy="17" r="8" fill="#ffffff"/>
        <text x="17" y="21" font-family="Arial,sans-serif" font-size="11" font-weight="bold" fill="${color}" text-anchor="middle">${label}</text>
      </svg>
    `;
    return {
      url: 'data:image/svg+xml;charset=UTF-8,' + encodeURIComponent(svg),
      scaledSize: new google.maps.Size(34, 44),
      anchor: new google.maps.Point(17, 44)
    };
  }

  function isValidUkCoord(lat, lng) {
    return typeof lat === 'number' && typeof lng === 'number' &&
           Number.isFinite(lat) && Number.isFinite(lng) &&
           lat >= 49.5 && lat <= 61.0 && lng >= -8.6 && lng <= 2.5;
  }

  function updatePins(pCoords, dCoords, bounds, stopLocations = [], stopAddresses = []) {
    if (!gMap || !window.google || !window.google.maps) return;

    stopMarkers.forEach(m => m.setMap(null));
    stopMarkers = [];

    const pLat = typeof pCoords?.lat === 'function' ? pCoords.lat() : Number(pCoords?.lat);
    const pLng = typeof pCoords?.lng === 'function' ? pCoords.lng() : Number(pCoords?.lng);
    if (isValidUkCoord(pLat, pLng)) {
      const posA = new google.maps.LatLng(pLat, pLng);
      if (!pickupMarker) {
        pickupMarker = new google.maps.Marker({
          position: posA,
          map: gMap,
          title: 'A · Pickup Location',
          icon: getPinIcon('A', '#059669', '#10b981')
        });
      } else {
        pickupMarker.setPosition(posA);
        pickupMarker.setMap(gMap);
      }
      if (bounds) bounds.extend(posA);
    } else if (pickupMarker) {
      pickupMarker.setMap(null);
    }

    (Array.isArray(stopLocations) ? stopLocations : []).forEach((sCoords, idx) => {
      const sLat = typeof sCoords?.lat === 'function' ? sCoords.lat() : Number(sCoords?.lat);
      const sLng = typeof sCoords?.lng === 'function' ? sCoords.lng() : Number(sCoords?.lng);
      if (isValidUkCoord(sLat, sLng)) {
        const posS = new google.maps.LatLng(sLat, sLng);
        const stopLabel = `Stop ${idx + 1}${stopAddresses[idx] ? ': ' + stopAddresses[idx] : ''}`;
        const sm = new google.maps.Marker({
          position: posS,
          map: gMap,
          title: stopLabel,
          icon: getPinIcon(String(idx + 1), '#b45309', '#f59e0b')
        });
        stopMarkers.push(sm);
        if (bounds) bounds.extend(posS);
      }
    });

    const dLat = typeof dCoords?.lat === 'function' ? dCoords.lat() : Number(dCoords?.lat);
    const dLng = typeof dCoords?.lng === 'function' ? dCoords.lng() : Number(dCoords?.lng);
    if (isValidUkCoord(dLat, dLng)) {
      const posB = new google.maps.LatLng(dLat, dLng);
      if (!dropoffMarker) {
        dropoffMarker = new google.maps.Marker({
          position: posB,
          map: gMap,
          title: 'B · Drop-off Destination',
          icon: getPinIcon('B', '#1d4ed8', '#2563eb')
        });
      } else {
        dropoffMarker.setPosition(posB);
        dropoffMarker.setMap(gMap);
      }
      if (bounds) bounds.extend(posB);
    } else if (dropoffMarker) {
      dropoffMarker.setMap(null);
    }
  }

  async function updateRouteAndMetrics() {
    const requestId = ++routeRequestId;
    routeLines.forEach(line => line.setMap(null));
    routeLines = [];
    const pVal = getAddressVal('booking-pickup');
    const dVal = getAddressVal('booking-destination');
    const isHourly = form.elements.serviceType?.value === 'Hourly chauffeur service';

    const distEl = document.querySelector('#booking-route-distance');
    const durEl = document.querySelector('#booking-route-duration');
    const locsEl = document.querySelector('#booking-route-locations');

    updateConditionalFlightDisplay();

    if (serverQuotes) {
      verifiedQuote=null; showQuoteProblem('');
      if(distEl)distEl.textContent='—';
      if(durEl)durEl.textContent='—';
      if(locsEl)locsEl.textContent='Checking journey…';
      updatePricingAndReview();
      await new Promise(resolve=>setTimeout(resolve,450));
      if(requestId!==routeRequestId)return;
      const spec=quoteSpec();
      if(!spec.pickup||!spec.dropoff){
        if(locsEl)locsEl.textContent='Enter pickup and destination addresses.';
        return;
      }
      try {
        const q=await window.GAServerQuote.get(spec);
        if(requestId!==routeRequestId || window.GAServerQuote.key(spec)!==window.GAServerQuote.key(quoteSpec()))return;
        verifiedQuote=q;verifiedKey=window.GAServerQuote.key(spec);
        journeyDistanceMiles=q.distance_miles;journeyDurationMinutes=Math.round(q.duration_minutes);
        if(q.path && q.path.length){
          const path=q.path.map(([lng,lat])=>({lat:Number(lat),lng:Number(lng)})).filter(pt=>isValidUkCoord(pt.lat,pt.lng));
          if(path.length){
            if(gMap){
              drawBookingRoute(path);
              const bounds=new google.maps.LatLngBounds();path.forEach(p=>bounds.extend(p));
              updatePins(q.pickup_location,q.dropoff_location,bounds,q.stop_locations||[],stops.values());
              gMap.fitBounds(bounds,50);
              setTimeout(() => { if (gMap) gMap.fitBounds(bounds, 50); }, 250);
            } else if (leafletMap && window.L) {
              if (window.leafletRouteLayer) leafletMap.removeLayer(window.leafletRouteLayer);
              const group = L.featureGroup();
              L.polyline(path.map(p => [p.lat, p.lng]), { color: '#1768ff', weight: 5, opacity: 0.95 }).addTo(group);
              if (q.pickup_location) L.marker([q.pickup_location.lat, q.pickup_location.lng]).bindTooltip('A · Pickup').addTo(group);
              (q.stop_locations || []).forEach((sLoc, i) => {
                if (sLoc) L.marker([sLoc.lat, sLoc.lng]).bindTooltip(`Stop ${i + 1}`).addTo(group);
              });
              if (q.dropoff_location) L.marker([q.dropoff_location.lat, q.dropoff_location.lng]).bindTooltip('B · Drop-off').addTo(group);
              window.leafletRouteLayer = group.addTo(leafletMap);
              leafletMap.fitBounds(group.getBounds(), { padding: [36, 36] });
            }
          }
        }
        if(distEl)distEl.textContent=q.as_directed?'As directed':q.distance_miles.toFixed(1)+' miles';
        if(durEl)durEl.textContent=q.as_directed?(spec.service.startsWith('Open hours')?'Open hours':spec.hours+' hours'):Math.round(q.duration_minutes)+' minutes';
        if(locsEl){
          const stopParts=stops.values().map((st,i)=>`Stop ${i+1}: ${st}`);
          locsEl.textContent=['A: '+spec.pickup,...stopParts,'B: '+spec.dropoff].join(' → ');
        }
        updatePricingAndReview();
      }catch(error){
        if(requestId!==routeRequestId)return;
        showQuoteProblem(error.message);
        if(locsEl)locsEl.textContent=routeError;
        updatePricingAndReview();
      }
      return;
    }

    if (isHourly) {
      journeyDistanceMiles = 40.0;
      journeyDurationMinutes = 240;
      if (distEl) distEl.textContent = '40 miles (included)';
      if (durEl) durEl.textContent = '4 hours minimum';
      if (locsEl) locsEl.textContent = `${pVal || 'London'} (As directed)`;

      const pCoords = guessCoordinates(pVal) || { lat: 51.5074, lng: -0.1278 };
      if (gMap) {
        updatePins(pCoords, null, null);
        gMap.panTo(pCoords);
        gMap.setZoom(12);
      }
      return;
    }

    if (!pVal || !dVal) {
      if (distEl) distEl.textContent = '—';
      if (durEl) durEl.textContent = '—';
      if (locsEl) locsEl.textContent = 'Enter pickup & drop-off locations to render route';

      const singleCoords = guessCoordinates(pVal) || guessCoordinates(dVal);
      if (singleCoords && gMap) {
        updatePins(guessCoordinates(pVal), guessCoordinates(dVal), null);
        gMap.panTo(singleCoords);
      }
      return;
    }

    // Attempt Google Routes API
    if (gMap && window.google?.maps?.importLibrary) {
      try {
        const { Route } = await google.maps.importLibrary('routes');
        if (requestId !== routeRequestId) return;
        const originQuery = /\buk\b/i.test(pVal) ? pVal : `${pVal}, UK`;
        const destQuery = /\buk\b/i.test(dVal) ? dVal : `${dVal}, UK`;
        const { routes } = await Route.computeRoutes({
          origin: originQuery,
          destination: destQuery,
          travelMode: 'DRIVING',
          fields: ['path', 'distanceMeters', 'durationMillis']
        });
        if (requestId !== routeRequestId) return;
        const route = routes?.[0];
        if (!route?.path?.length) throw new Error('No driving route found');

        const cleanPath = route.path
          .map(pt => ({
            lat: typeof pt.lat === 'function' ? pt.lat() : Number(pt.lat),
            lng: typeof pt.lng === 'function' ? pt.lng() : Number(pt.lng)
          }))
          .filter(pt => isValidUkCoord(pt.lat, pt.lng));
        if (!cleanPath.length) throw new Error('Route outside UK bounds');

        drawBookingRoute(cleanPath);

        const bounds = new google.maps.LatLngBounds();
        cleanPath.forEach(point => bounds.extend(point));

        const startPt = cleanPath[0];
        const endPt = cleanPath[cleanPath.length - 1];
        updatePins(startPt, endPt, bounds);

        gMap.fitBounds(bounds, { top: 40, bottom: 40, left: 40, right: 40 });

        journeyDistanceMiles = Math.round(route.distanceMeters / 1609.344 * 10) / 10;
        journeyDurationMinutes = Math.round(route.durationMillis / 60000);
        const hoursPart = Math.floor(journeyDurationMinutes / 60);
        const minsPart = journeyDurationMinutes % 60;
        if (distEl) distEl.textContent = `${journeyDistanceMiles.toFixed(1)} miles`;
        if (durEl) durEl.textContent = `Approx. ${hoursPart ? hoursPart + ' hr ' : ''}${minsPart} mins`;
        if (locsEl) locsEl.textContent = `${pVal} ➔ ${dVal}`;

        updatePricingAndReview();
        updateWhatsAppLinks();
        return;
      } catch (error) {
        if (requestId !== routeRequestId) return;
        console.warn('Google Routes API computeRoutes error, using coordinate routing:', error);
      }
    }

    fallbackGeodesic(pVal, dVal);
  }

  function fallbackGeodesic(pVal, dVal) {
    // Do not misrepresent a straight line or guessed distance as a driving route.
    routeLines.forEach(line => line.setMap(null)); routeLines=[];
    if (leafletMap && window.leafletRouteLayer) leafletMap.removeLayer(window.leafletRouteLayer);
    document.querySelector('#booking-route-distance').textContent = '—';
    document.querySelector('#booking-route-duration').textContent = '—';
    document.querySelector('#booking-route-locations').textContent = 'Select both full addresses to calculate the driving route. If it remains unavailable, contact us for a quote.';
  }

  // Tariff & Review Calculations (Strict London Rules: Congestion £18, Parking £15, Drop-off £7)
  function updatePricingAndReview() {
    const v = form.elements.vehicle?.value || 'Mercedes-Benz S-Class';
    const s = form.elements.serviceType?.value || 'Point-to-point transfer';
    const isHourly = s === 'Hourly chauffeur service';
    const pVal = getAddressVal('booking-pickup');
    const dVal = getAddressVal('booking-destination');

    let base = 165;
    if (isHourly) {
      const rate = v === 'Mercedes-Benz S-Class' ? 85 : v === 'Mercedes-Benz V-Class' ? 95 : v === 'Range Rover Autobiography Long Wheelbase' ? 115 : 85;
      base = rate * 4; // minimum 4 hours base
    } else {
      const isOuter = /\b(gatwick|lgw|luton|ltn|stansted|stn|farnborough|fab|biggin hill|bqh)\b/i.test(pVal + ' ' + dVal);
      if (v === 'Mercedes-Benz S-Class') base = isOuter ? 305 : 165;
      else if (v === 'Mercedes-Benz V-Class') base = isOuter ? 315 : 175;
      else if (v === 'Range Rover Autobiography Long Wheelbase') base = isOuter ? 405 : 225;
      else base = 165;
    }

    // Airport Parking: £15 (on airport collections / arrivals)
    let hasParking = isAirportLocation(pVal) && form.elements.serviceType.value !== 'Private aviation' && !privateAviationLocation.test(pVal);
    let parkingFee = hasParking ? 15 : 0;

    // Airport Drop-off / Parking: £15 (same £15 parking for airport pickup and drop-off)
    let hasDropoffCharge = isHeathrowOrAirportDropoff(dVal) && form.elements.serviceType.value !== 'Private aviation' && !privateAviationLocation.test(dVal);
    let dropoffFee = hasDropoffCharge ? 15 : 0;

    // London Congestion Charge: £18 (auto-added if pickup or drop-off in CC zone)
    let hasCongestion = isCongestionLocation(pVal) || isCongestionLocation(dVal);
    let congestionFee = hasCongestion ? 18 : 0;

    let tax = Math.round((base + parkingFee + dropoffFee) * 0.20 * 100) / 100;
    let total = Math.round((base + parkingFee + dropoffFee + tax + congestionFee) * 100) / 100;

    if(serverQuotes){
      const q=currentQuote();
      if(!q){if(submitBtn){submitBtn.disabled=!routeError;submitBtn.textContent=routeError?'Retry journey price':'Verifying journey price…';}const totalEl=document.querySelector('#review-total-fare');if(totalEl)totalEl.textContent='—';return;}
      base=q.base_fare;parkingFee=q.parking_fee;dropoffFee=q.dropoff_fee;congestionFee=q.congestion_charge;tax=q.vat_amount;total=q.total_fare;
      hasParking=parkingFee>0;hasDropoffCharge=dropoffFee>0;hasCongestion=congestionFee>0;
      if(submitBtn)submitBtn.disabled=false;
    }
    // Simple, plain-English charge breakdown renderer for Step 2 & Step 4
    function renderSimpleBreakdownHtml(q, fallbackData) {
      const stopCount = stops.values().length;
      if (q && q.service === 'Open hours chauffeur service') {
        return '<div class="ga-bd-row"><span>Open hours chauffeur hire</span><strong>Billed after journey</strong></div>';
      }
      const data = q || fallbackData;
      if (!data) return '<span style="color:#64748b;">Enter pickup &amp; destination to view breakdown.</span>';
      const rows = [];
      const baseFare = Number(data.base_fare ?? data.base ?? 0);
      const hrs = Number(data.billable_hours || 0);
      const hrRate = Number(data.hourly_rate || 0);
      const incMi = Number(data.included_miles || 0);
      const exMi = Number(data.excess_miles || 0);
      const exRate = Number(data.excess_mile_rate || 3);
      const parkFee = Number(data.parking_fee || 0);
      const dropFee = Number(data.dropoff_fee || 0);
      const ccFee = Number(data.congestion_charge || 0);
      const vatAmt = Number(data.vat_amount || 0);
      const totAmt = Number(data.total_fare || 0);

      if (hrs > 0 && hrRate > 0) {
        const extraCost = exMi > 0 ? Math.round(exMi * exRate * 100) / 100 : 0;
        const hrsCost = Math.max(0, Math.round((baseFare - extraCost) * 100) / 100);
        rows.push(`<div class="ga-bd-row"><span>Driving time (${hrs} hr${hrs === 1 ? '' : 's'} × £${hrRate}/hr)</span><span>£${hrsCost.toFixed(2)}</span></div>`);
        const subParts = [];
        if (incMi > 0) subParts.push(`Includes ${Math.round(incMi)} miles`);
        if (stopCount > 0) subParts.push(`${stopCount} stop${stopCount > 1 ? 's' : ''} included`);
        if (subParts.length) rows.push(`<div class="ga-bd-sub">${subParts.join(' · ')}</div>`);
        if (exMi > 0) {
          rows.push(`<div class="ga-bd-row"><span>Extra mileage (${exMi.toFixed(1)} mi × £${exRate}/mi)</span><span>£${extraCost.toFixed(2)}</span></div>`);
        }
      } else {
        const label = data.pricing_mode === 'FIXED_AIRPORT' ? 'Fixed airport tariff' : (data.service_label || 'Base journey fare');
        rows.push(`<div class="ga-bd-row"><span>${label}</span><span>£${baseFare.toFixed(2)}</span></div>`);
        if (stopCount > 0) rows.push(`<div class="ga-bd-sub">Includes ${stopCount} stop${stopCount > 1 ? 's' : ''}</div>`);
      }
      if (parkFee > 0) rows.push(`<div class="ga-bd-row"><span>Airport parking (pickup)</span><span>£${parkFee.toFixed(2)}</span></div>`);
      if (dropFee > 0) rows.push(`<div class="ga-bd-row"><span>Airport parking (drop-off)</span><span>£${dropFee.toFixed(2)}</span></div>`);
      if (ccFee > 0) rows.push(`<div class="ga-bd-row"><span>London Congestion Charge (no VAT)</span><span>£${ccFee.toFixed(2)}</span></div>`);
      rows.push(`<div class="ga-bd-row"><span>VAT (20%)</span><span>£${vatAmt.toFixed(2)}</span></div>`);
      rows.push(`<div class="ga-bd-row ga-bd-total"><span>Total</span><span>£${totAmt.toFixed(2)}</span></div>`);
      return rows.join('');
    }

    // Update vehicle card prices & breakdowns in Step 2
    const sPrice = document.querySelector('#price-sclass');
    const vPrice = document.querySelector('#price-vclass');
    const rPrice = document.querySelector('#price-rr');
    const sBd = document.querySelector('#breakdown-sclass');
    const vBd = document.querySelector('#breakdown-vclass');
    const rBd = document.querySelector('#breakdown-rr');

    if (serverQuotes) {
      const spec=quoteSpec(), key=window.GAServerQuote.key(spec);
      [[sPrice,sBd,'mercedes_s_class'],[vPrice,vBd,'mercedes_v_class'],[rPrice,rBd,'range_rover_autobiography']].forEach(async([el,bdEl,vehicle])=>{
        if(!el)return;
        el.textContent='Verifying…';
        try{
          const q=await window.GAServerQuote.get({...spec,vehicle});
          if(window.GAServerQuote.key(quoteSpec())===key){
            el.textContent=spec.service.startsWith('Open hours')?'Billed after the journey':'£'+q.total_fare.toFixed(2);
            if(bdEl)bdEl.innerHTML=renderSimpleBreakdownHtml(q);
          }
        }catch(e){
          if(window.GAServerQuote.key(quoteSpec())===key){
            const safeMsg = cleanQuoteMessage(e.message) || 'Quote unavailable';
            el.textContent='—';
            if(bdEl){
              bdEl.replaceChildren();
              const span=document.createElement('span');
              span.style.color='#64748b';
              span.textContent=safeMsg;
              bdEl.append(span);
            }
          }
        }
      });
    } else if (isHourly) {
      if (sPrice) sPrice.textContent = `£340.00`;
      if (vPrice) vPrice.textContent = `£380.00`;
      if (rPrice) rPrice.textContent = `£460.00`;
    } else {
      const isOuter = /\b(gatwick|lgw|luton|ltn|stansted|stn|farnborough|fab|biggin hill|bqh)\b/i.test(pVal + ' ' + dVal);
      if (sPrice) sPrice.textContent = isOuter ? '£305.00' : '£165.00';
      if (vPrice) vPrice.textContent = isOuter ? '£315.00' : '£175.00';
      if (rPrice) rPrice.textContent = isOuter ? '£405.00' : '£225.00';
    }

    const revFullBd = document.querySelector('#review-full-breakdown');
    if (revFullBd) {
      revFullBd.innerHTML = renderSimpleBreakdownHtml(
        serverQuotes ? currentQuote() : null,
        { base_fare: base, parking_fee: parkingFee, dropoff_fee: dropoffFee, congestion_charge: congestionFee, vat_amount: tax, total_fare: total }
      );
    }

    // Update Step 4 Itemized Receipt
    const revBase = document.querySelector('#review-base-fare');
    const revParkingRow = document.querySelector('#review-row-parking');
    const revParkingVal = document.querySelector('#review-parking-fee');
    const revDropoffRow = document.querySelector('#review-row-dropoff');
    const revDropoffVal = document.querySelector('#review-dropoff-fee');
    const revCongRow = document.querySelector('#review-row-congestion');
    const revCongVal = document.querySelector('#review-congestion-fee');
    const revTax = document.querySelector('#review-tax-fare');
    const deferred = quoteSpec().service === 'Open hours chauffeur service';
    const revTotal = document.querySelector('#review-total-fare');

    if (revBase) revBase.textContent = `£${base.toFixed(2)}`;
    if (revParkingRow) revParkingRow.style.display = hasParking ? 'flex' : 'none';
    if (revParkingVal) revParkingVal.textContent = '+£15.00';
    if (revDropoffRow) revDropoffRow.style.display = hasDropoffCharge ? 'flex' : 'none';
    if (revDropoffVal) revDropoffVal.textContent = '+£' + dropoffFee.toFixed(2);
    if (revCongRow) revCongRow.style.display = hasCongestion ? 'flex' : 'none';
    if (revCongVal) revCongVal.textContent = '+£18.00';
    if (revTax) revTax.textContent = `£${tax.toFixed(2)}`;
    if (revTotal) revTotal.textContent = deferred ? 'After the journey' : `£${total.toFixed(2)}`;
    for (const value of [revBase, revTax]) {
      if (value) value.parentElement.hidden = deferred;
    }

    // Update Step 4 Summary Box
    const sumRoute = document.querySelector('#review-summary-route');
    const sumVehicle = document.querySelector('#review-summary-vehicle');
    const sumDateTime = document.querySelector('#review-summary-datetime');
    const sumMetrics = document.querySelector('#review-summary-metrics');
    const sumParty = document.querySelector('#review-summary-party');

    const passCount = form.elements.passengers?.value || '1';
    const luggageCount = form.elements.largeCases?.value || '1';

    if (sumRoute) sumRoute.textContent = [pVal || 'Pickup', ...stops.values(), dVal || (isHourly ? 'As directed' : 'Destination')].join(' ➔ ');
    if (sumVehicle) sumVehicle.textContent = v;
    if (sumDateTime) sumDateTime.textContent = (datetimeHidden?.value || '').replace('T', ' at ');
    if (sumMetrics) sumMetrics.textContent = `${journeyDistanceMiles.toFixed(1)} miles • approx. ${journeyDurationMinutes} mins`;
    if (sumParty) sumParty.textContent = `${passCount} Passenger${passCount > 1 ? 's' : ''} • ${luggageCount} Luggage / Suitcase${luggageCount > 1 ? 's' : ''}`;
    const reviewDetails = {
      service: deferred ? 'Open hours' : [quoteSpec().service, Number(quoteSpec().hours) ? quoteSpec().hours + ' hours' : ''].filter(Boolean).join(' · '),
      contact: ['name', 'email', 'phone'].map(name => form.elements[name]?.value?.trim()).filter(Boolean).join(' · '),
      flight: form.querySelector('#booking-flight')?.value?.trim() || 'None provided',
      requests: bookingRequests() || 'None'
    };
    for (const [key, value] of Object.entries(reviewDetails)) {
      const summary = document.getElementById(`review-summary-${key}`);
      if (summary) summary.textContent = value || '';
    }

    updateCorporateUI();
    updateWalletCheckout();
    if (submitBtn) {
      submitBtn.textContent = deferred ? 'Confirm Open Hours Booking ↗' : isCorporateAccount()
        ? `Confirm Corporate Booking (£${total.toFixed(2)}) ↗`
        : `Pre-Authorise £${total.toFixed(2)} & Confirm Booking ↗`;
    }
  }

  // Dynamic WhatsApp Message Formatter
  function updateWhatsAppLinks() {
    const s = form.elements.serviceType?.value || 'Chauffeur service';
    const v = form.elements.vehicle?.value || 'Mercedes-Benz S-Class';
    const p = getAddressVal('booking-pickup');
    const d = getAddressVal('booking-destination');
    const dt = form.elements.datetime?.value || '';
    const passengers = form.elements.passengers?.value || '1';
    const luggage = form.elements.largeCases?.value || '1';
    const flight = form.querySelector('#booking-flight')?.value || '';

    let text = `Hello GA Chauffeurs, I would like to book an executive chauffeur journey:\n\n`;
    text += `• Service: ${s}\n`;
    if (dt) text += `• Date & Time: ${dt.replace('T', ' at ')}\n`;
    if (p) text += `• Pickup: ${p}\n`;
    if (d) text += `• Destination: ${d}\n`;
    text += `• Route Estimate: ${journeyDistanceMiles.toFixed(1)} miles (~${journeyDurationMinutes} mins)\n`;
    text += `• Vehicle: ${v}\n`;
    text += `• Passengers: ${passengers} | Luggage: ${luggage} Suitcases\n`;
    if (flight) text += `• Flight Number: ${flight}\n`;

    const totalEl = document.querySelector('#review-total-fare');
    if (totalEl) text += `• Total Hold Rate: ${totalEl.textContent} (inc. UK tax)\n`;
    text += `\nPlease confirm executive chauffeur availability.`;

    const encoded = `https://wa.me/447886622082?text=${encodeURIComponent(text)}`;
    whatsappLinks.forEach(link => { link.href = encoded; });
  }

  // Capacity Assessment (Checks luggage and passengers against vehicle limits)
  const capacityStatus = document.querySelector('#booking-capacity');
  function checkCapacity() {
    const rawLuggage = parseInt(form.elements.largeCases?.value || '1', 10);
    const passCount = parseInt(form.elements.passengers?.value || '1', 10);
    const vehicle = form.elements.vehicle?.value || 'Mercedes-Benz S-Class';

    let luggageError = '';
    let passengerError = '';

    if (vehicle === 'Mercedes-Benz S-Class' || vehicle === 'Range Rover Autobiography Long Wheelbase') {
      if (passCount > 3) {
        passengerError = `The ${vehicle.includes('S-Class') ? 'S-Class' : 'Range Rover'} seats up to 3 passengers comfortably with luggage.`;
      }
      if (rawLuggage > 2) {
        luggageError = `The ${vehicle.includes('S-Class') ? 'S-Class' : 'Range Rover'} accommodates up to 2 large suitcases.`;
      }
    } else if (vehicle === 'Mercedes-Benz V-Class') {
      if (passCount > 7) {
        passengerError = 'The Mercedes-Benz V-Class seats up to 7 passengers.';
      }
      if (rawLuggage > 8) {
        luggageError = 'The V-Class accommodates up to 8 large suitcases.';
      }
    }

    const invalid = Boolean(passengerError || luggageError);

    if (capacityStatus) {
      capacityStatus.style.display = invalid ? 'block' : 'none';
      capacityStatus.innerHTML = '';
      if (invalid) {
        const msg = document.createElement('div');
        msg.style.cssText = 'background: #fff5f5; border: 1px solid #feb2b2; color: #9b2c2c; padding: 14px 18px; border-radius: 6px; font-size: 13px; margin: 12px 0; line-height: 1.5;';
        msg.innerHTML = `<strong>Capacity Notice:</strong> ${[passengerError, luggageError].filter(Boolean).join(' ')}<br>`;

        if (vehicle !== 'Mercedes-Benz V-Class') {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.textContent = 'Switch to Mercedes-Benz V-Class (Recommended) ↗';
          btn.style.cssText = 'background: #17201b; color: #ffffff; font-weight: bold; border: none; padding: 9px 16px; border-radius: 4px; cursor: pointer; font-size: 12px; margin-top: 10px; display: inline-block;';
          btn.onclick = () => selectVehicle('Mercedes-Benz V-Class');
          msg.appendChild(btn);
        }
        capacityStatus.appendChild(msg);
      }
    }
    return !invalid;
  }

  // Step Validation & Progression
  function validateCurrentStep(step) {
    if (step === 1) {
      const p = getAddressVal('booking-pickup');
      const d = getAddressVal('booking-destination');
      const isHourly = form.elements.serviceType?.value === 'Hourly chauffeur service';

      if (!p) {
        const pInput = form.elements.pickup;
        pInput.focus();
        pInput.style.borderColor = '#e53e3e';
        alert('Please enter your pickup location.');
        return false;
      }

      if (!d && !isHourly) {
        const dInput = form.elements.destination;
        dInput.focus();
        dInput.style.borderColor = '#e53e3e';
        alert('Please enter your drop-off location.');
        return false;
      }

      if (!dateInput.value || !timeInput.value) {
        alert('Please choose your pickup date and time.');
        return false;
      }
      return true;
    }

    if (step === 2) {
      if (!form.elements.vehicle?.value) {
        alert('Please select a vehicle to continue.');
        return false;
      }
      return true;
    }

    if (step === 3) {
      const name = (form.elements.name?.value || '').trim();
      const email = (form.elements.email?.value || '').trim();
      const phone = (form.elements.phone?.value || '').trim();

      if (!name) {
        form.elements.name.focus();
        alert('Please enter lead passenger full name.');
        return false;
      }
      if (!email || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        form.elements.email.focus();
        alert('Please enter a valid email address.');
        return false;
      }
      if (!phone) {
        form.elements.phone.focus();
        alert('Please enter your contact phone number.');
        return false;
      }

      if (!checkCapacity()) {
        alert('Selected vehicle capacity exceeded for your passenger/luggage requirements. Please switch to the Mercedes-Benz V-Class or adjust party size.');
        return false;
      }
      return true;
    }

    return true;
  }

  // Next / Previous Step Buttons
  document.querySelectorAll('.btn-next-step').forEach(btn => {
    btn.addEventListener('click', async (e) => {
      e.preventDefault();
      const nextStep = parseInt(btn.dataset.next, 10);
      if (validateCurrentStep(currentStep)) {
        if(currentStep===1 && serverQuotes && !currentQuote()){
          btn.disabled=true;
          try {
            await updateRouteAndMetrics();
            if(currentStep!==1 || !currentQuote())return;
          } finally {
            btn.disabled=false;
          }
        }
        setStep(nextStep);
      }
    });
  });

  document.querySelectorAll('.btn-prev-step').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      if (sending) return;
      const prevStep = parseInt(btn.dataset.prev, 10);
      setStep(prevStep);
    });
  });

  let stripeClient, stripeCard;
  const secureCardReady=(async()=>{
    const c=await fetch('/api/stripe-config').then(r=>r.json());
    if(!c.enabled||!c.publishable_key)throw Error('Secure card payments are unavailable.');
    if(!window.Stripe)await new Promise((resolve,reject)=>{const script=document.createElement('script');script.src='https://js.stripe.com/v3/';script.onload=resolve;script.onerror=reject;document.head.append(script);});
    stripeClient=Stripe(c.publishable_key);
    stripeCard=stripeClient.elements().create('card',{hidePostalCode:true,disableLink:true});
    stripeCard.mount('#booking-secure-card');
  })();
  secureCardReady.catch(()=>{});

  const walletPanel = document.querySelector('#booking-wallets');
  let walletElement, walletQuoteToken;
  function updateWalletCheckout() {
    const quote = currentStep === totalSteps && serverQuotes && !isCorporateAccount()
      && quoteSpec().service !== 'Open hours chauffeur service' ? currentQuote() : null;
    const amount = Math.round(Number(quote?.total_fare) * 100);
    const token = amount > 0 ? quote?.quote_token : undefined;
    if (!walletPanel || token === walletQuoteToken) return;
    walletElement?.destroy();
    walletElement = undefined;
    walletPanel.hidden = true;
    walletQuoteToken = token;
    if (!token) return;

    secureCardReady.then(() => {
      if (walletQuoteToken !== token || walletElement) return;
      const elements = stripeClient.elements({
        mode: 'payment', amount, currency: 'gbp', captureMethod: 'manual',
        paymentMethodTypes: ['card']
      });
      const element = elements.create('expressCheckout', {
        paymentMethods: {
          applePay: 'always',
          googlePay: 'never',
          link: 'never',
          amazonPay: 'never',
          paypal: 'never',
          klarna: 'never'
        }
      });
      walletElement = element;
      element.on('ready', ({availablePaymentMethods}) => {
        if (walletElement === element) {
          walletPanel.hidden = !availablePaymentMethods?.applePay;
        }
      });
      element.on('confirm', async event => {
        const success = await submitBooking({elements, token}).catch(() => false);
        if (!success) event.paymentFailed({reason: 'fail'});
      });
      element.mount('#booking-wallet-buttons');
    }).catch(() => {});
  }

  // Real-time Event Listeners
  ['input', 'change'].forEach(ev => {
    if (form.elements.pickup) form.elements.pickup.addEventListener(ev, () => { detectAutoService(); updateConditionalFlightDisplay(); updateRouteAndMetrics(); updatePricingAndReview(); updateWhatsAppLinks(); });
    if (form.elements.destination) form.elements.destination.addEventListener(ev, () => { detectAutoService(); updateConditionalFlightDisplay(); updateRouteAndMetrics(); updatePricingAndReview(); updateWhatsAppLinks(); });
    if (form.elements.passengers) form.elements.passengers.addEventListener(ev, () => { checkCapacity(); updatePricingAndReview(); updateWhatsAppLinks(); });
    if (form.elements.largeCases) form.elements.largeCases.addEventListener(ev, () => { checkCapacity(); updatePricingAndReview(); updateWhatsAppLinks(); });
    if (form.elements.email) form.elements.email.addEventListener(ev, async () => {
      const em = getEnteredEmail();
      serverCorporateVerified = false;
      updateCorporateUI();
      updatePricingAndReview();
      if (em && em.includes('@') && !CORPORATE_EMAILS.has(em)) {
        try {
          const r = await fetch('/api/corporate-check?email=' + encodeURIComponent(em));
          const d = await r.json();
          if (d && d.corporate && getEnteredEmail() === em) {
            serverCorporateVerified = true;
            updateCorporateUI();
            updatePricingAndReview();
          }
        } catch (_) {}
      }
    });
    const flightEl = form.querySelector('#booking-flight');
    if (flightEl) flightEl.addEventListener(ev, updateWhatsAppLinks);
  });

  form.addEventListener('change', event => {
    if (['vehicle', 'serviceType', 'hours'].includes(event.target.name)) {
      updateCorporateUI();
      updateRouteAndMetrics();
      updatePricingAndReview();
    }
  });

  function bookingRequests() {
    const selection = form.elements.specialRequests?.value;
    return [
      selection === 'No special requests' ? '' : selection,
      form.elements.notes?.value?.trim()
    ].filter(Boolean).join(' · ');
  }

  // Form Submission (Step 4 Pre-Authorisation)
  let sending = false;
  let requestId = crypto.randomUUID();

  form.addEventListener('submit', event => {
    event.preventDefault();
    submitBooking();
  });

  async function submitBooking(wallet) {
    if (sending || currentStep !== totalSteps) return;

    const cardholder = form.elements.cardholderName;
    const required = cardholder.required;
    if (wallet) cardholder.required = false;
    const valid = form.reportValidity();
    cardholder.required = required;
    if (!valid) return;
    if (wallet && (isCorporateAccount() || wallet.token !== currentQuote()?.quote_token)) {
      status.style.display = 'block';
      status.textContent = 'Your quote has changed. Please review the updated total and try again.';
      updateRouteAndMetrics();
      return;
    }
    if (!checkCapacity()) {
      alert('Selected vehicle capacity exceeded. Please switch to the Mercedes-Benz V-Class.');
      setStep(2);
      return;
    }

    try {
      const config=await window.GAServerQuote.config;
      serverQuotes=Boolean(config.server_quotes);
      if(serverQuotes&&!currentQuote()){await updateRouteAndMetrics();if(!currentQuote())throw Error(routeError || 'Enter a pickup and destination before requesting a quote.');return;}
    }catch(error){status.style.display='block';status.textContent=error.message;return;}
    if (sending || currentStep !== totalSteps) return;
    if (wallet && (isCorporateAccount() || !serverQuotes || wallet.token !== currentQuote()?.quote_token)) return;
    const data = Object.fromEntries(new FormData(form));
    const isHourly = data.serviceType === 'Hourly chauffeur service';
    const flightNo = form.querySelector('#booking-flight')?.value || '';

    let fullNotes = (data.notes || '').trim();
    if (isHourly) {
      data.destination = data.destination || 'As directed';
    }
    if (flightNo) fullNotes = `[Flight: ${flightNo}] ` + fullNotes;

    const pVal = getAddressVal('booking-pickup');
    const dVal = getAddressVal('booking-destination');
    const v = data.vehicle;

    let base = 165;
    if (isHourly) {
      const rate = v === 'Mercedes-Benz S-Class' ? 85 : v === 'Mercedes-Benz V-Class' ? 95 : v === 'Range Rover Autobiography Long Wheelbase' ? 115 : 85;
      base = rate * 4;
    } else {
      const isOuter = /\b(gatwick|lgw|luton|ltn|stansted|stn|farnborough|fab|biggin hill|bqh)\b/i.test(pVal + ' ' + dVal);
      if (v === 'Mercedes-Benz S-Class') base = isOuter ? 305 : 165;
      else if (v === 'Mercedes-Benz V-Class') base = isOuter ? 315 : 175;
      else if (v === 'Range Rover Autobiography Long Wheelbase') base = isOuter ? 405 : 225;
      else base = 165;
    }

    const hasParking = isAirportLocation(pVal) && form.elements.serviceType.value !== 'Private aviation' && !privateAviationLocation.test(pVal);
    const hasDropoffCharge = isHeathrowOrAirportDropoff(dVal) && form.elements.serviceType.value !== 'Private aviation' && !privateAviationLocation.test(dVal);
    const hasCongestion = isCongestionLocation(pVal) || isCongestionLocation(dVal);

    const parkingFee = hasParking ? 15 : 0;
    const dropoffFee = hasDropoffCharge ? (/\b(gatwick|lgw)\b/i.test(dVal) ? 10 : 7) : 0;
    const congestionFee = hasCongestion ? 18 : 0;

    const subtotal = base + parkingFee + dropoffFee + congestionFee;
    const tax = Math.round((base + parkingFee + dropoffFee) * 0.20 * 100) / 100;
    const total = Math.round((base + parkingFee + dropoffFee + tax + congestionFee) * 100) / 100;

    const isOpen = quoteSpec().service === 'Open hours chauffeur service';
    const isCorp = isCorporateAccount();
    sending = true;
    submitBtn.disabled = true;
    status.style.display = 'block';
    status.style.background = '#f8fafc';
    status.style.border = '1px solid #cbd5e1';
    status.style.color = '#1e293b';
    status.textContent = isOpen ? 'Confirming your booking…' : isCorp
      ? 'Confirming corporate account reservation & dispatching confirmation email…'
      : 'Securing credit card pre-authorisation hold with Stripe…';

    const rawLuggage = parseInt(data.largeCases || 1, 10);
    const largeCases = rawLuggage > 1 && v === 'Mercedes-Benz S-Class' ? 1 : rawLuggage;
    const mediumCases = rawLuggage > 1 && v === 'Mercedes-Benz S-Class' ? 1 : 0;

    const payload = {
      customer_name: data.name,
      customer_title: data.customer_title,
      name: data.name,
      customer_email: data.email,
      email: data.email,
      customer_phone: data.phone,
      phone: data.phone,
      service_type: quoteSpec().service,
      hours: Number(quoteSpec().hours),
      stops: stops.values(),
      pickup_address: pVal,
      pickup: pVal,
      dropoff_address: dVal || (isHourly ? 'As directed' : pVal),
      dropoff: dVal || (isHourly ? 'As directed' : pVal),
      pickup_datetime: (data.datetime || '').replace('T', ' '),
      datetime: data.datetime,
      vehicle_class: data.vehicle === 'Mercedes-Benz S-Class' ? 'mercedes_s_class' : data.vehicle === 'Mercedes-Benz V-Class' ? 'mercedes_v_class' : data.vehicle === 'Range Rover Autobiography Long Wheelbase' ? 'range_rover_autobiography' : data.vehicle,
      vehicle: data.vehicle,
      passengers: data.passengers,
      passenger_count: parseInt(data.passengers, 10) || 1,
      large_cases: largeCases,
      medium_cases: mediumCases,
      hand_luggage: 0,
      special_requests: bookingRequests(),
      notes: fullNotes,
      flight_number: flightNo,
      payment_method: isCorp ? 'CORPORATE_INVOICE' : 'CREDIT_CARD',
      corporate_account: isCorp,
      parking_fee: parkingFee,
      airport_dropoff_fee: dropoffFee,
      congestion_charge: congestionFee,
      total_fare: total,
      fare_amount: base,
      vat_amount: tax,
      estimated_distance_mi: journeyDistanceMiles,
      estimated_duration_min: journeyDurationMinutes,
      client_reference: requestId,
      source: 'WEBSITE_GACHAUFFEURS'
    };

    if(serverQuotes){
      const q=currentQuote();if(!q){sending=false;return;}
      payload.quote_token=q.quote_token;payload.hours=quoteSpec().hours;
      payload.total_fare=q.total_fare;payload.fare_amount=q.base_fare;payload.vat_amount=q.vat_amount;
      payload.parking_fee=q.parking_fee;payload.airport_dropoff_fee=q.dropoff_fee;payload.congestion_charge=q.congestion_charge;
    }
    let dispatchSuccess = false;
    let paymentPreAuthorized = false;
    let corporateConfirmed = false;
    let dispatchRef = null;
    let manageUrl = null;
    let dispatchError = null;

    try {
      const sendBooking=()=>fetch('/api/bookings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        signal: AbortSignal.timeout(30000)
      });

      if (isCorp || isOpen) {
        const res = await sendBooking();
        const jsonRes = await res.json().catch(() => ({}));
        if (res.ok && (jsonRes.ok || jsonRes.success)) {
          dispatchSuccess = true;
          corporateConfirmed = isCorp;
          dispatchRef = jsonRes.reference || jsonRes.booking?.confirmation_code || jsonRes.booking_id;
          manageUrl = jsonRes.booking?.manage_url;
        } else {
          dispatchError = jsonRes.error || 'Could not confirm corporate booking.';
        }
      } else {
        await secureCardReady;
        if (wallet) {
          const {error: submitError} = await wallet.elements.submit();
          if (submitError) throw Error(submitError.message);
          const {error, confirmationToken} = await stripeClient.createConfirmationToken({
            elements: wallet.elements
          });
          if (error) throw Error(error.message);
          payload.confirmation_token = confirmationToken.id;
        } else {
          const cardResult = await stripeClient.createPaymentMethod({
            type: 'card', card: stripeCard,
            billing_details: {name: data.cardholderName || data.name, email: data.email}
          });
          if (cardResult.error) throw Error(cardResult.error.message);
          payload.payment_method_id = cardResult.paymentMethod.id;
        }
        let res=await sendBooking();
        let jsonRes = await res.json().catch(() => ({}));
        if(jsonRes.requires_action){
          const auth = wallet
            ? await stripeClient.handleNextAction({clientSecret: jsonRes.client_secret})
            : await stripeClient.confirmCardPayment(jsonRes.client_secret);
          if(auth.error)throw Error(auth.error.message);
          delete payload.confirmation_token;
          payload.payment_intent_id=auth.paymentIntent.id;
          res=await sendBooking(); jsonRes=await res.json();
        }

        if (res.ok && (jsonRes.ok || jsonRes.success)) {
          dispatchSuccess = true;
          dispatchRef = jsonRes.reference || jsonRes.booking?.confirmation_code || jsonRes.booking_id;
          manageUrl = jsonRes.booking?.manage_url;
          paymentPreAuthorized = (jsonRes.booking?.payment_status === 'PRE_AUTHORIZED') || (jsonRes.payment_status === 'PRE_AUTHORIZED');
        } else {
          dispatchError = jsonRes.error || 'Card pre-authorisation could not be verified.';
        }
      }
    } catch (err) {
      dispatchError = isCorp ? 'Unable to reach booking server.' : 'Unable to reach payment authorization gateway.';
    }

    const {cardNumber, cardExpiry, cardCvc, cardholderName, ...bookingData} = data;
    const {card_number, card_expiry, card_cvc, cardholder_name, ...bookingPayload} = payload;
    sending = false;
    submitBtn.disabled = false;

    if (dispatchSuccess && isOpen) {
      renderSuccessConfirmation(dispatchRef, 0, data, payload, false, false, manageUrl);
      return;
    }
    if (dispatchSuccess && (paymentPreAuthorized || corporateConfirmed)) {
      const ref = dispatchRef || 'GA-CONFIRMED';
      renderSuccessConfirmation(ref, payload.total_fare, data, payload, true, corporateConfirmed, manageUrl);
      return true;
    }

    // Simplified polite error message as requested by user
    if (dispatchError) {
      status.style.display = 'block';
      status.style.background = '#fff5f5';
      status.style.border = '1px solid #feb2b2';
      status.style.color = '#9b2c2c';
      status.style.lineHeight = '1.6';
      if (isOpen) { status.textContent = dispatchError; return; }
      if (isCorp) {
        status.innerHTML = `${String(dispatchError).replace(/[<>&]/g, '')} Please retry or contact GA Chauffeurs: <a href="tel:+447886622082" style="font-weight:700;color:#9b2c2c;text-decoration:underline;">+44 7886 622082</a> | <a href="mailto:enquiries@gachauffeurs.co.uk" style="font-weight:700;color:#9b2c2c;text-decoration:underline;">enquiries@gachauffeurs.co.uk</a>`;
        return;
      }
      if (wallet) { status.textContent = 'Wallet authorisation could not be verified. Please try again or pay by card.'; return; }
      status.innerHTML = `We couldn't authorize your credit card right now. Kindly use a different one or get in touch with GA Chauffeurs: <a href="tel:+447886622082" style="font-weight:700;color:#9b2c2c;text-decoration:underline;">+44 7886 622082</a> | <a href="mailto:enquiries@gachauffeurs.co.uk" style="font-weight:700;color:#9b2c2c;text-decoration:underline;">enquiries@gachauffeurs.co.uk</a>`;
      return;
    }

    const ref = dispatchRef || 'GA-REQUEST';
    renderSuccessConfirmation(ref, total, data, payload, false);
  }

  const enquiryBtn = document.querySelector('#booking-enquiry-btn');
  const enquiryQuestionInput = document.querySelector('#booking-enquiry-question');
  const sideChatLauncher = document.querySelector('#ga-side-chat-launcher');
  const sideChatPopup = document.querySelector('#ga-side-chat-popup');
  const sideChatClose = document.querySelector('#ga-side-chat-close');
  const sideChatSubtitle = document.querySelector('#ga-side-chat-subtitle');
  const sideChatContact = document.querySelector('#ga-side-chat-contact');
  const sideChatName = document.querySelector('#ga-side-chat-name');
  const sideChatEmail = document.querySelector('#ga-side-chat-email');
  const sideChatPhone = document.querySelector('#ga-side-chat-phone');
  const sideChatMessages = document.querySelector('#ga-side-chat-messages');
  const sideChatStatus = document.querySelector('#ga-side-chat-status');
  const sideChatForm = document.querySelector('#ga-side-chat-form');
  const sideChatInput = document.querySelector('#ga-side-chat-input');
  const sideChatSend = document.querySelector('#ga-side-chat-send');

  let sideChatRef = '';
  let sideChatToken = '';
  let sideChatPollTimer = null;
  let sideChatBusy = false;
  let sideChatLastTranscript = '';

  function setSideChatStatus(msg, isError = false) {
    if (!sideChatStatus) return;
    if (!msg) { sideChatStatus.style.display = 'none'; sideChatStatus.textContent = ''; return; }
    sideChatStatus.style.display = 'block';
    sideChatStatus.style.background = isError ? '#fef2f2' : '#fffbeb';
    sideChatStatus.style.color = isError ? '#991b1b' : '#92400e';
    sideChatStatus.style.borderTopColor = isError ? '#fecaca' : '#fde68a';
    sideChatStatus.textContent = msg;
  }

  function renderSideChatMessages(messages) {
    if (!sideChatMessages) return;
    const list = messages && messages.length ? messages : [{
      sender: 'dispatch',
      message: 'Welcome to GA Chauffeurs Dispatch. Send your question below — we see your current booking details automatically and no payment is required to enquire.'
    }];
    const sig = JSON.stringify(list);
    if (sig === sideChatLastTranscript) return;
    sideChatLastTranscript = sig;
    sideChatMessages.replaceChildren(...list.map(row => {
      const wrap = document.createElement('div');
      const isDispatch = row.sender === 'dispatch';
      wrap.style.cssText = isDispatch
        ? 'align-self:flex-start;max-width:86%;background:#ffffff;border:1px solid #d6cbb2;color:#171c1c;padding:9px 12px;border-radius:10px;font-size:13px;line-height:1.45;white-space:pre-wrap;word-break:break-word;'
        : 'align-self:flex-end;max-width:86%;background:#17201b;color:#ffffff;padding:9px 12px;border-radius:10px;font-size:13px;line-height:1.45;white-space:pre-wrap;word-break:break-word;';
      const label = document.createElement('div');
      label.style.cssText = 'font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;opacity:.7;margin-bottom:3px;';
      label.textContent = isDispatch ? 'GA Dispatch' : 'You';
      const body = document.createElement('div');
      body.textContent = row.message || '';
      wrap.append(label, body);
      return wrap;
    }));
    sideChatMessages.scrollTop = sideChatMessages.scrollHeight;
  }

  function syncSideChatContactFromForm() {
    const data = Object.fromEntries(new FormData(form));
    if (sideChatName && !sideChatName.value.trim() && data.name) sideChatName.value = String(data.name).trim();
    if (sideChatEmail && !sideChatEmail.value.trim() && data.email) sideChatEmail.value = String(data.email).trim();
    if (sideChatPhone && !sideChatPhone.value.trim() && data.phone) sideChatPhone.value = String(data.phone).trim();
    if (sideChatContact) {
      sideChatContact.style.display = sideChatRef ? 'none' : 'grid';
    }
  }

  function openSideChatPopup() {
    if (!sideChatPopup) return;
    syncSideChatContactFromForm();
    sideChatPopup.hidden = false;
    sideChatPopup.style.display = 'flex';
    if (sideChatLauncher) sideChatLauncher.style.display = 'none';
    if (!sideChatLastTranscript) renderSideChatMessages([]);
    if (sideChatRef && sideChatToken) {
      pollSideChatMessages();
      if (!sideChatPollTimer) sideChatPollTimer = setInterval(pollSideChatMessages, 4000);
    }
    setTimeout(() => {
      if (!sideChatRef && sideChatName && !sideChatName.value.trim()) sideChatName.focus();
      else if (!sideChatRef && sideChatEmail && !sideChatEmail.value.trim()) sideChatEmail.focus();
      else sideChatInput?.focus();
    }, 50);
  }

  function closeSideChatPopup() {
    if (!sideChatPopup) return;
    sideChatPopup.hidden = true;
    sideChatPopup.style.display = 'none';
    if (sideChatLauncher) sideChatLauncher.style.display = 'inline-flex';
    if (sideChatPollTimer) { clearInterval(sideChatPollTimer); sideChatPollTimer = null; }
  }

  async function pollSideChatMessages() {
    if (!sideChatRef || !sideChatToken || sideChatPopup?.hidden) return;
    try {
      const res = await fetch('/api/public/customer-chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: sideChatRef, token: sideChatToken, action: 'read' })
      });
      const json = await res.json().catch(() => ({}));
      if (res.ok && Array.isArray(json.messages)) {
        renderSideChatMessages(json.messages);
      }
    } catch (_) {}
  }

  async function sendSideChatMessage(textOverride) {
    if (sideChatBusy) return;
    syncSideChatContactFromForm();
    const messageText = (textOverride !== undefined ? textOverride : (sideChatInput?.value || '')).trim();
    const data = Object.fromEntries(new FormData(form));
    const name = (sideChatName?.value || data.name || '').trim();
    const email = (sideChatEmail?.value || data.email || '').trim();
    const phone = (sideChatPhone?.value || data.phone || '').trim();

    if (!sideChatRef) {
      if (!name || !email || !email.includes('@')) {
        setSideChatStatus('Enter your name and email above so Dispatch can reply directly.', true);
        if (!name) sideChatName?.focus(); else sideChatEmail?.focus();
        return;
      }
    } else if (!messageText) {
      return;
    }

    sideChatBusy = true;
    if (sideChatSend) sideChatSend.disabled = true;
    if (enquiryBtn) enquiryBtn.disabled = true;
    setSideChatStatus(sideChatRef ? 'Sending message to Dispatch…' : 'Connecting your booking enquiry to Dispatch (no payment taken)…');

    try {
      if (!sideChatRef) {
        const pVal = getAddressVal('booking-pickup');
        const dVal = getAddressVal('booking-destination');
        const isHourly = data.serviceType === 'Hourly chauffeur service';
        const flightNo = form.querySelector('#booking-flight')?.value || '';
        const q = currentQuote();
        const enquiryPayload = {
          customer_name: name,
          customer_email: email,
          customer_phone: phone,
          service_type: quoteSpec().service,
          hours: Number(quoteSpec().hours || 0),
          stops: stops.values(),
          pickup_address: pVal || 'Not specified',
          dropoff_address: dVal || (isHourly ? 'As directed' : 'Not specified'),
          pickup_datetime: (data.datetime || '').replace('T', ' '),
          vehicle_class: data.vehicle === 'Mercedes-Benz S-Class' ? 'mercedes_s_class' : data.vehicle === 'Mercedes-Benz V-Class' ? 'mercedes_v_class' : data.vehicle === 'Range Rover Autobiography Long Wheelbase' ? 'range_rover_autobiography' : (data.vehicle || 'mercedes_s_class'),
          vehicle: data.vehicle || '',
          passenger_count: parseInt(data.passengers, 10) || 1,
          large_cases: parseInt(data.largeCases || 0, 10) || 0,
          medium_cases: 0,
          flight_number: flightNo,
          special_requests: bookingRequests(),
          question: messageText,
          fare_amount: q ? Number(q.base_fare || 0) : 0,
          vat_amount: q ? Number(q.vat_amount || 0) : 0,
          total_fare: q ? Number(q.total_fare || 0) : 0,
          parking_fee: q ? Number(q.parking_fee || 0) : 0,
          airport_dropoff_fee: q ? Number(q.dropoff_fee || 0) : 0,
          congestion_charge: q ? Number(q.congestion_charge || 0) : 0,
          estimated_distance_mi: journeyDistanceMiles || 0,
          estimated_duration_min: journeyDurationMinutes || 0
        };
        const res = await fetch('/api/public/booking-enquiry', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(enquiryPayload),
          signal: AbortSignal.timeout(18000)
        });
        const jsonRes = await res.json().catch(() => ({}));
        if (!res.ok || !jsonRes.success) {
          throw Error(jsonRes.error || 'Could not send your enquiry right now.');
        }
        sideChatRef = jsonRes.reference || '';
        sideChatToken = jsonRes.chat_token || '';
        if (sideChatSubtitle) sideChatSubtitle.textContent = `Ref ${sideChatRef} · Unpaid enquiry — live chat active`;
        if (sideChatContact) sideChatContact.style.display = 'none';
        if (sideChatInput) sideChatInput.value = '';
        if (enquiryQuestionInput) enquiryQuestionInput.value = '';
        setSideChatStatus(`Enquiry ${sideChatRef} sent to Dispatch (no payment taken). Stay right here for live replies.`);
        await pollSideChatMessages();
        if (!sideChatPollTimer) sideChatPollTimer = setInterval(pollSideChatMessages, 4000);
      } else {
        const res = await fetch('/api/public/customer-chat', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ code: sideChatRef, token: sideChatToken, action: 'send', message: messageText }),
          signal: AbortSignal.timeout(15000)
        });
        const jsonRes = await res.json().catch(() => ({}));
        if (!res.ok) throw Error(jsonRes.error || 'Could not send your message right now.');
        if (sideChatInput) sideChatInput.value = '';
        if (Array.isArray(jsonRes.messages)) renderSideChatMessages(jsonRes.messages);
        setSideChatStatus(`Message sent to Dispatch (${sideChatRef}).`);
      }
    } catch (err) {
      setSideChatStatus(err.message || 'Could not send message right now.', true);
    } finally {
      sideChatBusy = false;
      if (sideChatSend) sideChatSend.disabled = false;
      if (enquiryBtn) enquiryBtn.disabled = false;
    }
  }

  if (sideChatLauncher) sideChatLauncher.addEventListener('click', openSideChatPopup);
  if (sideChatClose) sideChatClose.addEventListener('click', closeSideChatPopup);
  if (sideChatForm) {
    sideChatForm.addEventListener('submit', e => {
      e.preventDefault();
      sendSideChatMessage();
    });
  }
  if (enquiryBtn) {
    enquiryBtn.addEventListener('click', openSideChatPopup);
  }

  // Render Luxury Light On-Screen Confirmation Screen
  function renderSuccessConfirmation(ref, total, data, payload, preauthSuccess = true, corporateBooking = false, manageUrl = null) {
    const root = document.querySelector('#ga-chauffeur-booking-widget');
    if (!root) return;

    const p = getAddressVal('booking-pickup');
    const d = getAddressVal('booking-destination');

    const deferred = payload.service_type === 'Open hours chauffeur service';
    const statusBadgeText = deferred ? '✓ Booking confirmed' : corporateBooking
      ? '✓ Corporate Account — Invoice'
      : (preauthSuccess ? '✓ Card Pre-Authorised' : '✓ Booking Received');

    const whatsappSummary = `https://wa.me/447886622082?text=${encodeURIComponent(
      `Hello GA Chauffeurs, I have completed booking ${ref}:\n• Lead Passenger: ${data.name}\n• Service: ${data.serviceType}\n• Date & Time: ${data.datetime?.replace('T', ' ')}\n• Route: ${p} to ${d}\n• Vehicle: ${data.vehicle}\n• Status: ${corporateBooking ? 'Corporate Account — Invoice (£' + total.toFixed(2) + ')' : (preauthSuccess ? 'Card Pre-Authorised (£' + total.toFixed(2) + ')' : 'Request Pending')}\n\nPlease confirm chauffeur allocation.`
    )}`;

    root.innerHTML = `
      <div style="background: #ffffff; border: 1px solid #c9b894; border-radius: 8px; padding: 40px 32px; color: #171c1c; text-align: left; max-width: 760px; margin: 0 auto; box-shadow: 0 20px 45px rgba(0,0,0,0.08);">
        <div style="display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid #e2e8f0; padding-bottom: 20px; margin-bottom: 24px;">
          <div>
            <span style="font-family: Georgia, serif; font-size: 32px; letter-spacing: -3px; color: #171c1c;">GA</span>
            <span style="font-size: 11px; letter-spacing: .18em; text-transform: uppercase; border-left: 1px solid #cbd5e1; padding-left: 12px; margin-left: 10px; color: #64748b;">Chauffeur Services</span>
          </div>
          <div style="background: #ecfdf5; border: 1px solid #34d399; color: #065f46; font-size: 12px; font-weight: bold; padding: 6px 16px; border-radius: 20px; text-transform: uppercase; letter-spacing: .08em;">
            ${statusBadgeText}
          </div>
        </div>

        <h2 style="font-family: Georgia, serif; font-size: 28px; font-weight: normal; color: #171c1c; margin: 0 0 10px 0;">
          ${preauthSuccess || deferred ? 'Booking Confirmed' : 'Booking Request Received'}: <span style="color: #c9b894; font-weight: 600;">${ref}</span>
        </h2>
        <p style="color: #475569; font-size: 15px; margin: 0 0 24px 0; line-height: 1.6;">
          ${deferred ? 'Your final fare will be billed after the journey.' : corporateBooking
            ? `Your corporate account reservation has been confirmed (<strong>£${total.toFixed(2)}</strong>). An executive booking confirmation has been automatically sent to <strong>${data.email}</strong>.`
            : (preauthSuccess
              ? `A credit card pre-authorisation hold of <strong>£${total.toFixed(2)}</strong> has been placed on your card. Your card is only charged after journey completion. An executive confirmation has been dispatched to <strong>${data.email}</strong>.`
              : `Your journey request has been received by GA Operations. We will contact <strong>${data.email}</strong> directly to confirm chauffeur allocation.`)}
        </p>

        <div style="background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 22px; margin-bottom: 24px;">
          <h3 style="font-size: 12px; text-transform: uppercase; letter-spacing: .14em; color: #854d0e; margin: 0 0 14px 0; font-weight: 700;">Journey Itinerary</h3>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 14px; font-size: 14px;">
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Lead Passenger</span><strong>${data.name}</strong></div>
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Contact Phone</span><strong>${data.phone}</strong></div>
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Pickup Date &amp; Time</span><strong>${(data.datetime || '').replace('T', ' at ')}</strong></div>
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Allocated Vehicle</span><strong>${data.vehicle}</strong></div>
            <div style="grid-column: span 2;"><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Pickup Address</span><strong>${p}</strong></div>
            <div style="grid-column: span 2;"><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Drop-off Address</span><strong>${d}</strong></div>
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">Distance &amp; Duration</span><strong>${journeyDistanceMiles.toFixed(1)} miles (~${journeyDurationMinutes} mins)</strong></div>
            <div><span style="color: #64748b; display: block; font-size: 11px; text-transform: uppercase;">${deferred ? 'Billing' : corporateBooking ? 'Total Corporate Invoice' : (preauthSuccess ? 'Total Pre-Authorised Hold' : 'Estimated Journey Total — payment pending')}</span><strong style="color: #854d0e; font-size: 16px;">${deferred ? 'After the journey' : '£' + total.toFixed(2)}</strong></div>
          </div>
        </div>

        <div style="display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 24px;">
          <a href="${whatsappSummary}" target="_blank" rel="noopener" style="display: inline-flex; align-items: center; justify-content: center; gap: 8px; background: #25D366; color: #fff; font-weight: 700; font-size: 14px; padding: 14px 22px; border-radius: 4px; text-decoration: none; box-shadow: 0 4px 15px rgba(37,211,102,0.25);">
            📱 Save to WhatsApp (+44 7886 622082) ↗
          </a>
          <span id="booking-customer-chat"></span>
          <button type="button" onclick="window.print()" style="background: #ffffff; color: #171c1c; border: 1px solid #cbd5e1; font-weight: 600; font-size: 14px; padding: 14px 22px; border-radius: 4px; cursor: pointer;">
            🖨️ Print / Save Receipt
          </button>
        </div>

        <p style="font-size: 12px; color: #64748b; margin: 0; border-top: 1px solid #e2e8f0; padding-top: 14px;">
          GA Chauffeur Services Limited • 1 Glebe Road, Stanmore, Greater London, HA7 4EJ • Direct 24/7 Desk: <a href="tel:+447886622082" style="color: #171c1c; font-weight: 600;">+44 7886 622082</a> • <a href="mailto:enquiries@gachauffeurs.co.uk" style="color: #171c1c; font-weight: 600;">enquiries@gachauffeurs.co.uk</a>
        </p>
      </div>
    `;
    if (typeof manageUrl === 'string' && manageUrl.startsWith('https://dispatch.gachauffeurs.co.uk/manage-booking?')) {
      const chatLink = document.createElement('a');
      chatLink.className = 'button dark';
      chatLink.href = manageUrl + '#mb-chat';
      chatLink.textContent = 'Chat with Dispatch';
      root.querySelector('#booking-customer-chat').replaceWith(chatLink);
    } else {
      root.querySelector('#booking-customer-chat').remove();
    }

  }

  // Load Google Maps API or fallback
  if (window.google && window.google.maps) {
    initGoogleMap();
  } else {
    window.addEventListener('load', () => {
      setTimeout(initGoogleMap, 300);
    });
  }

  // Initialize
  syncDateTime();
  const initialServiceQuery = query.get('service') || '';
  if (initialServiceQuery === 'Hourly chauffeur service' && hourlyToggle) {
    hourlyToggle.checked = true;
  } else if (initialServiceQuery === 'Private aviation' && aviationPanel) {
    privateJetManuallyOpened = true;
    aviationPanel.hidden = false;
    if (privateJetToggle) privateJetToggle.textContent = 'Hide private jet terminals ▴';
    loadAviationLocations();
  }
  onServiceChange(false);
  if (query.has('pickup')) {
    const pVal = (query.get('pickup') || '').trim();
    const pEl = document.querySelector('#booking-pickup');
    if (pVal && pEl) {
      pEl.value = pVal;
      pEl.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
  if (query.has('vehicle')) {
    selectVehicle(query.get('vehicle'));
  } else {
    selectVehicle('');
  }
  setStep(1);
})();
