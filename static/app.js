/**
 * GA CHAUFFEUR SERVICES LIMITED - SIMPLIFIED DISPATCH CONTROLLER
 * Website: gachauffeurs.co.uk
 * Focused on speed, extreme simplicity, and high-contrast luxury styling
 */

const App = {
  bookings: [],
  chauffeurs: [],
  confirmations: [],
  corporateAccounts: [],
  invoiceClients: [],
  outboxFilter: 'ALL',
  driverMessages: [],
  activeCommsChauffeurId: '',
  activeFilter: 'ACTIVE',
  jobSort: 'pickup',
  viewMode: 'GRID',
  allocatingJobId: null,
  activeDriverCarId: 'GA-CHF-01',
  expandedBookingIds: new Set(),
  expandedFleetIds: new Set(),
  audioEnabled: true,
  audioCtx: null,
  initialLoadDone: false,
  knownBookingIds: new Set(),
  knownBookingDetails: new Map(),
  knownBookingStatuses: new Map(),
  dismissedArrivalBanners: new Set(),
  pendingAlerts: [],
  urgentBookings: [],
  alertTimer: null,
  currentUser: { username: 'admin', display_name: 'Admin', role: 'admin' },
  delayAlerts: [],
  dismissedDelayAlerts: new Map(),
  lastDelayRingAt: 0,
  highlightedBookingId: null,
  highlightedChauffeurId: null,
  pendingLiveFocus: null
};

(function checkAdminRedirectNotice() {
  try {
    const params = new URLSearchParams(window.location.search);
    if (params.get('admin_required') === '1') {
      params.delete('admin_required');
      const clean = params.toString();
      window.history.replaceState({}, document.title, window.location.pathname + (clean ? '?' + clean : ''));
      window.addEventListener('DOMContentLoaded', () => {
        if (typeof showToast === 'function') showToast('Admin login is required to view Invoices and Reports.');
      });
    }
  } catch (_) {}
})();

function isAdminUser() {
  return !App.currentUser || App.currentUser.role === 'admin';
}

function applyAdminRoleVisibility() {
  const admin = isAdminUser();
  document.querySelectorAll('[data-admin-only="1"]').forEach(el => {
    el.hidden = !admin;
    el.style.display = admin ? '' : 'none';
  });
  const pill = document.getElementById('dispatch-user-pill');
  if (pill && App.currentUser) {
    pill.hidden = false;
    const roleLabel = admin ? 'Admin' : 'Staff';
    const name = App.currentUser.display_name || App.currentUser.username || roleLabel;
    pill.textContent = `👤 ${name} (${roleLabel})`;
  }
}

function checkEmailTrackingEvents(events) {
  if (!Array.isArray(events)) return;
  if (!App._emailEventsBootstrapped) {
    App._seenEmailEvents = new Map();
    for (const ev of events) {
      const key = `${ev.tracking_token}:${ev.delivery_status}:${ev.open_count || 0}`;
      App._seenEmailEvents.set(ev.tracking_token, key);
    }
    App._emailEventsBootstrapped = true;
    return;
  }
  for (const ev of events) {
    const key = `${ev.tracking_token}:${ev.delivery_status}:${ev.open_count || 0}`;
    if (App._seenEmailEvents.get(ev.tracking_token) === key) continue;
    App._seenEmailEvents.set(ev.tracking_token, key);
    const kind = ev.category === 'INVOICE' ? 'Invoice' : (ev.category === 'ARRIVAL' ? 'Arrival email' : 'Email');
    let msg = '';
    if (ev.delivery_status === 'OPENED') {
      msg = `👁️ ${kind} ${ev.reference || ''} opened by ${ev.recipient}` + ((ev.open_count || 0) > 1 ? ` (${ev.open_count}×)` : '');
    } else if (ev.delivery_status === 'DELIVERED') {
      msg = `✅ ${kind} ${ev.reference || ''} delivered to ${ev.recipient}`;
    } else if (ev.delivery_status === 'BOUNCED') {
      msg = `❌ ${kind} ${ev.reference || ''} bounced for ${ev.recipient}`;
    }
    if (msg) {
      showToast(msg);
      try { if (App.audioEnabled && typeof playStatusBlipSound === 'function') playStatusBlipSound(); } catch (_) {}
      try {
        window.webkit?.messageHandlers?.dispatchAlerts?.postMessage({ email: true, title: kind + ' update', body: msg });
      } catch (_) {}
    }
  }
}

function computeClashingBookings(bookings) {
  const active = (bookings || []).filter(b => !['COMPLETED', 'CANCELLED', 'DELETED'].includes(b.status));
  const parsed = active.map(b => {
    const startDt = parsePickupDate(b.pickup_datetime);
    if (!startDt) return null;
    const startMs = startDt.getTime();
    const durMin = Math.max(
      Number(b.hours_booked || 0) > 0 ? Number(b.hours_booked) * 60 : 0,
      Number(b.estimated_duration_min || 0),
      60
    );
    const dayKey = String(b.pickup_datetime || '').slice(0, 10);
    return { b, startMs, endMs: startMs + durMin * 60000, dayKey };
  }).filter(Boolean);

  const clashMap = new Map();
  for (let i = 0; i < parsed.length; i++) {
    for (let j = i + 1; j < parsed.length; j++) {
      const a = parsed[i];
      const c = parsed[j];
      if (a.dayKey !== c.dayKey) continue;
      const sameWindow = Math.abs(a.startMs - c.startMs) < 60 * 60000 || (a.startMs < c.endMs && c.startMs < a.endMs);
      if (sameWindow) {
        if (!clashMap.has(a.b.id)) clashMap.set(a.b.id, []);
        if (!clashMap.has(c.b.id)) clashMap.set(c.b.id, []);
        clashMap.get(a.b.id).push(c.b);
        clashMap.get(c.b.id).push(a.b);
      }
    }
  }
  return clashMap;
}

// Clear legacy page-readable credentials; authentication now uses HttpOnly cookies.
(function () {
 try {
  ['ga_dispatch_saved_pass','ga_dispatch_saved_token','ga_dispatch_saved_user'].forEach(k=>localStorage.removeItem(k));
  const url=new URL(location.href);url.searchParams.delete('saved_token');url.searchParams.delete('auth_token');
  history.replaceState({},'',url.pathname+url.search+url.hash);
 } catch (_) {}
})();

// ============================================================================
// WEB AUDIO API NOTIFICATION SYNTHESIZER (New Booking + 2h Warning + 1h Alarm)
// ============================================================================
function getAudioCtx() {
  if (!App.audioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (Ctx) App.audioCtx = new Ctx();
  }
  if (App.audioCtx && App.audioCtx.state === 'suspended') {
    App.audioCtx.resume().catch(() => {});
  }
  return App.audioCtx;
}

window.addEventListener('click', () => getAudioCtx(), { once: true });

function playSynthTone(freq, offsetSec, durationSec, type = 'sine', peakGain = 0.22) {
  if (!App.audioEnabled) return;
  const ctx = getAudioCtx();
  if (!ctx) return;
  const start = ctx.currentTime + offsetSec;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, start);
  gain.gain.setValueAtTime(0.001, start);
  gain.gain.exponentialRampToValueAtTime(peakGain, start + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, start + durationSec);
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start(start);
  osc.stop(start + durationSec + 0.02);
}

function playNewBookingSound() {
  if (!App.audioEnabled) return;
  playSynthTone(523.25, 0.00, 0.28, 'triangle', 0.25); // C5
  playSynthTone(659.25, 0.14, 0.28, 'triangle', 0.25); // E5
  playSynthTone(783.99, 0.28, 0.45, 'triangle', 0.28); // G5
  playSynthTone(1046.50, 0.44, 0.65, 'sine', 0.24);    // C6
}

function playTwoHourWarningSound() {
  if (!App.audioEnabled) return;
  playSynthTone(440.00, 0.00, 0.22, 'sine', 0.24);
  playSynthTone(587.33, 0.20, 0.35, 'triangle', 0.26);
  playSynthTone(440.00, 0.50, 0.22, 'sine', 0.24);
  playSynthTone(587.33, 0.70, 0.40, 'triangle', 0.26);
}

function playOneHourUrgentSound() {
  if (!App.audioEnabled) return;
  playSynthTone(880.00, 0.00, 0.16, 'sawtooth', 0.18);
  playSynthTone(659.25, 0.18, 0.16, 'sawtooth', 0.18);
  playSynthTone(880.00, 0.36, 0.16, 'sawtooth', 0.20);
  playSynthTone(659.25, 0.54, 0.16, 'sawtooth', 0.20);
  playSynthTone(987.77, 0.74, 0.38, 'triangle', 0.28);
}

function playStatusBlipSound() {
  if (!App.audioEnabled) return;
  playSynthTone(587.33, 0.00, 0.14, 'sine', 0.15);
  playSynthTone(880.00, 0.12, 0.24, 'sine', 0.16);
}

function toggleAudioAlerts() {
  App.audioEnabled = !App.audioEnabled;
  const btn = document.getElementById('btn-sound-toggle');
  if (btn) {
    if (App.audioEnabled) {
      btn.textContent = '🔊 Alerts ON';
      btn.style.borderColor = '#10b981';
      btn.style.color = '#34d399';
      playStatusBlipSound();
      showToast('🔊 Audio Alerts Enabled (New Booking + 2h/1h Unallocated Warnings)');
    } else {
      btn.textContent = '🔇 Alerts Muted';
      btn.style.borderColor = '#475569';
      btn.style.color = '#94a3b8';
      showToast('🔇 Audio Alerts Muted');
    }
  }
  updateDispatchAlarm();
}

function filterJobsUrgent() {
  switchTab('jobs');
  const search = document.getElementById('jobs-search-input');
  if (search) search.value = '';
  App.activeFilter = 'URGENT';
  document.querySelectorAll('.pill-btn').forEach(b => {
    b.classList.toggle('active', b.getAttribute('data-filter') === 'URGENT');
  });
  renderJobsList();
  document.getElementById(App.viewMode === 'GRID' ? 'cds-table-container' : 'jobs-list-container')?.scrollIntoView({block: 'start'});
}

function showUrgentBooking(booking) {
  if (!App.bookings.some(row => row.id === booking.id)) {
    return openBookingLog(booking.id || booking.confirmation_code);
  }
  switchTab('jobs');
  const filter = booking.status === 'DELETED' ? 'DELETED' : 'ALL';
  document.querySelector(`.pill-btn[data-filter="${filter}"]`)?.click();
  const search = document.getElementById('jobs-search-input');
  if (search) search.value = booking.confirmation_code || booking.id;
  setJobsViewMode('GRID');
  App.expandedBookingIds.add(booking.id);
  renderJobsList();
  const control = Array.from(document.querySelectorAll('.dispatch-expand-button'))
    .find(button => button.textContent.includes(booking.confirmation_code || booking.id));
  if (control) {
    control.scrollIntoView({block: 'center'});
    control.focus({preventScroll: true});
  } else {
    return openBookingLog(booking.id || booking.confirmation_code);
  }
}

function parsePickupDate(dtStr) {
  if (!dtStr) return null;
  const clean = String(dtStr).trim().replace(' ', 'T');
  const d = new Date(clean);
  if (!isNaN(d.getTime())) return d;
  const fallback = new Date(dtStr);
  return isNaN(fallback.getTime()) ? null : fallback;
}

function getMinutesUntilPickup(dtStr) {
  const d = parsePickupDate(dtStr);
  if (!d) return null;
  return Math.ceil((d.getTime() - Date.now()) / 60000);
}

function isBookingUnallocated(b) {
  if (!b || ['COMPLETED', 'CANCELLED', 'DELETED'].includes(b.status)) return false;
  return !b.chauffeur_id;
}

function getBookingUrgency(b) {
  if (!isBookingUnallocated(b)) return null;
  const mins = getMinutesUntilPickup(b.pickup_datetime);
  if (mins === null || mins <= -120) return null;
  if (mins <= 60) return 'CRITICAL_1H';
  if (mins > 60 && mins <= (b.allocation_notice_hours || 2) * 60) return 'WARNING_2H';
  return null;
}

function bookingDetailsSignature(booking) {
  return JSON.stringify([
    booking.pickup_datetime, booking.pickup_address, booking.dropoff_address,
    booking.vehicle_class, booking.customer_name, booking.customer_phone,
    booking.customer_email, booking.flight_number, booking.passenger_count,
    booking.luggage_count, booking.fare_amount, booking.special_requests,
    booking.pending_amendment
  ]);
}

function normalizeDispatchWhatsAppPhone(rawPhone) {
  const text = String(rawPhone || '').trim();
  if (!text) return '';
  const hasPlus = text.startsWith('+');
  let digits = text.replace(/[^0-9]/g, '');
  if (!digits) return '';
  if (digits.startsWith('00')) digits = digits.slice(2);
  else if (!hasPlus && digits.startsWith('0')) digits = '44' + digits.slice(1);
  if (digits.startsWith('440') && digits.length >= 12) digits = '44' + digits.slice(3);
  return (digits.length >= 8 && digits.length <= 15) ? digits : '';
}

function buildArrivalWhatsAppInfo(booking) {
  const waDigits = normalizeDispatchWhatsAppPhone(booking.customer_phone);
  const ch = (App.chauffeurs || []).find(c => c.id === booking.chauffeur_id);
  const chNameFull = booking.chauffeur_name || (ch && ch.name) || 'Your chauffeur';
  const chFirst = String(chNameFull).trim().split(/\s+/)[0] || 'Your chauffeur';
  const chPhone = (ch && ch.phone) || '+44 7886 622082';
  const plate = booking.assigned_vehicle_plate || booking.license_plate || (ch && ch.license_plate) || '';
  const model = booking.assigned_vehicle_model || booking.vehicle_model || (ch && ch.vehicle_model) || formatVehTierLabel(booking.vehicle_class);
  const vehLine = plate && !String(model).toLowerCase().includes(String(plate).toLowerCase())
    ? `${model} (${plate})` : model;
  const pickup = booking.pickup_address || '';
  const text = [
    `Dear ${booking.customer_name || 'Passenger'},`,
    '',
    `Your GA Chauffeur has arrived for booking ${booking.confirmation_code || booking.id}.`,
    `Pickup: ${pickup}`,
    `Chauffeur: ${chFirst}`,
    `Vehicle: ${vehLine}`,
    `Chauffeur mobile: ${chPhone}`,
    '',
    'Please contact us should you require any further assistance.'
  ].join('\n');
  return {
    digits: waDigits,
    text,
    url: waDigits ? `https://wa.me/${waDigits}?text=${encodeURIComponent(text)}` : ''
  };
}

window.dismissArrivalWhatsAppBanner = function(bookingId) {
  App.dismissedArrivalBanners.add(String(bookingId));
  renderArrivedWhatsAppBanner(App.bookings || []);
};

window.openArrivalWhatsAppForBooking = function(bookingId) {
  const b = (App.bookings || []).find(row => row.id === bookingId);
  if (!b) return;
  const info = buildArrivalWhatsAppInfo(b);
  if (!info.url) {
    showToast('This booking does not have a valid passenger mobile number for WhatsApp.');
    return;
  }
  window.open(info.url, '_blank', 'noopener');
};

function renderArrivedWhatsAppBanner(bookings) {
  const banner = document.getElementById('arrived-whatsapp-banner');
  const listEl = document.getElementById('arrived-banner-list');
  if (!banner || !listEl) return;
  const arrivedJobs = (bookings || []).filter(
    b => b.status === 'ARRIVED' && !App.dismissedArrivalBanners.has(String(b.id))
  );
  if (!arrivedJobs.length) {
    banner.style.display = 'none';
    listEl.innerHTML = '';
    return;
  }
  banner.style.display = 'flex';
  listEl.innerHTML = arrivedJobs.map(b => {
    const wa = buildArrivalWhatsAppInfo(b);
    const chLabel = b.chauffeur_name ? `${escapeHtml(b.chauffeur_name)} has arrived` : 'Chauffeur has arrived';
    const waBtn = wa.url
      ? `<a href="${wa.url}" target="_blank" rel="noopener" style="display:inline-flex;align-items:center;gap:5px;padding:6px 12px;border-radius:6px;background:#25D366;color:#052e16;font-weight:800;font-size:12px;text-decoration:none;white-space:nowrap;">💬 Send Arrival via WhatsApp</a>`
      : `<span style="font-size:11.5px;color:#fde68a;">No passenger mobile on booking</span>`;
    return `
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:13px;">
        <span><strong style="color:#86efac;">${chLabel}</strong> · <span style="font-family:monospace;color:#fde68a;font-weight:700;">${escapeHtml(b.confirmation_code)}</span> (${escapeHtml(b.customer_name)})</span>
        ${waBtn}
        <button type="button" class="btn btn-secondary" style="padding:4px 9px;font-size:11px;" onclick="dismissArrivalWhatsAppBanner('${escapeHtml(b.id)}')">Dismiss</button>
      </div>
    `;
  }).join('');
}

function checkLiveNotificationsAndUrgency(newBookings) {
  if (App.initialLoadDone) {
    for (const b of newBookings) {
      if (!App.knownBookingIds.has(b.id)) {
        playNewBookingSound();
        showToast(`🔔 NEW BOOKING ${b.confirmation_code}: ${b.customer_name} (${b.pickup_datetime})`);
      } else {
        const prevStatus = App.knownBookingStatuses.get(b.id);
        if (prevStatus && prevStatus !== 'ARRIVED' && b.status === 'ARRIVED') {
          App.dismissedArrivalBanners.delete(String(b.id));
          playStatusBlipSound();
          showToast(`📍 ${b.chauffeur_name || 'Chauffeur'} arrived for ${b.confirmation_code} (${b.customer_name}) — WhatsApp button ready!`);
        } else if (App.knownBookingDetails.get(b.id) !== bookingDetailsSignature(b)) {
          playStatusBlipSound();
          showToast(`Booking updated ${b.confirmation_code}`);
        }
      }
    }
  }

  App.knownBookingIds = new Set(newBookings.map(b => b.id));
  App.knownBookingDetails = new Map(newBookings.map(b => [b.id, bookingDetailsSignature(b)]));
  App.knownBookingStatuses = new Map(newBookings.map(b => [b.id, b.status]));
  App.initialLoadDone = true;
  renderArrivedWhatsAppBanner(newBookings);

  const allUrgent = newBookings.filter(b => getBookingUrgency(b)).map(b => ({
    b, mins: getMinutesUntilPickup(b.pickup_datetime)
  }));
  App.urgentBookings = allUrgent;
  updateDispatchAlarm();

  const banner = document.getElementById('urgent-unallocated-banner');
  const titleEl = document.getElementById('urgent-banner-title');
  const detailsEl = document.getElementById('urgent-banner-details');
  if (banner && titleEl && detailsEl) {
    if (allUrgent.length > 0) {
      banner.style.display = 'flex';
      titleEl.textContent = `Urgent allocation required · ${allUrgent.length} ${allUrgent.length === 1 ? "booking" : "bookings"}`;
      detailsEl.replaceChildren(...allUrgent.map(({b, mins}) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-secondary';
        button.textContent = `${b.confirmation_code} (${b.customer_name} · ${mins >= 0 ? 'in ' + mins + 'm' : Math.abs(mins) + 'm overdue'})`;
        button.addEventListener('click', () => showUrgentBooking(b));
        return button;
      }));
    } else {
      banner.style.display = 'none';
    }
  }

  const unallocCountEl = document.getElementById('count-unallocated');
  const urgentCountEl = document.getElementById('count-urgent');
  const historyCountEl = document.getElementById('count-history');
  if (unallocCountEl) {
    unallocCountEl.textContent = newBookings.filter(b => isBookingUnallocated(b)).length;
  }
  if (urgentCountEl) {
    urgentCountEl.textContent = allUrgent.length;
  }
  if (historyCountEl) {
    historyCountEl.textContent = newBookings.filter(b => b.status === 'COMPLETED' || b.status === 'CANCELLED').length;
  }
}

function setJobsViewMode(mode) {
  App.viewMode = mode;
  const gridBtn = document.getElementById('btn-view-grid');
  const cardsBtn = document.getElementById('btn-view-cards');
  const gridWrap = document.getElementById('cds-table-container');
  const cardsWrap = document.getElementById('jobs-list-container');
  if (gridBtn) gridBtn.classList.toggle('active', mode === 'GRID');
  if (cardsBtn) cardsBtn.classList.toggle('active', mode === 'CARDS');
  if (gridWrap) gridWrap.style.display = mode === 'GRID' ? 'block' : 'none';
  if (cardsWrap) cardsWrap.style.display = mode === 'CARDS' ? 'flex' : 'none';
}

function hydrateFromLocalCache() {
  try {
    const raw = localStorage.getItem('ga_dispatch_instant_cache_v1');
    if (!raw) return;
    const cached = JSON.parse(raw);
    if (cached && Array.isArray(cached.bookings)) {
      App.bookings = cached.bookings;
      App.chauffeurs = cached.chauffeurs || [];
      App.confirmations = cached.confirmations || [];
      App.corporateAccounts = cached.corporateAccounts || [];
      App.invoiceClients = cached.invoiceClients || [];
      updateTopCarCards();
      populateDriverSelectDropdown();
      populateClientSelectDropdown();
      renderJobsList();
      renderFleetThinTable();
      renderOutboxTable();
      renderCorporateAccounts();
      renderDriverView();
    }
  } catch (_) {}
}

function saveToLocalCache() {
  try {
    localStorage.setItem('ga_dispatch_instant_cache_v1', JSON.stringify({
      bookings: App.bookings,
      chauffeurs: App.chauffeurs,
      confirmations: App.confirmations,
      corporateAccounts: App.corporateAccounts
    }));
  } catch (_) {}
}

document.addEventListener('DOMContentLoaded', () => {
  initTabs();
  initForm();
  initSearch();
  setJobsViewMode(App.viewMode);
  // Render cached snapshot in 0ms so the screen is NEVER blank on startup
  hydrateFromLocalCache();
  loadData();
  enableDispatchPush(document.getElementById('dispatch-phone-push'), true);

  // Close any open modal on Escape key
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      document.querySelectorAll('.modal-backdrop').forEach(m => { m.style.display = 'none'; });
    }
  });

  // Auto-refresh every 4 seconds while visible (SSE handles instant push updates)
  setInterval(() => {
    if (!document.hidden) loadData();
  }, 4000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) {
    loadData();
    enableDispatchPush(document.getElementById('dispatch-phone-push'), true);
  } });
});

// Tab Switching
function initTabs() {
  document.querySelectorAll('.simple-tab-btn, .m-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const tab = btn.getAttribute('data-tab');
      switchTab(tab);
    });
  });

  const quickNewBtn = document.getElementById('btn-quick-new-job');
  if (quickNewBtn) {
    quickNewBtn.addEventListener('click', () => switchTab('new-booking'));
  }
}

function switchTab(tabId) {
  if (tabId !== 'jobs') closeLiveTracking(false);
  document.querySelectorAll('.simple-tab-btn').forEach(b => {
    b.classList.toggle('active', b.getAttribute('data-tab') === tabId);
  });
  document.querySelectorAll('.m-btn').forEach(b => {
    b.classList.toggle('active', b.getAttribute('data-tab') === tabId);
  });
  document.querySelectorAll('.tab-content').forEach(pane => {
    pane.classList.toggle('active', pane.id === `pane-${tabId}`);
  });

  if (tabId === 'driver-mode') {
    renderDriverView();
  } else if (tabId === 'fleet') {
    renderFleetThinTable();
  } else if (tabId === 'corporate') {
    renderCorporateAccounts();
  }
}

// Fetch all data from backend in a single fast request (/api/bootstrap)
let loadDataInFlight = false;
async function loadData() {
  if (loadDataInFlight) return;
  loadDataInFlight = true;
  try {
    const res = await fetch('/api/bootstrap');
    if (res.ok) {
      const data = await res.json();
      App.bookings = data.bookings || [];
      App.chauffeurs = data.chauffeurs || [];
      App.confirmations = data.confirmations || [];
      App.corporateAccounts = data.corporate_accounts || [];
      App.invoiceClients = data.invoice_clients || [];
      App.driverMessages = data.driver_messages || [];
      App.pendingAlerts = data.pending_alerts || [];
      App.delayAlerts = [];
      App.queuedEmails = data.queued_emails || [];
      if (data.current_user) App.currentUser = data.current_user;
      applyAdminRoleVisibility();
      checkEmailTrackingEvents(data.recent_email_events || []);
      renderEmailUndoBar();
      enableDispatchPush(document.getElementById('dispatch-phone-push'), true);
      updateCustomerUnread(data.unread_customer_messages || 0);
    } else {
      const [bRes, cRes, confRes] = await Promise.all([
        fetch('/api/bookings?status=ALL'),
        fetch('/api/chauffeurs'),
        fetch('/api/confirmations')
      ]);
      const bData = await bRes.json();
      const cData = await cRes.json();
      const confData = await confRes.json();
      App.bookings = bData.bookings || [];
      App.chauffeurs = cData.chauffeurs || [];
      App.confirmations = confData.confirmations || [];
    }

    saveToLocalCache();
    checkLiveNotificationsAndUrgency(App.bookings);
    checkIncomingDriverMessages(App.driverMessages);
    updateTopCarCards();
    populateDriverSelectDropdown();
    populateClientSelectDropdown();
    renderJobsList();
    renderFleetThinTable();
    renderOutboxTable();
    renderCorporateAccounts();
    renderDriverView();
    if (document.getElementById('modal-customer-chat')?.style.display === 'flex') refreshCustomerChat();
    if (document.getElementById('modal-driver-comms')?.style.display === 'flex') {
      renderDriverCommsModal();
    }
  } catch (err) {
    console.warn('Sync note:', err);
  } finally {
    loadDataInFlight = false;
  }
}

function populateDriverSelectDropdown() {
  const sel = document.getElementById('driver-car-select');
  if (!sel || App.chauffeurs.length === 0) return;
  const cur = sel.value || App.activeDriverCarId;
  sel.innerHTML = App.chauffeurs.map(ch =>
    `<option value="${escapeHtml(ch.id)}" ${ch.id === cur ? 'selected' : ''}>${escapeHtml(ch.name)} • ${escapeHtml(ch.vehicle_model)} [${escapeHtml(ch.license_plate)}]</option>`
  ).join('');
  if (!App.chauffeurs.some(c => c.id === App.activeDriverCarId)) {
    App.activeDriverCarId = App.chauffeurs[0].id;
  }
}

let lastClientSelectSig = '';
function populateClientSelectDropdown() {
  const sel = document.getElementById('f-client-select');
  if (!sel) return;
  const corps = (App.corporateAccounts || []).filter(c => c.active !== 0 && c.email);
  const clients = (App.invoiceClients || []).filter(c => c.name || c.email);
  const sig = JSON.stringify([corps.map(c => [c.company_name, c.contact_name, c.email]), clients.map(c => [c.id, c.name, c.email])]);
  if (sig === lastClientSelectSig) return;
  lastClientSelectSig = sig;
  const currentVal = sel.value;
  const corpEmails = new Set(corps.map(c => String(c.email || '').trim().toLowerCase()));
  let html = '<option value="">— Enter new passenger details below —</option>';
  if (corps.length) {
    html += '<optgroup label="Corporate Accounts (Auto-Grouped Invoicing)">';
    corps.forEach((c, idx) => {
      const label = [c.company_name, c.contact_name && c.contact_name !== c.company_name ? c.contact_name : '', c.email ? `(${c.email})` : ''].filter(Boolean).join(' · ');
      html += `<option value="corp:${idx}">${escapeHtml(label)}</option>`;
    });
    html += '</optgroup>';
  }
  if (clients.length) {
    html += '<optgroup label="Saved Clients">';
    clients.forEach((c) => {
      const isCorp = c.email && corpEmails.has(String(c.email).trim().toLowerCase());
      const label = [c.name, c.email ? `(${c.email})` : '', isCorp ? '[Corporate]' : ''].filter(Boolean).join(' ');
      html += `<option value="client:${c.id}">${escapeHtml(label)}</option>`;
    });
    html += '</optgroup>';
  }
  sel.innerHTML = html;
  if (currentVal) sel.value = currentVal;
}

function updateNewBookingCorporateDetection() {
  const emailEl = document.getElementById('f-email');
  const corpNameEl = document.getElementById('f-corporate-invoice-name');
  const badge = document.getElementById('f-corporate-detected');
  if (!emailEl || !badge) return;
  const em = String(emailEl.value || '').trim().toLowerCase();
  const match = em ? (App.corporateAccounts || []).find(c => c.active !== 0 && String(c.email || '').trim().toLowerCase() === em) : null;
  if (match) {
    if (corpNameEl && (!corpNameEl.value.trim() || corpNameEl.dataset.autoFilled === '1')) {
      corpNameEl.value = match.company_name || match.contact_name || '';
      corpNameEl.dataset.autoFilled = '1';
    }
    badge.style.display = 'block';
    badge.textContent = `✓ Corporate Account detected (${match.company_name || match.email}) — booking will automatically group onto their open draft invoice.`;
  } else {
    if (corpNameEl && corpNameEl.dataset.autoFilled === '1') {
      corpNameEl.value = '';
      delete corpNameEl.dataset.autoFilled;
    }
    badge.style.display = 'none';
    badge.textContent = '';
  }
}

// Update the 3 Top Car Status Cards
function updateTopCarCards() {
  const cars = {
    'GA-CHF-01': document.getElementById('toggle-ch-1'),
    'GA-CHF-02': document.getElementById('toggle-ch-2'),
    'GA-CHF-03': document.getElementById('toggle-ch-3')
  };

  App.chauffeurs.forEach(ch => {
    const btn = cars[ch.id];
    if (btn) {
      const isAvail = ch.status === 'AVAILABLE';
      btn.textContent = isAvail ? 'Available' : 'On Trip';
      btn.className = `status-toggle-btn ${isAvail ? 'available' : 'busy'}`;
    }
  });
}

// Toggle Car Availability
async function toggleCarStatus(carId) {
  const ch = App.chauffeurs.find(c => c.id === carId);
  if (!ch) return;

  const newStatus = ch.status === 'AVAILABLE' ? 'ON_TRIP' : 'AVAILABLE';
  try {
    await fetch('/api/chauffeurs/status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chauffeur_id: carId, status: newStatus })
    });
    showToast(`${ch.vehicle_model} marked as ${newStatus === 'AVAILABLE' ? 'Available' : 'On Trip'}`);
    loadData();
  } catch (err) {}
}

// Search and Filter Handling
function initSearch() {
  document.getElementById('jobs-sort').addEventListener('change', event => {
    App.jobSort = event.target.value;
    renderJobsList();
  });
  document.querySelectorAll('.pill-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.pill-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      App.activeFilter = btn.getAttribute('data-filter');
      renderJobsList();
    });
  });

  const searchInput = document.getElementById('jobs-search-input');
  if (searchInput) {
    searchInput.addEventListener('input', renderJobsList);
  }
}

const pickupMonthFormat = new Intl.DateTimeFormat('en-GB', { month: 'long' });
const pickupShortMonthFormat = new Intl.DateTimeFormat('en-GB', { month: 'short' });

function matchesPickupDate(pickup, query) {
  const date = parsePickupDate(pickup);
  if (!date || !/\d/.test(query)) return false;

  const day = date.getDate();
  const month = date.getMonth() + 1;
  const year = date.getFullYear();
  const twoDigits = number => String(number).padStart(2, '0');
  const numeric = query.match(/^(\d{1,4})[/.-](\d{1,2})(?:[/.-](\d{1,4}))?$/);
  if (numeric) {
    const [, first, second, third] = numeric;
    if (first.length === 4) {
      return year === Number(first) && month === Number(second) &&
        (!third || day === Number(third));
    }
    const queryYear = third?.length === 2 ? year % 100 : year;
    return day === Number(first) && month === Number(second) &&
      (!third || queryYear === Number(third));
  }
  if (/^\d{4}$/.test(query)) return year === Number(query);

  const normalized = query.replace(/\s+/g, ' ');
  return [pickupMonthFormat, pickupShortMonthFormat].some(formatter => {
    const monthName = formatter.format(date).toLowerCase().replace(/\.$/, '');
    return [day, twoDigits(day)].some(value =>
      [`${value} ${monthName}`, `${value} ${monthName} ${year}`].includes(normalized)
    );
  });
}

// Render Jobs List (Both CDS Simple Columns Table & Mobile Cards)
function renderJobsList() {
  const container = document.getElementById('jobs-list-container');
  if (!container) return;

  const query = (document.getElementById('jobs-search-input')?.value || '').trim().toLowerCase();
  const queryClean = query.replace(/[\s\-]/g, '');

  const clashMap = computeClashingBookings(App.bookings);
  App.clashMap = clashMap;
  const clashCountEl = document.getElementById('count-clashes');
  if (clashCountEl) clashCountEl.textContent = String(clashMap.size);

  const filtered = App.bookings.filter(b => {
    if (App.activeFilter === 'DELETED' && b.status !== 'DELETED') return false;
    if (b.status === 'DELETED' && App.activeFilter !== 'DELETED') {
      return Boolean(queryClean && [b.confirmation_code, b.id]
        .some(ref => String(ref || '').toLowerCase().replace(/[\s-]/g, '') === queryClean));
    }
    // When typing in the search bar, search across ALL bookings including History automatically!
    if (query) {
      const refClean = (b.confirmation_code || '').toLowerCase().replace(/[\s\-]/g, '');
      const idClean = (b.id || '').toLowerCase().replace(/[\s\-]/g, '');
      return refClean.includes(queryClean) ||
             idClean.includes(queryClean) ||
             matchesPickupDate(b.pickup_datetime, query) ||
             (b.customer_name || '').toLowerCase().includes(query) ||
             (b.customer_phone || '').toLowerCase().includes(query) ||
             (b.customer_email || '').toLowerCase().includes(query) ||
             (b.pickup_address || '').toLowerCase().includes(query) ||
             (b.dropoff_address || '').toLowerCase().includes(query) ||
             (b.flight_number || '').toLowerCase().includes(query) ||
             (b.chauffeur_name || '').toLowerCase().includes(query);
    }

    // Status Filter (when search bar is empty)
    if (App.activeFilter === 'ACTIVE') {
      if (b.status === 'COMPLETED' || b.status === 'CANCELLED') return false;
    } else if (App.activeFilter === 'PENDING') {
      if (!isBookingUnallocated(b)) return false;
    } else if (App.activeFilter === 'ALLOCATED') {
      if (!b.chauffeur_id || ['COMPLETED', 'CANCELLED'].includes(b.status)) return false;
    } else if (App.activeFilter === 'URGENT') {
      if (!getBookingUrgency(b)) return false;
    } else if (App.activeFilter === 'CLASH') {
      if (!clashMap.has(b.id)) return false;
    } else if (App.activeFilter === 'COMPLETED') {
      if (b.status !== 'COMPLETED' && b.status !== 'CANCELLED') return false;
    }

    return true;
  });

  filtered.sort((a, b) => {
    const reference = String(a.confirmation_code || '').localeCompare(String(b.confirmation_code || ''));
    const first = parsePickupDate(a.pickup_datetime)?.getTime() ?? Infinity;
    const second = parsePickupDate(b.pickup_datetime)?.getTime() ?? Infinity;
    const date = (first - second) || reference;
    if (App.jobSort === 'reference') return reference || date;
    if (App.jobSort === 'name') return String(a.customer_name || '').localeCompare(String(b.customer_name || ''), 'en-GB', { sensitivity: 'base' }) || date;
    if (App.jobSort === 'allocation') return Number(Boolean(b.chauffeur_id)) - Number(Boolean(a.chauffeur_id)) || date;
    return date;
  });

  // Update badge count
  const activeCount = App.bookings.filter(b => !['COMPLETED', 'CANCELLED', 'DELETED'].includes(b.status)).length;
  const badgeEl = document.getElementById('badge-active-count');
  const mBadgeEl = document.getElementById('m-jobs-count');
  if (badgeEl) badgeEl.textContent = activeCount;
  if (mBadgeEl) mBadgeEl.textContent = activeCount;

  // Always update the CDS Simple Columns Table
  renderCdsDispatchTable(filtered);

  if (filtered.length === 0) {
    container.innerHTML = `
      <div style="background: var(--bg-card); border-radius: 12px; padding: 40px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-light);">
        <p style="font-size: 15px; margin-bottom: 12px;">No bookings found under this filter.</p>
        <button class="btn btn-gold" onclick="switchTab('new-booking')">+ Create New Booking</button>
      </div>
    `;
    return;
  }

  container.innerHTML = filtered.map(b => {
    const isCompleted = b.status === 'COMPLETED';
    const isAllocated = !!b.chauffeur_id;
    
    // Live Status Pipeline Stages
    const stages = [
      { key: 'CONFIRMED', action: 'CONFIRMED', label: '✓ Confirmed', match: ['PENDING', 'CONFIRMED', 'ASSIGNED', 'ACCEPTED'] },
      { key: 'EN_ROUTE', action: 'EN_ROUTE_PICKUP', label: '🚗 En Route', match: ['EN_ROUTE'] },
      { key: 'ARRIVED', action: 'ARRIVED', label: '📍 At Pickup', match: ['ARRIVED'] },
      { key: 'ON_BOARD', action: 'ON_BOARD', label: '👥 On Board', match: ['ON_BOARD'] },
      { key: 'NEXT_STOP', action: 'NEXT_STOP', label: '➡️ Next Stop', match: ['NEXT_STOP'] },
      { key: 'COMPLETED', action: 'COMPLETED', label: '🏁 Complete', match: ['COMPLETED'] }
    ];

    const stageButtonsHtml = stages.map(st => {
      const isCurrent = st.match.includes(b.status);
      return `<button type="button" onclick="triggerAction('${b.id}', '${st.action}')" style="padding: 6px 10px; border-radius: 6px; font-size: 11px; font-weight: 600; cursor: pointer; border: 1px solid ${isCurrent ? '#c9b894' : 'rgba(255,255,255,0.14)'}; background: ${isCurrent ? 'rgba(201,184,148,0.22)' : 'rgba(255,255,255,0.04)'}; color: ${isCurrent ? '#c9b894' : '#cbd5e1'};">${st.label}</button>`;
    }).join('');

    let actionBtnHtml = `
      <button class="btn-live-action allocate" onclick="openAllocateModal('${b.id}')" style="padding: 6px 12px; font-size: 12px;">
        ${isAllocated ? 'Change Car' : 'Allocate Car →'}
      </button>
    `;

    const cleanPhone = b.customer_phone.replace(/[^0-9+]/g, '');

    return `
      <div class="job-card">
        <div class="job-card-header">
          <div>
            <div class="job-ref-code">${b.confirmation_code}</div>
            <div class="customer-name">${escapeHtml(b.customer_name)}</div>
            <div class="customer-contact">
              <a href="tel:${cleanPhone}">📞 ${escapeHtml(b.customer_phone)}</a>
              <span>•</span>
              <a href="https://wa.me/${cleanPhone.replace('+', '')}" target="_blank">WhatsApp</a>
              <span>•</span>
              <span>${b.passenger_count} Pax, ${b.luggage_count} Bags</span>
            </div>
          </div>

          <div style="text-align: right;">
            <span class="status-badge ${b.status.toLowerCase()}">${b.status.replace('_', ' ')}</span>
            <div style="font-size: 11px; color: var(--gold-accent); margin-top: 4px;">
              ${escapeHtml(b.pickup_datetime)}
            </div>
          </div>
        </div>

        <div class="job-route-box">
          <div class="route-point">
            <span class="route-icon-dot p"></span>
            <div class="route-text">
              <strong>PICKUP</strong>
              <span>${escapeHtml(b.pickup_address)}</span>
            </div>
          </div>
          <div class="route-point">
            <span class="route-icon-dot d"></span>
            <div class="route-text">
              <strong>DESTINATION</strong>
              <span>${escapeHtml(b.dropoff_address)}</span>
            </div>
          </div>
        </div>

        ${b.flight_number ? `
          <div style="background: rgba(56,189,248,0.1); border: 1px solid rgba(56,189,248,0.25); color: #38bdf8; padding: 6px 12px; border-radius: 6px; font-size: 12px; display: flex; align-items: center; gap: 8px;">
            ✈️ Flight <strong>${escapeHtml(b.flight_number)}</strong> • Live monitoring active (45m free wait)
          </div>
        ` : ''}

        <div style="background: rgba(255,255,255,0.02); border: 1px solid rgba(255,255,255,0.08); border-radius: 8px; padding: 10px 12px; margin-top: 8px;">
          <div style="font-size: 10px; color: var(--text-muted); text-transform: uppercase; letter-spacing: .12em; margin-bottom: 6px; font-weight: 700;">Live Job Status Actions (Tap Stage to Update):</div>
          <div style="display: flex; flex-wrap: wrap; gap: 6px;">
            ${stageButtonsHtml}
          </div>
        </div>

        <div class="job-card-footer">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <span class="job-car-tag">
              ${b.chauffeur_name ? `🚗 ${escapeHtml(b.vehicle_model)} [${escapeHtml(b.license_plate)}]` : '⚠️ No car assigned yet'}
            </span>
            <div class="job-fare">£${parseFloat(b.total_fare || b.fare_amount).toFixed(2)}</div>
            ${b.payment_status === 'PRE_AUTHORIZED' ? `
              <span style="background: rgba(74, 222, 128, 0.15); border: 1px solid rgba(74, 222, 128, 0.4); color: #4ade80; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 4px; display: inline-flex; align-items: center; gap: 4px;">
                💳 PRE-AUTH (${escapeHtml(b.card_brand || 'Card')} •••• ${escapeHtml(b.card_last4 || '')})
              </span>
            ` : b.payment_status === 'CORPORATE_INVOICE' ? `
              <span style="background: rgba(201, 184, 148, 0.18); border: 1px solid var(--gold-accent); color: var(--gold-accent); font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 4px;">
                🏢 CORPORATE INVOICE
              </span>
            ` : b.payment_status === 'PAID' ? `
              <span style="background: rgba(52, 211, 153, 0.15); border: 1px solid rgba(52, 211, 153, 0.4); color: #34d399; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 4px;">
                ✓ PAID
              </span>
            ` : b.payment_status === 'UNPAID_ENQUIRY' ? `
              <span style="background: rgba(251, 191, 36, 0.18); border: 1px solid rgba(251, 191, 36, 0.55); color: #fbbf24; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 4px;">
                ❓ UNPAID ENQUIRY (Not Paid)
              </span>
            ` : ''}
          </div>

          <div class="action-btn-group">
            <button class="btn btn-secondary" onclick="sendBookingConfirmationEmail('${b.id}')">✉️ Resend Confirmation</button>
            <button class="btn btn-secondary" onclick="viewVoucher('${b.id}')">Voucher</button>
            ${b.invoice_id
              ? `<button class="btn btn-secondary" onclick="openBookingInvoice('${b.id}')" style="border-color: var(--gold-accent); color: var(--gold-accent); font-weight: 600;">🧾 Edit Invoice</button>`
              : `<button class="btn btn-secondary" onclick="createOrOpenBookingInvoice('${b.id}')" style="border-color: var(--gold-accent); color: var(--gold-accent); font-weight: 600;">🧾 Create Invoice</button>`}
            <button class="btn btn-secondary" onclick="requestTaxInvoice('${b.id}')" style="border-color: var(--gold-accent); color: var(--gold-accent); font-weight: 600;" >Request tax invoice</button>
            ${b.payment_status === 'PRE_AUTHORIZED' ? `<button class="btn btn-secondary" onclick="captureBookingPayment('${b.id}', ${b.total_fare})" style="border-color: #4ade80; color: #4ade80; font-weight: 600;" title="Capture pre-authorised hold">💳 Capture £${parseFloat(b.total_fare).toFixed(2)}</button>` : ''}
            ${actionBtnHtml}
          </div>
        </div>
      </div>
    `;
  }).join('');
}

function formatVehTierLabel(tier) {
  const t = String(tier || '').toLowerCase();
  if (t.includes('v_class') || t.includes('v-class')) return 'Mercedes V-Class';
  if (t.includes('range') || t.includes('rover')) return 'Range Rover LWB';
  return 'Mercedes S-Class';
}

function formatCdsPickupTime(dtStr) {
  const d = parsePickupDate(dtStr);
  if (!d) return { time: dtStr || '--:--', date: '' };
  const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  const date = d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short' });
  return { time, date };
}

function toggleExpandBookingRow(bookingId, evt) {
  if (evt) {
    const tag = (evt.target && evt.target.tagName || '').toUpperCase();
    if (['SELECT', 'OPTION', 'BUTTON', 'A', 'INPUT'].includes(tag) || evt.target.closest('button, select, a')) {
      return;
    }
  }
  if (App.expandedBookingIds.has(bookingId)) {
    App.expandedBookingIds.delete(bookingId);
  } else {
    App.expandedBookingIds.add(bookingId);
    const booking = App.bookings.find(row => row.id === bookingId);
    if (booking && booking.chauffeur_id && ['EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF'].includes(booking.status)) {
      focusChauffeurOnLiveMap(booking.chauffeur_id, booking.id, { keepExpanded: true });
    }
  }
  renderJobsList();
}

async function toggleAllocationReminder(id) {
  const booking = App.bookings.find(row => row.id === id);
  if (!booking) return;
  const hours = booking.allocation_notice_hours === 6 ? 2 : 6;
  try {
    const response = await fetch('/api/dispatch/allocation-reminder', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id, hours})
    });
    if (!response.ok) throw Error('Could not update the allocation reminder.');
    await loadData();
    showToast('Allocation reminder set to ' + hours + ' hours before pickup.');
  } catch (error) { showToast(error.message); }
}

async function changeBookingArchive(id, action) {
  if (action === 'delete' && !confirm('Move this booking to Deleted jobs? You can restore it there.')) return;
  try {
    const response = await fetch('/api/bookings/' + encodeURIComponent(id) + '/' + action, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not update this booking.');
    await loadData();
    showToast(action === 'restore' ? 'Booking restored.' : 'Booking moved to Deleted jobs.');
  } catch (error) { showToast(error.message); }
}

function duplicateBooking(id) {
  const booking = App.bookings.find(row => row.id === id);
  if (!booking) return;
  switchTab('new-booking');
  document.getElementById('simple-intake-form').dispatchEvent(new CustomEvent('duplicate-booking', {detail:booking}));
  document.getElementById('f-datetime').focus();
}

function runDispatchJobAction(bookingId, select) {
  const action = select.value;
  select.value = '';
  const actions = {
    allocate: openAllocateModal,
    unallocate: id => {
      if (confirm('Remove the chauffeur and leave this booking unallocated?')) inlineAllocateVehicle(id, 'UNALLOCATE');
    },
    edit: openEditBookingModal,
    duplicate: duplicateBooking,
    delete: id => changeBookingArchive(id, "delete"),
    restore: id => changeBookingArchive(id, "restore"),
    reinstate: reinstateCompletedBooking,
    refund: openRefundBookingModal,
    email: sendBookingConfirmationEmail,
    whatsappArrival: openArrivalWhatsAppForBooking,
    editInvoice: openBookingInvoice,
    invoice: requestTaxInvoice,
    voucher: viewVoucher,
    customerChat: id => openCustomerChat(App.bookings.find(b => b.id === id)?.confirmation_code),
    audit: openBookingLog,
    allocationReminder: toggleAllocationReminder,
    amend: id => resolveCustomerAmendment(id, 'APPROVE')
  };
  if (action.startsWith('status:')) {
    inlineChangeStatus(bookingId, action.slice(7));
  } else if (Object.hasOwn(actions, action)) {
    actions[action](bookingId);
  }
}

function renderCdsDispatchTable(filtered) {
  const tbody = document.getElementById('cds-table-body');
  if (!tbody) return;

  if (filtered.length === 0) {
    App.renderedJobRows = '';
    tbody.innerHTML = `
      <tr>
        <td colspan="8" style="text-align: center; padding: 28px; color: var(--text-muted);">
          No bookings found under this filter. Click <strong>"+ New Booking ↗"</strong> to add a job.
        </td>
      </tr>
    `;
    return;
  }

  const rows = filtered.map(b => {
    const { time, date } = formatCdsPickupTime(b.pickup_datetime);
    const urg = getBookingUrgency(b);
    const mins = getMinutesUntilPickup(b.pickup_datetime);
    const isExpanded = App.expandedBookingIds.has(b.id);
    const clashingWith = (App.clashMap && App.clashMap.get(b.id)) || [];
    const hasClash = clashingWith.length > 0;

    let rowClass = 'excel-thin-row';
    if (isExpanded) rowClass += ' expanded';
    if (hasClash) rowClass += ' cds-row-clash';
    else if (urg === 'CRITICAL_1H') rowClass += ' cds-row-urgent-1h';
    else if (urg === 'WARNING_2H') rowClass += ' cds-row-urgent-2h';
    else if (b.status === 'COMPLETED' || b.status === 'CANCELLED') rowClass += ' cds-row-completed';
    else if (b.chauffeur_id) rowClass += ' dispatch-row-allocated';

    const clashTooltip = hasClash
      ? 'Clashes with: ' + clashingWith.map(c => `${c.confirmation_code} (${String(c.pickup_datetime || '').slice(11, 16)} · ${c.customer_name})`).join(', ')
      : '';
    const clashBadge = hasClash
      ? `<span class="clash-badge" title="${escapeHtml(clashTooltip)}">⚡ CLASH (${clashingWith.length + 1})</span>`
      : '';

    let pendingExtraObj = null;
    if (b.pending_extra_charge) {
      try {
        pendingExtraObj = typeof b.pending_extra_charge === 'string' ? JSON.parse(b.pending_extra_charge) : b.pending_extra_charge;
      } catch (_) {}
    }
    const extraStopBadge = pendingExtraObj
      ? `<span class="extra-stop-badge" title="Extra stop detected (+£${Number(pendingExtraObj.extra_charge_net || 0).toFixed(2)}) — click row to approve">⚡ EXTRA STOP £${Number(pendingExtraObj.extra_charge_net || 0).toFixed(0)}</span>`
      : '';

    let urgencyDot = '';
    if (urg === 'CRITICAL_1H') {
      const lbl = mins >= 0 ? `🚨${mins}m` : `🚨-${Math.abs(mins)}m`;
      urgencyDot = `<span class="cds-countdown-badge cds-countdown-1h" style="margin-top:0;margin-left:4px;padding:1px 5px;font-size:10px;">${lbl}</span>`;
    } else if (urg === 'WARNING_2H') {
      const h = Math.floor(mins / 60);
      const m = mins % 60;
      urgencyDot = `<span class="cds-countdown-badge cds-countdown-2h" style="margin-top:0;margin-left:4px;padding:1px 5px;font-size:10px;">⚠️${h}h${m}m</span>`;
    }

    const cleanPhone = (b.customer_phone || '').replace(/[^0-9+]/g, '');

    const statusChoices = [
      { status: 'ASSIGNED', action: 'CONFIRMED', label: '🔵 Allocated' },
      { status: 'EN_ROUTE', action: 'EN_ROUTE_PICKUP', label: '🚗 En Route' },
      { status: 'ARRIVED', action: 'ARRIVED', label: '📍 At Pickup' },
      { status: 'ON_BOARD', action: 'ON_BOARD', label: '🟢 On Board (POB)' },
      { status: 'NEXT_STOP', action: 'NEXT_STOP', label: '➡️ Next Stop' },
      { status: 'DROPPED_OFF', action: 'DROPPED_OFF', label: '🛬 Dropped Off' },
      { status: 'COMPLETED', action: 'COMPLETED', label: '🏁 Completed' },
      { status: 'CANCELLED', action: 'CANCEL', label: '✖️ Cancel booking and refund/release card' }
    ];

    const normalizedStatus = b.status;
    const statusLabel = b.status === 'DELETED' ? 'Deleted' : normalizedStatus === 'ON_BOARD' ? 'POB' : normalizedStatus === 'ACCEPTED' ? 'Accepted' :
      statusChoices.find(choice => choice.status === normalizedStatus)?.label.split(' ').slice(1).join(' ') || (b.chauffeur_id ? 'Confirmed' : 'Unallocated');
    const vehicleLabel = formatVehTierLabel(b.vehicle_class).replace(/^Mercedes(?:-Benz)? /, '').replace(/^Range Rover.*$/, 'Range Rover');
    const statusColour = ['COMPLETED', 'CANCELLED'].includes(b.status) ? b.status
      : b.chauffeur_id ? normalizedStatus : 'UNALLOCATED';
    const hours = Number(b.hours_booked) || 0;
    const serviceLabel = hours > 0 ? `${hours} ${hours === 1 ? 'hour' : 'hours'}` : b.service_type || 'Transfer';
    const fareVal = parseFloat(b.total_fare ?? b.fare_amount ?? 0).toFixed(2);

    const shortPu = (b.pickup_address || '').split(',')[0];
    const shortDo = (b.dropoff_address || '').split(',')[0];
    const flightTag = b.flight_number ? ` <span class="dispatch-flight">${escapeHtml(b.flight_number)}</span>` : '';

    let pendingAmendObj = null;
    if (b.pending_amendment) {
      try {
        pendingAmendObj = typeof b.pending_amendment === 'string' ? JSON.parse(b.pending_amendment) : b.pending_amendment;
      } catch (_) {}
    }
    const amendBadge = pendingAmendObj
      ? ` <span style="background:#f59e0b;color:#121715;padding:1px 5px;border-radius:3px;font-size:9.5px;font-weight:800;">⚠️ AMEND REQ</span>`
      : '';

    const isLiveStatus = Boolean(b.chauffeur_id && ['EN_ROUTE', 'ARRIVED', 'ON_BOARD', 'NEXT_STOP', 'DROPPED_OFF'].includes(b.status));
    const isHighlighted = App.highlightedBookingId === b.id;
    const liveChipBtn = isLiveStatus
      ? `<button type="button" class="live-map-chip-btn" onclick="event.stopPropagation(); focusChauffeurOnLiveMap('${escapeHtml(b.chauffeur_id)}', '${b.id}')" title="Highlight chauffeur on Live Map">📍 Live</button>`
      : '';
    const arrWaInfo = b.status === 'ARRIVED' ? buildArrivalWhatsAppInfo(b) : null;
    const arrivedWaChip = (arrWaInfo && arrWaInfo.url)
      ? `<a href="${arrWaInfo.url}" target="_blank" rel="noopener" onclick="event.stopPropagation()" title="Send preloaded arrival message to passenger via WhatsApp" style="display:inline-flex;align-items:center;gap:3px;margin-left:4px;padding:2px 7px;border-radius:4px;background:#25D366;color:#052e16;font-size:10.5px;font-weight:800;text-decoration:none;white-space:nowrap;">💬 WhatsApp</a>`
      : '';
    const adminCanInvoice = isAdminUser();

    const mainRowHtml = `
      <tr class="${rowClass}${isHighlighted ? ' live-highlighted' : ''}" data-booking-id="${b.id}" onclick="toggleExpandBookingRow('${b.id}', event)" title="Click row to expand full booking details">
        <!-- 1. Expand & Ref (+ Mobile Inline Summary: Date/Time, Customer, Vehicle) -->
        <td>
          <button type="button" class="excel-first-col-inner dispatch-expand-button" aria-expanded="${isExpanded}" onclick="toggleExpandBookingRow('${b.id}')">
            <span class="excel-expand-icon">${isExpanded ? '▾' : '▸'}</span>
            <span style="font-family:monospace;color:var(--gold);font-weight:700;font-size:11.5px;">${escapeHtml(b.confirmation_code)}</span>${amendBadge}${extraStopBadge}
            <span class="mobile-thin-summary">
              <strong>${escapeHtml(date)} ${escapeHtml(time)}</strong>${clashBadge}
              <span style="color:var(--text-muted);">•</span>
              <strong>${escapeHtml(b.customer_name)}</strong>
              <span style="color:var(--text-muted);">•</span>
              <span>${escapeHtml(vehicleLabel)}</span>
              <span>${escapeHtml(statusLabel)}</span>
            </span>
          </button>
        </td>

        <td><strong>${escapeHtml(date)} ${escapeHtml(time)}</strong>${clashBadge}${urgencyDot}</td>
        <td><span class="excel-cell-truncate">${escapeHtml(b.customer_name)}</span></td>
        <td><span class="excel-cell-truncate">${escapeHtml(shortPu)} &rarr; ${escapeHtml(shortDo)}</span>${flightTag}</td>
        <td>${escapeHtml(vehicleLabel)}</td>
        <td>${escapeHtml(b.chauffeur_id ? ([b.chauffeur_call_sign, b.chauffeur_name].filter(Boolean).join(' · ') || 'Allocated') : 'Unallocated')}</td>
        <td class="dispatch-status-cell"><span class="dispatch-status-dot" data-status="${escapeHtml(statusColour)}" role="img" aria-label="${escapeHtml(statusLabel)}" title="${escapeHtml(statusLabel)}"></span> ${escapeHtml(statusLabel)}${liveChipBtn}${arrivedWaChip}</td>
        <td class="dispatch-action-cell">
          <select class="dispatch-job-action" aria-label="Actions for ${escapeHtml(b.confirmation_code)}" onchange="runDispatchJobAction('${b.id}', this)">
            <option value="">Actions</option>
            <option value="allocate">Allocate chauffeur and vehicle</option>
            ${b.chauffeur_id ? '<option value="unallocate">Remove chauffeur (leave unallocated)</option>' : ''}
            ${b.status === 'COMPLETED' ? '<option value="reinstate">↩️ Reinstate completed booking</option>' : ''}
            ${Number(b.total_fare || b.fare_amount || 0) > 0 && b.status !== 'DELETED' ? '<option value="refund">💸 Partial / Custom refund</option>' : ''}
            ${b.status === 'DELETED' ? '<option value="restore">Restore booking</option>' : `<option value="edit">Edit booking</option>
            <option value="duplicate">Duplicate booking</option>
            <option value="delete">Delete test booking</option>`}
            <option value="email">Resend confirmation email</option>
            ${b.customer_phone ? '<option value="whatsappArrival">💬 Send arrival via WhatsApp</option>' : ''}
            ${adminCanInvoice && b.invoice_id ? '<option value="editInvoice">Edit invoice</option>' : ''}
            ${adminCanInvoice ? '<option value="invoice">Request tax invoice</option>' : ''}
            <option value="voucher">View voucher</option>
            <option value="customerChat">Customer messages</option>
            <option value="allocationReminder">Use ${b.allocation_notice_hours === 6 ? 2 : 6}-hour allocation reminder</option>
            <option value="audit">Booking log</option>
            ${pendingAmendObj ? '<option value="amend">Approve customer amendment</option>' : ''}
            <optgroup label="Update status">
              ${statusChoices.map(choice => `<option value="status:${choice.action}">${escapeHtml(choice.label.split(' ').slice(1).join(' '))}</option>`).join('')}
            </optgroup>
          </select>
        </td>
      </tr>
    `;

    if (!isExpanded) return mainRowHtml;

    const netFare = parseFloat(b.fare_amount || 0).toFixed(2);
    const parkFee = parseFloat(b.parking_fee || 0).toFixed(2);
    const dropFee = parseFloat(b.dropoff_fee || 0).toFixed(2);
    const congFee = parseFloat(b.congestion_charge || 0).toFixed(2);
    const vatFee = parseFloat(b.vat_amount || 0).toFixed(2);

    const amendBannerHtml = pendingAmendObj ? `
      <div style="grid-column: 1 / -1; background: rgba(245, 158, 11, 0.14); border: 1px solid #f59e0b; border-radius: 6px; padding: 12px 14px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;">
        <div>
          <strong style="color: #fbbf24;">🚨 Customer Requested Amendment (&lt;2 Hours Before Pickup):</strong>
          <div style="font-size: 12px; color: #fff; margin-top: 4px;">
            <strong>New Pickup Time:</strong> ${escapeHtml(pendingAmendObj.pickup_datetime)} &nbsp;|&nbsp;
            <strong>New Pickup:</strong> ${escapeHtml(pendingAmendObj.pickup_address)} &nbsp;&rarr;&nbsp;
            <strong>New Destination:</strong> ${escapeHtml(pendingAmendObj.dropoff_address)}
            ${bookingStops(pendingAmendObj.stops).map((stop, i) => `<div>Requested stop ${i + 1}: ${escapeHtml(stop)}</div>`).join('')}
            ${pendingAmendObj.flight_number ? ` &nbsp;|&nbsp; <strong>Flight:</strong> ${escapeHtml(pendingAmendObj.flight_number)}` : ''}
            ${pendingAmendObj.special_requests ? ` &nbsp;|&nbsp; <strong>Notes:</strong> ${escapeHtml(pendingAmendObj.special_requests)}` : ''}
          </div>
        </div>
        <div style="display: flex; gap: 8px;">
          <button type="button" class="btn btn-gold" style="padding: 6px 12px; font-size: 12px;" onclick="resolveCustomerAmendment('${b.id}', 'APPROVE')">✓ Approve &amp; Email Confirmation</button>
          <button type="button" class="btn btn-secondary" style="padding: 6px 12px; font-size: 12px; border-color: #ef4444; color: #f87171;" onclick="resolveCustomerAmendment('${b.id}', 'REJECT')">✕ Decline</button>
        </div>
      </div>
    ` : '';

    const extraStopBannerHtml = pendingExtraObj ? `
      <div style="grid-column: 1 / -1; background: rgba(14, 165, 233, 0.14); border: 1.5px solid #38bdf8; border-radius: 6px; padding: 12px 14px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;">
        <div>
          <strong style="color: #7dd3fc;">⚡ Extra Stop Detected — Final Price Approval Required:</strong>
          <div style="font-size: 12px; color: #fff; margin-top: 4px;">
            <strong>Extra Stop(s):</strong> ${escapeHtml((pendingExtraObj.stops || []).join(' → ') || 'Unscheduled stop')}
            &nbsp;|&nbsp; <strong>Added Time:</strong> +${Math.round(Number(pendingExtraObj.extra_minutes || 0))} mins
            &nbsp;|&nbsp; <strong>Added Mileage:</strong> +${Number(pendingExtraObj.extra_miles || 0).toFixed(1)} mi
            &nbsp;|&nbsp; <strong>Proposed Final Total:</strong> <strong style="color:#fde68a;">£${Number(pendingExtraObj.proposed_total || 0).toFixed(2)}</strong>
          </div>
          <div style="font-size: 11px; color: #bae6fd; margin-top: 3px;">
            Time charge £${Number(pendingExtraObj.time_charge || 0).toFixed(2)} + Mileage charge £${Number(pendingExtraObj.mileage_charge || 0).toFixed(2)} = £${Number(pendingExtraObj.extra_charge_net || 0).toFixed(2)} net (+£${Number(pendingExtraObj.extra_vat || 0).toFixed(2)} VAT)
          </div>
        </div>
        <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;" onclick="event.stopPropagation()">
          <label style="font-size:11px;color:#bae6fd;">Extra Charge (£ net):
            <input type="number" step="0.01" min="0" id="extra-approve-amt-${escapeHtml(b.id)}" value="${Number(pendingExtraObj.extra_charge_net || 0).toFixed(2)}" style="width:92px;margin-left:4px;background:#0d1210;border:1px solid #38bdf8;color:#fff;padding:5px 7px;border-radius:4px;font-size:12px;">
          </label>
          <button type="button" class="btn btn-gold" style="padding: 6px 12px; font-size: 12px;" onclick="approveExtraStopCharge('${escapeHtml(b.id)}', 'APPROVE')">✓ Approve &amp; Add to Invoice</button>
          <button type="button" class="btn btn-secondary" style="padding: 6px 10px; font-size: 12px; border-color: #ef4444; color: #f87171;" onclick="approveExtraStopCharge('${escapeHtml(b.id)}', 'DISMISS')">✕ Dismiss</button>
        </div>
      </div>
    ` : '';

    const clashBannerHtml = hasClash ? `
      <div style="grid-column: 1 / -1; background: rgba(220, 38, 38, 0.18); border: 1px solid #ef4444; border-radius: 6px; padding: 9px 12px; font-size: 12px; color: #fecaca;">
        <strong>⚡ Time Clash Warning:</strong> ${escapeHtml(clashTooltip)}
      </div>
    ` : '';

    const notifPrefsHtml = `
      <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;font-size:11px;">
        <span style="padding:2px 7px;border-radius:4px;background:${b.send_booking_confirmation === 0 ? 'rgba(148,163,184,0.16);color:#94a3b8' : 'rgba(16,185,129,0.16);color:#6ee7b7'};">✉️ Confirmation email: ${b.send_booking_confirmation === 0 ? 'Off' : 'On'}</span>
        <span style="padding:2px 7px;border-radius:4px;background:${b.send_arrival_notification === 0 ? 'rgba(148,163,184,0.16);color:#94a3b8' : 'rgba(56,189,248,0.16);color:#7dd3fc'};">📍 Arrival (Email &amp; WhatsApp): ${b.send_arrival_notification === 0 ? 'Off' : 'On'}</span>
      </div>
    `;

    const expandRowHtml = `
      <tr class="excel-expand-row">
        <td colspan="8">
          <div class="excel-expand-drawer">
            ${clashBannerHtml}
            ${extraStopBannerHtml}
            ${amendBannerHtml}
            <!-- Box 1: Full Route, Flight & Notes -->
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">📍 Full Itinerary &amp; Special Instructions</div>
              <div style="margin-bottom:6px;"><strong style="color:#4ade80;">Pickup (${escapeHtml(b.pickup_datetime)}):</strong><br><span style="color:#fff;">${escapeHtml(b.pickup_address)}</span> <a href="${googleDirections(b.pickup_address)}" target="_blank" rel="noopener noreferrer">Google Maps ↗</a></div>
              <div style="margin-bottom:6px;"><strong style="color:#38bdf8;">Destination:</strong><br><span style="color:#fff;">${escapeHtml(b.dropoff_address)}</span> <a href="${googleDirections(b.dropoff_address)}" target="_blank" rel="noopener noreferrer">Google Maps ↗</a></div>
              ${b.flight_number ? `<div style="margin-top:6px;color:#38bdf8;">✈️ <strong>Flight Number:</strong> ${escapeHtml(b.flight_number)} (45m free wait)</div>` : ''}
              ${b.service_type ? `<div style="margin-top:6px;"><strong>Service:</strong> ${escapeHtml(b.service_type)}${hours > 0 ? ` · ${hours} hours booked` : ''}</div>` : ''}
              ${bookingStops(b.stops).map((stop, i) => `<div>Stop ${i + 1}: ${escapeHtml(stop)}</div>`).join('')}
              ${b.special_requests ? `<div style="margin-top:6px;color:#fde68a;">📝 <strong>Special Requests:</strong> ${escapeHtml(b.special_requests)}</div>` : '<div style="margin-top:4px;color:var(--text-muted);font-size:11.5px;">No special requests noted.</div>'}
            </div>

            <!-- Box 2: Passenger & Allocated Chauffeur -->
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">👤 Passenger &amp; Chauffeur Details</div>
              <div style="color:#fff;font-weight:700;font-size:14px;">${escapeHtml(b.customer_name)}</div>
              <div style="margin-top:4px;">📞 <a href="tel:${cleanPhone}" style="color:var(--gold);">${escapeHtml(b.customer_phone)}</a> &nbsp;•&nbsp; <a href="https://wa.me/${cleanPhone.replace('+', '')}" target="_blank" style="color:#4ade80;">WhatsApp ↗</a>${(() => { const w = buildArrivalWhatsAppInfo(b); return w.url ? ` &nbsp;•&nbsp; <a href="${w.url}" target="_blank" rel="noopener" style="display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:4px;background:#25D366;color:#052e16;font-size:11px;font-weight:800;text-decoration:none;">💬 Send Arrival WhatsApp</a>` : ''; })()}</div>
              <div style="margin-top:3px;color:var(--text-muted);">✉️ ${escapeHtml(b.customer_email || 'No email')}</div>
              <div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border);">
                <span style="color:var(--text-muted);font-size:11.5px;">Vehicle Requested:</span> <strong style="color:var(--gold);">${escapeHtml(formatVehTierLabel(b.vehicle_class))}</strong> (${b.passenger_count || 1} Pax, ${b.luggage_count || 0} Bags)
              </div>
              <div style="margin-top:4px;">
                <span style="color:var(--text-muted);font-size:11.5px;">Assigned Chauffeur:</span>
                ${b.chauffeur_name ? `<strong style="color:#4ade80;">${escapeHtml(b.chauffeur_name)} [${escapeHtml(b.license_plate || '')}]</strong>` : `<strong style="color:#f87171;">⚠️ Unallocated</strong>`}
              </div>
              ${notifPrefsHtml}
            </div>

            <!-- Box 3: Fare Breakdown & Actions -->
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">💷 Itemized Fare &amp; Actions</div>
              <div style="display:flex;justify-content:space-between;color:var(--text-muted);"><span>Base Fare:</span><span style="color:#fff;">£${netFare}</span></div>
              ${parseFloat(parkFee) > 0 ? `<div style="display:flex;justify-content:space-between;color:#38bdf8;"><span>Airport Parking (Pickup):</span><span>+£${parkFee}</span></div>` : ''}
              ${parseFloat(dropFee) > 0 ? `<div style="display:flex;justify-content:space-between;color:#38bdf8;"><span>Airport Parking (Drop-off):</span><span>+£${dropFee}</span></div>` : ''}
              ${parseFloat(congFee) > 0 ? `<div style="display:flex;justify-content:space-between;color:#facc15;"><span>Congestion Charge:</span><span>+£${congFee}</span></div>` : ''}
              <div style="display:flex;justify-content:space-between;color:var(--text-muted);"><span>VAT (20%):</span><span style="color:#fff;">£${vatFee}</span></div>
              ${Number(b.refund_amount || 0) > 0 ? `<div style="display:flex;justify-content:space-between;color:#f87171;font-weight:700;"><span>Refunded / Credited${b.refund_reason ? ` (${escapeHtml(b.refund_reason)})` : ''}:</span><span>-£${Number(b.refund_amount).toFixed(2)}</span></div>` : ''}
              <div style="display:flex;justify-content:space-between;color:var(--gold);font-weight:700;font-size:14px;border-top:1px solid var(--border);margin-top:4px;padding-top:4px;">
                <span>Total (${escapeHtml((b.payment_status || 'PENDING').replace('_', ' '))}):</span>
                <span>£${fareVal} GBP</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;">
                ${b.status === 'COMPLETED' ? `<button type="button" class="excel-act-btn gold" style="border-color:#38bdf8;background:#0c4a6e;color:#e0f2fe;" onclick="reinstateCompletedBooking('${b.id}')">↩️ Reinstate Booking</button>` : ''}
                <button type="button" class="excel-act-btn" onclick="duplicateBooking('${b.id}')">Duplicate booking</button>
                <button type="button" class="excel-act-btn" onclick="changeBookingArchive('${b.id}', '${b.status === 'DELETED' ? 'restore' : 'delete'}')">${b.status === 'DELETED' ? 'Restore booking' : 'Delete test booking'}</button>
                <button type="button" class="excel-act-btn gold" onclick="openEditBookingModal('${b.id}')">✏️ Edit Booking</button>
                <button type="button" class="excel-act-btn" onclick="sendBookingConfirmationEmail('${b.id}')">✉️ Resend Confirmation</button>
                <button type="button" class="excel-act-btn" onclick="viewVoucher('${b.id}')">Voucher</button>
                <button type="button" class="excel-act-btn" onclick="openBookingLog('${b.id}')">Booking log</button>
                ${b.invoice_id
                  ? `<button type="button" class="excel-act-btn gold" onclick="openBookingInvoice('${b.id}')">🧾 Edit Invoice</button>`
                  : `<button type="button" class="excel-act-btn gold" onclick="createOrOpenBookingInvoice('${b.id}')">🧾 Create Invoice</button>`}
                <button type="button" class="excel-act-btn" onclick="requestTaxInvoice('${b.id}')">Request tax invoice</button>
                ${b.payment_status === 'PRE_AUTHORIZED' ? `<button type="button" class="excel-act-btn" style="border-color:#4ade80;color:#4ade80;" onclick="captureBookingPayment('${b.id}', ${b.total_fare || b.fare_amount})">💳 Capture £${fareVal}</button>` : ''}
                ${Number(b.total_fare || b.fare_amount || 0) > 0 && b.status !== 'DELETED' ? `<button type="button" class="excel-act-btn" style="border-color:#38bdf8;background:rgba(14,165,233,0.16);color:#7dd3fc;font-weight:700;" onclick="openRefundBookingModal('${b.id}')">💸 Partial / Custom Refund</button>` : ''}
                ${b.status !== 'CANCELLED' ? `<button type="button" class="excel-act-btn" style="border-color:#ef4444;background:rgba(220,38,38,0.16);color:#fca5a5;font-weight:700;" onclick="openCancelBookingModal('${b.id}')">❌ Cancel &amp; Refund / Fee</button>` : ''}
              </div>
            </div>
            <!-- Box 4: Parking Tickets & Job Attachments -->
            <div class="excel-drawer-box" style="grid-column: 1 / -1;">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:8px;">
                <div class="excel-drawer-title" style="margin:0;">📎 Parking Receipts &amp; Job Attachments (${(b.attachments || []).length})</div>
                <div style="display:flex; gap:6px; flex-wrap:wrap;">
                  <button type="button" class="excel-act-btn gold" onclick="openUploadAttachmentModal('${b.id}')">➕ Attach Receipt / Ticket</button>
                  ${(b.attachments && b.attachments.length) ? `<button type="button" class="excel-act-btn" style="border-color:#38bdf8;color:#7dd3fc;" onclick="openEmailAttachmentsModal('${b.id}')">📧 Email Attachment(s) to Client</button>` : ''}
                </div>
              </div>
              ${(b.attachments && b.attachments.length) ? `
                <div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:8px;">
                  ${b.attachments.map(att => `
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding:8px 10px; background:rgba(15,23,20,0.65); border:1px solid var(--border); border-radius:6px; font-size:12px;">
                      <div style="min-width:0;">
                        <div style="color:#fff; font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${escapeHtml(att.filename)}">📎 ${escapeHtml(att.filename)}</div>
                        <div style="font-size:11px; color:var(--text-muted);">
                          ${escapeHtml(att.uploaded_by || 'Dispatch')}${att.amount != null ? ` · <strong style="color:#38bdf8;">£${Number(att.amount).toFixed(2)}</strong>` : ''} · ${escapeHtml((att.created_at || '').slice(0, 16))}
                        </div>
                        ${att.notes ? `<div style="font-size:11px; color:#fde68a; margin-top:2px;">${escapeHtml(att.notes)}</div>` : ''}
                      </div>
                      <div style="display:flex; gap:4px; flex-shrink:0;">
                        <a class="excel-act-btn" style="text-decoration:none; padding:3px 7px;" href="/api/booking-attachments/${encodeURIComponent(att.id)}" target="_blank" rel="noopener noreferrer" title="View attachment">👁️</a>
                        <a class="excel-act-btn" style="text-decoration:none; padding:3px 7px;" href="/api/booking-attachments/${encodeURIComponent(att.id)}?download=1" title="Download">⬇</a>
                        <button type="button" class="excel-act-btn" style="padding:3px 7px; border-color:rgba(239,68,68,0.45); color:#f87171;" onclick="deleteBookingAttachment('${escapeHtml(att.id)}', '${escapeHtml(att.filename)}')" title="Delete attachment">🗑</button>
                      </div>
                    </div>
                  `).join('')}
                </div>
              ` : '<div style="font-size:12px; color:var(--text-muted);">No parking tickets or files attached yet. Chauffeurs can photograph receipts from the Driver App, or you can attach files here and email them to the client.</div>'}
            </div>
          </div>
        </td>
      </tr>
    `;

    return mainRowHtml + expandRowHtml;
  }).join('');
  if (rows !== App.renderedJobRows) {
    tbody.innerHTML = rows;
    App.renderedJobRows = rows;
  }
}

window.openUploadAttachmentModal = function(bookingId) {
  const b = (App.bookings || []).find(x => x.id === bookingId);
  if (!b) return;
  document.getElementById('att-booking-id').value = b.id;
  document.getElementById('upload-att-title').textContent = `📎 Attach Parking Ticket / Receipt · ${b.confirmation_code}`;
  document.getElementById('att-file').value = '';
  document.getElementById('att-amount').value = Number(b.parking_fee || 0) > 0 ? Number(b.parking_fee).toFixed(2) : '';
  document.getElementById('att-notes').value = '';
  document.getElementById('att-update-parking').checked = true;
  openModal('modal-upload-attachment');
};

function readFileAsBase64DataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ''));
    reader.onerror = () => reject(new Error('Could not read file.'));
    reader.readAsDataURL(file);
  });
}

window.submitBookingAttachment = async function(e) {
  e.preventDefault();
  const btn = document.getElementById('btn-submit-attachment');
  const bookingId = document.getElementById('att-booking-id').value;
  const fileInput = document.getElementById('att-file');
  const file = fileInput && fileInput.files && fileInput.files[0];
  if (!file) { alert('Please select a photo or PDF file.'); return; }
  if (file.size > 5 * 1024 * 1024) { alert('File exceeds the 5 MB limit.'); return; }
  if (btn) { btn.disabled = true; btn.textContent = 'Uploading…'; }
  try {
    const dataUrl = await readFileAsBase64DataUrl(file);
    const rawAmt = document.getElementById('att-amount').value.trim();
    const payload = {
      filename: file.name,
      mime_type: file.type || 'image/jpeg',
      file_data: dataUrl,
      category: document.getElementById('att-category').value || 'PARKING_RECEIPT',
      notes: document.getElementById('att-notes').value.trim(),
      update_parking_fee: Boolean(document.getElementById('att-update-parking')?.checked && rawAmt !== '')
    };
    if (rawAmt !== '') payload.amount = parseFloat(rawAmt);
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/attachments`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not upload attachment.');
      return;
    }
    closeModal('modal-upload-attachment');
    showToast(`📎 Attached ${data.attachment.filename} to booking.`);
    App.renderedJobRows = '';
    loadData();
  } catch (err) {
    alert('Failed to upload attachment.');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Upload & Attach'; }
  }
};

window.deleteBookingAttachment = async function(attId, filename) {
  if (!confirm(`Delete attachment "${filename}" from this booking?`)) return;
  try {
    const res = await fetch(`/api/booking-attachments/${encodeURIComponent(attId)}/delete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not delete attachment.');
      return;
    }
    showToast(`🗑 Deleted ${filename}.`);
    App.renderedJobRows = '';
    loadData();
  } catch (err) {
    alert('Failed to delete attachment.');
  }
};

window.openEmailAttachmentsModal = function(bookingId) {
  const b = (App.bookings || []).find(x => x.id === bookingId);
  if (!b) return;
  const atts = b.attachments || [];
  if (!atts.length) { alert('No attachments on this booking yet.'); return; }
  document.getElementById('email-att-booking-id').value = b.id;
  document.getElementById('email-att-title').textContent = `📧 Email Attachments · ${b.confirmation_code}`;
  document.getElementById('email-att-recipient').value = b.customer_email || '';
  document.getElementById('email-att-subject').value = `Parking Receipt & Attachments: ${b.confirmation_code} - GA Chauffeur Services Limited`;
  document.getElementById('email-att-message').value =
    `Please find attached the parking receipt / ticket document(s) for your chauffeur booking ${b.confirmation_code} (${b.pickup_datetime || ''}).`;
  document.getElementById('email-att-list').innerHTML = atts.map(att => `
    <label style="display:flex; align-items:center; gap:8px; font-size:12.5px; color:#edf0ea; cursor:pointer;">
      <input type="checkbox" class="email-att-checkbox" value="${escapeHtml(att.id)}" checked style="width:15px; height:15px; accent-color:#c9b894;">
      <span>📎 <strong>${escapeHtml(att.filename)}</strong>${att.amount != null ? ` (£${Number(att.amount).toFixed(2)})` : ''} <span style="color:var(--text-muted);">— ${escapeHtml(att.uploaded_by || 'Dispatch')}</span></span>
    </label>
  `).join('');
  openModal('modal-email-attachments');
};

window.submitEmailAttachments = async function(e) {
  e.preventDefault();
  const btn = document.getElementById('btn-send-attachments');
  const bookingId = document.getElementById('email-att-booking-id').value;
  const recipient = document.getElementById('email-att-recipient').value.trim();
  const subject = document.getElementById('email-att-subject').value.trim();
  const message = document.getElementById('email-att-message').value.trim();
  const selectedIds = Array.from(document.querySelectorAll('.email-att-checkbox:checked')).map(cb => cb.value);
  if (!selectedIds.length) { alert('Please select at least one attachment to send.'); return; }
  if (btn) { btn.disabled = true; btn.textContent = 'Queuing…'; }
  try {
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/attachments/email`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recipient, subject, message, attachment_ids: selectedIds })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not send attachments.');
      return;
    }
    closeModal('modal-email-attachments');
    showToast(`⏳ ${data.message || 'Receipt email queued (60s Retrieve window).'}`);
    loadData();
  } catch (err) {
    alert('Failed to send attachments.');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Send to Client ↗'; }
  }
};

let activeRefundBookingTotal = 0;
let activeRefundIsStripe = false;
window.openRefundBookingModal = function(bookingId) {
  const b = (App.bookings || []).find(x => x.id === bookingId);
  if (!b) return;
  activeRefundBookingTotal = Number(b.total_fare || b.fare_amount || 0);
  activeRefundIsStripe = Boolean(b.stripe_payment_intent_id && String(b.stripe_payment_intent_id).startsWith('pi_'));
  document.getElementById('refund-booking-id').value = b.id;
  document.getElementById('refund-modal-title').textContent = `💸 Partial / Custom Refund · ${b.confirmation_code}`;
  const prevRef = Number(b.refund_amount || 0);
  const payDesc = activeRefundIsStripe
    ? '💳 Stripe Card Payment (refund sent directly back to customer card + reflected on invoice)'
    : '🏢 Corporate / Invoice Booking (service credit line added directly to invoice)';
  document.getElementById('refund-booking-summary').innerHTML =
    `<strong>${escapeHtml(b.customer_name || '')}</strong> · ${escapeHtml(b.pickup_datetime || '')}<br>` +
    `${payDesc}<br>` +
    `Current Remaining Total: <strong>£${activeRefundBookingTotal.toFixed(2)}</strong>` +
    (prevRef > 0 ? ` &nbsp;·&nbsp; Previously refunded: <strong>£${prevRef.toFixed(2)}</strong>` : '');
  const inp = document.getElementById('refund-custom-amount');
  inp.max = activeRefundBookingTotal.toFixed(2);
  inp.value = (activeRefundBookingTotal / 2).toFixed(2);
  document.getElementById('refund-reason').value = '';
  updateRefundPreview();
  openModal('modal-refund-booking');
};

window.setRefundPercent = function(pct) {
  const inp = document.getElementById('refund-custom-amount');
  if (!inp) return;
  const val = Math.round(activeRefundBookingTotal * (pct / 100) * 100) / 100;
  inp.value = val.toFixed(2);
  updateRefundPreview();
};

window.updateRefundPreview = function() {
  const hint = document.getElementById('refund-preview-hint');
  if (!hint) return;
  const refAmt = Math.max(0, Number(document.getElementById('refund-custom-amount')?.value || 0));
  const remaining = Math.max(0, activeRefundBookingTotal - refAmt);
  const pct = activeRefundBookingTotal > 0 ? Math.round((refAmt / activeRefundBookingTotal) * 100) : 0;
  hint.innerHTML = activeRefundIsStripe
    ? `Refunding <strong>£${refAmt.toFixed(2)} (${pct}%)</strong> via Stripe back to card · New net total: <strong>£${remaining.toFixed(2)}</strong>`
    : `Crediting <strong>£${refAmt.toFixed(2)} (${pct}%)</strong> onto invoice · New net total: <strong>£${remaining.toFixed(2)}</strong>`;
};

window.submitRefundBookingModal = async function(e) {
  e.preventDefault();
  const bookingId = document.getElementById('refund-booking-id').value;
  const refundAmt = parseFloat(document.getElementById('refund-custom-amount')?.value || '0');
  const reason = document.getElementById('refund-reason')?.value.trim() || '';
  if (!Number.isFinite(refundAmt) || refundAmt <= 0 || refundAmt > activeRefundBookingTotal + 0.005) {
    alert(`Enter a refund amount between £0.01 and £${activeRefundBookingTotal.toFixed(2)}.`);
    return;
  }
  const confirmMsg = activeRefundIsStripe
    ? `Issue a £${refundAmt.toFixed(2)} Stripe card refund and update the invoice?`
    : `Apply a £${refundAmt.toFixed(2)} refund/credit to this booking and update the invoice?`;
  if (!confirm(confirmMsg)) return;
  const btn = document.getElementById('btn-confirm-refund');
  if (btn) { btn.disabled = true; btn.textContent = 'Processing Refund…'; }
  try {
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/refund`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ refund_amount: refundAmt, reason })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not process refund.');
      return;
    }
    closeModal('modal-refund-booking');
    showToast(`✅ ${data.details || 'Refund applied and reflected on invoice.'}`);
    App.renderedJobRows = '';
    loadData();
  } catch (err) {
    alert('Failed to process refund.');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Issue Refund & Update Invoice'; }
  }
};

let activeCancelBookingTotal = 0;
window.openCancelBookingModal = function(bookingId) {
  const b = (App.bookings || []).find(x => x.id === bookingId);
  if (!b) return;
  activeCancelBookingTotal = Number(b.total_fare || b.fare_amount || 0);
  document.getElementById('cancel-booking-id').value = b.id;
  document.getElementById('cancel-modal-title').textContent = `❌ Cancel Booking · ${b.confirmation_code}`;
  document.getElementById('cancel-booking-summary').innerHTML =
    `<strong>${escapeHtml(b.customer_name || '')}</strong> · ${escapeHtml(b.pickup_datetime || '')}<br>` +
    `Payment Status: <strong>${escapeHtml((b.payment_status || 'PENDING').replace(/_/g, ' '))}</strong> · Current Total: <strong>£${activeCancelBookingTotal.toFixed(2)}</strong>`;
  document.getElementById('cancel-full-amt').textContent = `£${activeCancelBookingTotal.toFixed(2)}`;
  document.getElementById('cancel-reason').value = '';
  document.getElementById('cancel-custom-amount').value = activeCancelBookingTotal > 0 ? (activeCancelBookingTotal / 2).toFixed(2) : '0.00';
  document.getElementById('cancel-custom-amount').max = activeCancelBookingTotal > 0 ? String(activeCancelBookingTotal.toFixed(2)) : '';
  const defaultRadio = document.querySelector('input[name="cancel_mode"][value="FULL_REFUND"]');
  if (defaultRadio) defaultRadio.checked = true;
  syncCancelModeUi();
  openModal('modal-cancel-booking');
};

window.syncCancelModeUi = function() {
  const mode = document.querySelector('input[name="cancel_mode"]:checked')?.value || 'FULL_REFUND';
  const wrap = document.getElementById('cancel-partial-wrap');
  if (wrap) wrap.style.display = mode === 'PARTIAL_CHARGE' ? 'block' : 'none';
  const btn = document.getElementById('btn-confirm-cancel');
  if (btn) {
    btn.textContent = mode === 'FULL_REFUND'
      ? 'Cancel & Full Refund / Release'
      : mode === 'FULL_CHARGE'
        ? `Cancel & Charge Full £${activeCancelBookingTotal.toFixed(2)}`
        : 'Cancel & Apply Custom Charge';
  }
  updateCancelDiscountHint();
};

window.updateCancelDiscountHint = function() {
  const hint = document.getElementById('cancel-discount-hint');
  if (!hint) return;
  const keep = Math.max(0, Number(document.getElementById('cancel-custom-amount')?.value || 0));
  const diff = Math.max(0, activeCancelBookingTotal - keep);
  hint.textContent = `Customer pays £${keep.toFixed(2)} · Discount / Refunded back: £${diff.toFixed(2)}`;
};

window.submitCancelBookingModal = async function(e) {
  e.preventDefault();
  const bookingId = document.getElementById('cancel-booking-id').value;
  const mode = document.querySelector('input[name="cancel_mode"]:checked')?.value || 'FULL_REFUND';
  const channel = document.getElementById('cancel-channel')?.value || 'Dispatch';
  const reason = document.getElementById('cancel-reason')?.value.trim() || '';
  const customAmt = document.getElementById('cancel-custom-amount')?.value;
  const btn = document.getElementById('btn-confirm-cancel');
  if (mode === 'PARTIAL_CHARGE' && (!customAmt || Number(customAmt) < 0)) {
    alert('Please enter a valid custom charge amount (£).');
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = 'Processing…'; }
  try {
    const payload = {
      action: mode === 'FULL_REFUND' ? 'CANCEL_AND_REFUND' : 'CANCEL',
      cancel_mode: mode,
      cancellation_channel: channel,
      cancellation_reason: reason
    };
    if (mode === 'PARTIAL_CHARGE') payload.charge_amount = parseFloat(customAmt);
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/action`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not cancel booking.');
      return;
    }
    closeModal('modal-cancel-booking');
    showToast(`✅ ${data.details || 'Booking cancelled.'}`);
    App.renderedJobRows = '';
    loadData();
  } catch (err) {
    alert('Failed to cancel booking.');
  } finally {
    if (btn) btn.disabled = false;
    syncCancelModeUi();
  }
};

async function sendBookingConfirmationEmail(bookingId) {
  const b = App.bookings.find(x => x.id === bookingId);
  if (!b) return;
  const entered = prompt(`Resend booking confirmation for ${b.confirmation_code} to email address:`, b.customer_email || '');
  if (entered === null) return;
  const recipient = entered.trim();
  if (!recipient || !recipient.includes('@')) {
    alert('Please enter a valid email address.');
    return;
  }
  showToast(`⏳ Queuing confirmation email for ${b.confirmation_code} (60s retrieve window)…`);
  try {
    const res = await fetch(`/api/bookings/${bookingId}/send-confirmation`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recipient_email: recipient, queue_for_undo: true })
    });
    const data = await res.json();
    if (data.success) {
      playStatusBlipSound();
      if (data.queued) {
        showToast(`⏳ Confirmation for ${b.confirmation_code} queued (${data.delay_seconds || 60}s) — click "Retrieve Email" to cancel before sending.`);
      } else {
        showToast(`✅ Booking Confirmation sent to ${data.recipient}!`);
      }
      loadData();
    } else {
      alert(data.error || 'Could not send confirmation email');
    }
  } catch (err) {
    alert('Failed to send confirmation email');
  }
}

async function resolveCustomerAmendment(bookingId, decision) {
  const b = App.bookings.find(x => x.id === bookingId);
  if (!b) return;
  if (decision === 'REJECT' && !confirm(`Decline the amendment request for ${b.confirmation_code}?`)) return;
  try {
    const res = await fetch(`/api/bookings/${bookingId}/resolve-amendment`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision })
    });
    const data = await res.json();
    if (data.success) {
      playStatusBlipSound();
      if (decision === 'APPROVE') {
        showToast(`✅ Amendment approved & updated confirmation emailed to ${data.recipient || b.customer_email}!`);
      } else {
        showToast(`✕ Amendment declined for ${b.confirmation_code}.`);
      }
      loadData();
    } else {
      alert(data.error || 'Could not resolve amendment');
    }
  } catch (err) {
    alert('Failed to resolve amendment');
  }
}

function openEditBookingModal(bookingId) {
  const b = App.bookings.find(x => x.id === bookingId);
  if (!b) return;
  document.getElementById('eb-id').value = b.id;
  document.getElementById('edit-booking-modal-title').textContent = `✏️ Edit Booking ${b.confirmation_code}`;
  const rawDt = String(b.pickup_datetime || '').trim().replace(' ', 'T').slice(0, 16);
  document.getElementById('eb-datetime').value = rawDt;
  document.getElementById('eb-vehicle').value = b.vehicle_class || 'mercedes_s_class';
  const nameParts = (b.customer_name || '').match(/^(Mr|Mrs|Ms|Miss|Dr|Mx)\.?\s+(.+)$/i);
  document.getElementById('eb-title').value = nameParts ? nameParts[1][0].toUpperCase() + nameParts[1].slice(1).toLowerCase() : '';
  document.getElementById('eb-name').value = nameParts ? nameParts[2] : (b.customer_name || '');
  document.getElementById('eb-phone').value = b.customer_phone || '';
  document.getElementById('eb-email').value = b.customer_email || '';
  document.getElementById('eb-flight').value = b.flight_number || '';
  document.getElementById('eb-pickup').value = b.pickup_address || '';
  document.getElementById('eb-dropoff').value = b.dropoff_address || '';
  editStops.set(bookingStops(b.stops));
  document.getElementById('eb-pax').value = b.passenger_count || 1;
  document.getElementById('eb-bags').value = b.luggage_count || 0;
  document.getElementById('eb-fare').value = Number(b.fare_amount ?? 0).toFixed(2);
  const ebPark = document.getElementById('eb-parking');
  if (ebPark) ebPark.value = Number(b.parking_fee ?? 0).toFixed(2);
  document.getElementById('eb-waiting').value = Number(b.waiting_fee ?? 0).toFixed(2);
  document.getElementById('eb-extra-stops').value = Number(b.extra_stops_fee ?? 0).toFixed(2);
  const ebVat = document.getElementById('eb-include-vat');
  if (ebVat) ebVat.checked = Number(b.vat_amount || 0) > 0 || Number(b.fare_amount || 0) === 0;
  const ebCong = document.getElementById('eb-include-congestion');
  const ebCongHint = document.getElementById('eb-congestion-hint');
  const hasExistingCong = Number(b.congestion_charge || 0) > 0;
  const detectedCong = typeof window.isAddressInCongestionZone === 'function'
    && [b.pickup_address, b.dropoff_address, ...bookingStops(b.stops)].some(window.isAddressInCongestionZone);
  if (ebCong) ebCong.checked = hasExistingCong || detectedCong;
  if (ebCongHint) {
    ebCongHint.textContent = (!hasExistingCong && detectedCong) ? '(Auto-detected in CC zone — click Save Changes to apply)' : (detectedCong ? '(In CC zone)' : '');
  }
  const ebSendConf = document.getElementById('eb-send-confirmation');
  if (ebSendConf) ebSendConf.checked = b.send_booking_confirmation !== 0;
  const ebSendArr = document.getElementById('eb-send-arrival-notification');
  if (ebSendArr) ebSendArr.checked = b.send_arrival_notification !== 0;
  const extraPrev = document.getElementById('eb-extra-stop-preview');
  if (extraPrev) { extraPrev.style.display = 'none'; extraPrev.textContent = ''; }
  document.getElementById('eb-notes').value = b.special_requests || '';
  const emailLower = String(b.customer_email || '').trim().toLowerCase();
  const existingCorp = (App.corporateAccounts || []).find(a => a.email === emailLower);
  const corpChk = document.getElementById('eb-corporate-account');
  const corpComp = document.getElementById('eb-corporate-company');
  const corpStatus = document.getElementById('eb-corporate-status');
  if (corpChk) corpChk.checked = Boolean(existingCorp);
  if (corpComp) corpComp.value = existingCorp ? (existingCorp.company_name || '') : '';
  if (corpStatus) {
    corpStatus.style.display = existingCorp ? 'block' : 'none';
    corpStatus.textContent = existingCorp ? `✓ Approved Corporate Account: ${existingCorp.company_name}` : '';
  }
  toggleEditBookingCorporate();
  openModal('modal-edit-booking');
}

function toggleEditBookingCorporate() {
  const checked = Boolean(document.getElementById('eb-corporate-account')?.checked);
  const wrap = document.getElementById('eb-corporate-company-wrap');
  if (wrap) wrap.style.display = checked ? 'block' : 'none';
}

async function submitEditBooking(e) {
  e.preventDefault();
  const bookingId = document.getElementById('eb-id').value;
  if (!bookingId) return;
  const emailVal = (document.getElementById('eb-email').value || '').trim();
  const addCorp = Boolean(document.getElementById('eb-corporate-account')?.checked);
  const sendConf = e.submitter?.name === 'send_confirmation';
  if (addCorp && (!emailVal || !emailVal.includes('@'))) {
    alert('Please enter a valid customer email address to add as a Corporate Account.');
    document.getElementById('eb-email')?.focus();
    return;
  }
  if (sendConf && (!emailVal || !emailVal.includes('@'))) {
    alert('Please enter a customer email address to send a confirmation.');
    document.getElementById('eb-email')?.focus();
    return;
  }
  const payload = {
    stops: editStops.values(),
    send_confirmation: sendConf,
    queue_for_undo: sendConf,
    pickup_datetime: document.getElementById('eb-datetime').value.replace('T', ' '),
    vehicle_class: document.getElementById('eb-vehicle').value,
    customer_name: document.getElementById('eb-name').value,
    customer_title: document.getElementById('eb-title').value,
    customer_phone: document.getElementById('eb-phone').value,
    customer_email: emailVal,
    flight_number: document.getElementById('eb-flight').value,
    pickup_address: document.getElementById('eb-pickup').value,
    dropoff_address: document.getElementById('eb-dropoff').value,
    passenger_count: parseInt(document.getElementById('eb-pax').value || 1),
    luggage_count: parseInt(document.getElementById('eb-bags').value || 0),
    fare_amount: parseFloat(document.getElementById('eb-fare').value || 165.0),
    parking_fee: parseFloat(document.getElementById('eb-parking')?.value || 0),
    waiting_fee: document.getElementById('eb-waiting').value || '0',
    extra_stops_fee: document.getElementById('eb-extra-stops').value || '0',
    include_vat: document.getElementById('eb-include-vat') ? document.getElementById('eb-include-vat').checked : true,
    congestion_charge: document.getElementById('eb-include-congestion') ? (document.getElementById('eb-include-congestion').checked ? 18.0 : 0.0) : undefined,
    send_booking_confirmation: document.getElementById('eb-send-confirmation') ? document.getElementById('eb-send-confirmation').checked : true,
    send_arrival_notification: document.getElementById('eb-send-arrival-notification') ? document.getElementById('eb-send-arrival-notification').checked : true,
    special_requests: document.getElementById('eb-notes').value,
    add_corporate_account: addCorp,
    corporate_company_name: (document.getElementById('eb-corporate-company')?.value || '').trim()
  };
  try {
    const res = await fetch(`/api/bookings/${bookingId}/edit`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.success) {
      closeModal('modal-edit-booking');
      const corpMsg = data.corporate_account ? ` Corporate account saved for ${data.corporate_account.company_name}.` : '';
      const msgTxt = payload.send_confirmation
        ? (data.queued_email ? `Saved — confirmation queued (${data.queued_email.delay_seconds || 60}s window to Retrieve Email).` : (data.confirmation_sent ? 'Saved and confirmation sent.' : 'Saved. Confirmation could not be sent.'))
        : 'Saved without emailing.';
      showToast(msgTxt + corpMsg);
      loadData();
    } else {
      alert(data.error || 'Could not update booking');
    }
  } catch (err) {
    alert('Failed to update booking');
  }
}

async function calculateEditBookingExtraStop() {
  const bookingId = document.getElementById('eb-id')?.value;
  const preview = document.getElementById('eb-extra-stop-preview');
  if (!bookingId || !preview) return;
  preview.style.display = 'block';
  preview.textContent = 'Calculating extra stop journey time and mileage…';
  try {
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/calculate-extra-stop`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        pickup_address: document.getElementById('eb-pickup').value,
        dropoff_address: document.getElementById('eb-dropoff').value,
        vehicle_class: document.getElementById('eb-vehicle').value,
        fare_amount: parseFloat(document.getElementById('eb-fare').value || 0),
        stops: editStops.values()
      })
    });
    const data = await res.json();
    if (!res.ok) throw Error(data.error || 'Could not calculate extra stop.');
    if (!data.detected || !data.calculation) {
      preview.textContent = 'No extra stop detour detected (add an intermediate stop address above to calculate extra time and mileage).';
      return;
    }
    const c = data.calculation;
    document.getElementById('eb-extra-stops').value = Number(c.extra_charge_net || 0).toFixed(2);
    preview.innerHTML = `<strong>Extra Stop Calculated:</strong> +${Math.round(c.extra_minutes)} mins · +${Number(c.extra_miles).toFixed(1)} mi `
      + `(Time £${Number(c.time_charge).toFixed(2)} + Mileage £${Number(c.mileage_charge).toFixed(2)} = <strong>£${Number(c.extra_charge_net).toFixed(2)} net</strong> · Proposed total £${Number(c.proposed_total).toFixed(2)}). Applied to field above — click Save to update.`;
  } catch (err) {
    preview.textContent = err.message || 'Could not calculate extra stop.';
  }
}

async function approveExtraStopCharge(bookingId, decision) {
  if (decision === 'DISMISS' && !confirm('Dismiss this extra stop charge without adding it to the invoice?')) return;
  const amtInput = document.getElementById('extra-approve-amt-' + bookingId);
  const amount = amtInput ? amtInput.value : undefined;
  try {
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/approve-extra-charge`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, amount })
    });
    const data = await res.json();
    if (!res.ok) throw Error(data.error || 'Could not update extra stop charge.');
    if (decision === 'APPROVE') {
      playStatusBlipSound();
      showToast(`✅ Extra stop £${Number(data.extra_stops_fee || 0).toFixed(2)} approved & added to invoice ${data.invoice_number || ''} (New total £${Number(data.total_fare || 0).toFixed(2)})!`);
    } else {
      showToast('Extra stop charge dismissed.');
    }
    loadData();
  } catch (err) {
    alert(err.message || 'Failed to resolve extra stop charge.');
  }
}

async function reinstateCompletedBooking(bookingId) {
  const b = App.bookings.find(x => x.id === bookingId);
  const ref = b ? b.confirmation_code : bookingId;
  if (!confirm(`Reinstate completed booking ${ref} back to active jobs? No email will be sent to the client.`)) return;
  try {
    const res = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/reinstate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    });
    const data = await res.json();
    if (!res.ok) throw Error(data.error || 'Could not reinstate booking.');
    playStatusBlipSound();
    showToast(`↩️ ${data.message || ('Booking ' + ref + ' reinstated to active jobs.')}`);
    loadData();
  } catch (err) {
    alert(err.message || 'Failed to reinstate booking.');
  }
}

function renderCorporateClientImportOptions() {
  const select = document.getElementById('corp-import-select');
  if (!select) return;
  const query = (document.getElementById('corp-import-filter')?.value || '').trim().toLowerCase();
  const prevVal = select.value;
  const existingEmails = new Set((App.corporateAccounts || []).map(a => String(a.email || '').trim().toLowerCase()).filter(Boolean));
  const clients = (App.invoiceClients || []).filter(c => {
    if (!c || (!c.name && !c.email)) return false;
    if (!query) return true;
    return [c.name, c.email, c.address].join(' ').toLowerCase().includes(query);
  });
  const opts = ['<option value="">Select an existing client…</option>'];
  for (const c of clients) {
    const emailLow = String(c.email || '').trim().toLowerCase();
    const already = emailLow && existingEmails.has(emailLow);
    const label = `${c.name || '(Unnamed)'}${c.email ? ` (${c.email})` : ' (no email saved)'}${already ? ' ✓ Already Corporate' : ''}`;
    opts.push(`<option value="${escapeHtml(String(c.id))}">${escapeHtml(label)}</option>`);
  }
  select.innerHTML = opts.join('');
  if (prevVal && clients.some(c => String(c.id) === String(prevVal))) {
    select.value = prevVal;
  } else if (query && clients.length === 1) {
    select.value = String(clients[0].id);
  }
}

window.fillCorporateFormFromClient = function() {
  const select = document.getElementById('corp-import-select');
  if (!select || !select.value) return;
  const client = (App.invoiceClients || []).find(c => String(c.id) === String(select.value));
  if (!client) return;
  document.getElementById('corp-id').value = '';
  document.getElementById('corp-company').value = client.name || '';
  document.getElementById('corp-email').value = client.email || '';
  if (!client.email) {
    document.getElementById('corp-email').focus();
  }
};

window.importSelectedClientToCorporate = async function() {
  const select = document.getElementById('corp-import-select');
  if (!select || !select.value) {
    alert('Please select a client from the list first.');
    return;
  }
  const client = (App.invoiceClients || []).find(c => String(c.id) === String(select.value));
  if (!client) return;
  const company = String(client.name || '').trim();
  let email = String(client.email || '').trim();
  if (!email) {
    document.getElementById('corp-company').value = company;
    document.getElementById('corp-email').value = '';
    document.getElementById('corp-email').focus();
    alert(`"${company}" has no email saved yet. Please type their email address in the Email Address box below and click Create Corporate Account.`);
    return;
  }
  try {
    const res = await fetch('/api/corporate-accounts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ company_name: company, contact_name: '', email })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not import client to corporate accounts.');
      return;
    }
    App.corporateAccounts = data.corporate_accounts || App.corporateAccounts;
    resetCorporateAccountForm();
    select.value = '';
    const filterInput = document.getElementById('corp-import-filter');
    if (filterInput) filterInput.value = '';
    renderCorporateAccounts();
    showToast(`🏢 Added ${data.account.company_name} (${data.account.email}) to Corporate Accounts!`);
    loadData();
  } catch (err) {
    alert('Failed to import client to corporate accounts.');
  }
};

function renderCorporateAccounts() {
  const accounts = App.corporateAccounts || [];
  renderCorporateClientImportOptions();
  const badge = document.getElementById('badge-corporate-count');
  if (badge) badge.textContent = String(accounts.length);

  const outboxList = document.getElementById('outbox-corporate-list');
  if (outboxList) {
    if (!accounts.length) {
      outboxList.textContent = 'None configured yet';
    } else {
      outboxList.innerHTML = accounts
        .map(a => `${escapeHtml(a.company_name)} (${escapeHtml(a.email)})`)
        .join(', ');
    }
  }

  const tbody = document.getElementById('corporate-accounts-table-body');
  if (!tbody) return;
  const search = (document.getElementById('corp-search')?.value || '').trim().toLowerCase();
  const filtered = accounts.filter(a =>
    !search ||
    (a.company_name || '').toLowerCase().includes(search) ||
    (a.contact_name || '').toLowerCase().includes(search) ||
    (a.email || '').toLowerCase().includes(search)
  );

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" style="text-align: center; color: var(--text-muted); padding: 20px;">${search ? 'No matching corporate accounts.' : 'No corporate accounts yet. Add one above.'}</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered.map(a => {
    const readyBadge = a.ready_to_invoice > 0
      ? `<span style="background: rgba(201, 184, 148, 0.2); border: 1px solid var(--gold-accent); color: var(--gold-accent); font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px; margin-left: 6px;">${a.ready_to_invoice} to invoice</span>`
      : '';
    const bookingsSummary = `${a.completed_bookings || 0} completed / ${a.total_bookings || 0} total`;
    const encodedEmail = encodeURIComponent(a.email);
    return `
      <tr>
        <td><strong>${escapeHtml(a.company_name)}</strong></td>
        <td>${escapeHtml(a.contact_name || '—')}</td>
        <td><span style="color: var(--gold-accent);">${escapeHtml(a.email)}</span></td>
        <td>${escapeHtml(bookingsSummary)}${readyBadge}</td>
        <td style="text-align: right; white-space: nowrap;">
          <button type="button" class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="viewCorporateBookings(decodeURIComponent('${encodedEmail}'))">View Jobs</button>
          <a class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px; text-decoration: none;" href="/invoices.html">Invoices</a>
          <button type="button" class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="editCorporateAccount(decodeURIComponent('${encodedEmail}'))">Edit</button>
          <button type="button" class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px; border-color: rgba(239,68,68,0.45); color: #f87171;" onclick="removeCorporateAccount(decodeURIComponent('${encodedEmail}'))">Remove</button>
        </td>
      </tr>
    `;
  }).join('');
}

function resetCorporateAccountForm() {
  const form = document.getElementById('corporate-account-form');
  if (form) form.reset();
  const idInput = document.getElementById('corp-id');
  if (idInput) idInput.value = '';
  const title = document.getElementById('corp-form-title');
  if (title) title.textContent = '🏢 Create Corporate Account';
  const btn = document.getElementById('btn-save-corporate');
  if (btn) btn.textContent = 'Create Corporate Account';
  const cancelBtn = document.getElementById('btn-cancel-corporate');
  if (cancelBtn) cancelBtn.style.display = 'none';
}

function editCorporateAccount(email) {
  const acct = (App.corporateAccounts || []).find(a => a.email === String(email || '').toLowerCase());
  if (!acct) return;
  document.getElementById('corp-id').value = acct.id ? String(acct.id) : '';
  document.getElementById('corp-company').value = acct.company_name || '';
  document.getElementById('corp-contact').value = acct.contact_name || '';
  document.getElementById('corp-email').value = acct.email || '';
  document.getElementById('corp-form-title').textContent = `✏️ Edit Corporate Account (${acct.company_name})`;
  document.getElementById('btn-save-corporate').textContent = 'Save Changes';
  document.getElementById('btn-cancel-corporate').style.display = 'inline-flex';
  document.getElementById('corp-company').focus();
}

async function submitCorporateAccount(e) {
  e.preventDefault();
  const btn = document.getElementById('btn-save-corporate');
  const idVal = document.getElementById('corp-id').value;
  const payload = {
    id: idVal ? Number(idVal) : null,
    company_name: document.getElementById('corp-company').value.trim(),
    contact_name: document.getElementById('corp-contact').value.trim(),
    email: document.getElementById('corp-email').value.trim()
  };
  if (btn) btn.disabled = true;
  try {
    const res = await fetch('/api/corporate-accounts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not save corporate account.');
      return;
    }
    App.corporateAccounts = data.corporate_accounts || App.corporateAccounts;
    resetCorporateAccountForm();
    renderCorporateAccounts();
    showToast(`🏢 Corporate account saved: ${data.account.company_name} (${data.account.email})`);
    loadData();
  } catch (err) {
    alert('Failed to save corporate account.');
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function removeCorporateAccount(email) {
  const acct = (App.corporateAccounts || []).find(a => a.email === String(email || '').toLowerCase());
  const label = acct ? `${acct.company_name} (${acct.email})` : email;
  if (!confirm(`Remove corporate account ${label}? Future bookings using this email will require card payment.`)) return;
  try {
    const res = await fetch('/api/corporate-accounts/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: acct?.id || null, email })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      alert(data.error || 'Could not remove corporate account.');
      return;
    }
    App.corporateAccounts = data.corporate_accounts || [];
    renderCorporateAccounts();
    showToast(`Removed corporate account ${email}`);
    loadData();
  } catch (err) {
    alert('Failed to remove corporate account.');
  }
}

function viewCorporateBookings(email) {
  switchTab('jobs');
  const search = document.getElementById('jobs-search-input');
  if (search) search.value = email || '';
  renderJobsList();
}

function toggleExpandFleetRow(chId, evt) {
  if (evt) {
    const tag = (evt.target && evt.target.tagName || '').toUpperCase();
    if (['SELECT', 'OPTION', 'BUTTON', 'A', 'INPUT'].includes(tag) || evt.target.closest('button, select, a')) {
      return;
    }
  }
  if (App.expandedFleetIds.has(chId)) {
    App.expandedFleetIds.delete(chId);
  } else {
    App.expandedFleetIds.add(chId);
  }
  renderFleetThinTable();
}

function renderFleetThinTable() {
  const tbody = document.getElementById('fleet-thin-table-body');
  if (!tbody) return;

  if (!App.chauffeurs || App.chauffeurs.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:24px;color:var(--text-muted);">No vehicles in fleet. Click "+ Add / Edit Vehicle & Driver".</td></tr>`;
    return;
  }

  tbody.innerHTML = App.chauffeurs.map(ch => {
    const isExpanded = App.expandedFleetIds.has(ch.id);
    const isAvail = ch.status === 'AVAILABLE';
    const assignedJobs = App.bookings.filter(b => b.chauffeur_id === ch.id && b.status !== 'COMPLETED' && b.status !== 'CANCELLED');

    const mainRow = `
      <tr class="excel-thin-row ${isExpanded ? 'expanded' : ''}" onclick="toggleExpandFleetRow('${escapeHtml(ch.id)}', event)" title="Click row to expand vehicle &amp; chauffeur details">
        <td>
          <div class="excel-first-col-inner">
            <span class="excel-expand-icon">${isExpanded ? '▾' : '▸'}</span>
            <strong style="font-family:monospace;color:var(--gold);background:rgba(201,184,148,0.14);padding:2px 6px;border-radius:4px;">${escapeHtml(ch.license_plate)}</strong>
            <span class="mobile-thin-summary">
              <strong style="color:#fff;">${escapeHtml(ch.vehicle_model)}</strong>
              <span style="color:var(--text-muted);">•</span>
              <strong style="color:#fff;">👤 ${escapeHtml(ch.name)}</strong>
            </span>
          </div>
        </td>
        <td><strong style="color:#fff;">${escapeHtml(ch.vehicle_model)}</strong></td>
        <td><span style="color:var(--gold);">${escapeHtml(formatVehTierLabel(ch.vehicle_class))}</span></td>
        <td><strong style="color:#fff;">👤 ${escapeHtml(ch.name)}</strong></td>
        <td><a href="tel:${escapeHtml(ch.phone)}" style="color:var(--gold);text-decoration:none;" onclick="event.stopPropagation()">📞 ${escapeHtml(ch.phone)}</a></td>
        <td><span style="color:var(--text-muted);">👥 ${ch.passenger_capacity || 4} Pax · 🧳 ${ch.luggage_capacity || 2} Bags</span></td>
        <td>
          <span style="padding:2px 8px;border-radius:4px;font-size:11px;font-weight:700;background:${isAvail ? 'rgba(52,211,153,0.15)' : 'rgba(251,191,36,0.15)'};color:${isAvail ? '#34d399' : '#fbbf24'};">
            ${isAvail ? '🟢 Available' : '🚗 On Trip'}
          </span>
        </td>
        <td style="text-align:right;" onclick="event.stopPropagation()">
          <div style="display:inline-flex;gap:4px;justify-content:flex-end;flex-wrap:wrap;">
            <button type="button" class="excel-act-btn gold" onclick="sendDriverAppInvite('${escapeHtml(ch.id)}')" title="Send Chauffeur App to Driver's Phone via WhatsApp / Copy Link">📲 Send App</button>
            <button type="button" class="excel-act-btn" onclick="openDriverCommsModal('${escapeHtml(ch.id)}')" title="Direct Live Chat with Chauffeur">💬 Chat</button>
            <button type="button" class="excel-act-btn" onclick="toggleCarStatus('${escapeHtml(ch.id)}')">${isAvail ? 'Mark On Trip' : 'Mark Available'}</button>
            <button type="button" class="excel-act-btn gold" onclick="openFleetManageModal(); editFleetChauffeur('${escapeHtml(ch.id)}')">✏️ Edit</button>
            <button type="button" class="excel-act-btn danger" onclick="deleteFleetChauffeur('${escapeHtml(ch.id)}')">🗑️</button>
          </div>
        </td>
      </tr>
    `;

    if (!isExpanded) return mainRow;

    const driverAppUrl = getDriverAppInstallUrl();
    const expandRow = `
      <tr class="excel-expand-row">
        <td colspan="8">
          <div class="excel-expand-drawer">
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">🚘 Vehicle &amp; Verification</div>
              <div><strong>Model:</strong> <span style="color:#fff;">${escapeHtml(ch.vehicle_model)}</span></div>
              <div style="margin-top:4px;"><strong>Registration Plate:</strong> <span style="color:var(--gold);font-family:monospace;">${escapeHtml(ch.license_plate)}</span></div>
              <div style="margin-top:4px;"><strong>PCO / Licence Ref:</strong> <span style="color:#34d399;">${escapeHtml(ch.pco_license || 'Verified On File')}</span></div>
              <div style="margin-top:4px;"><strong>Call sign:</strong> <span style="color:var(--gold);font-family:monospace;">${escapeHtml(ch.call_sign || '')}</span></div>
            </div>
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">👤 Chauffeur Profile &amp; App Link</div>
              <div><strong>Chauffeur:</strong> <span style="color:#fff;">${escapeHtml(ch.name)}</span> (${ch.rating || '5.0'}★ • ${ch.trips_count || 0} Trips)</div>
              <div style="margin-top:4px;"><strong>Direct Mobile:</strong> <a href="tel:${escapeHtml(ch.phone)}" style="color:var(--gold);">${escapeHtml(ch.phone)}</a></div>
              <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;">
                <button type="button" class="excel-act-btn gold" onclick="sendDriverAppInvite('${escapeHtml(ch.id)}')">📲 Send App via WhatsApp</button>
                <button type="button" class="excel-act-btn" onclick="copyDriverAppLink('${escapeHtml(ch.id)}')">🔗 Copy App Link</button>
                <a href="${driverAppUrl}" target="_blank" class="excel-act-btn" style="text-decoration:none;">↗ Open Chauffeur App</a>
              </div>
            </div>
            <div class="excel-drawer-box">
              <div class="excel-drawer-title">📋 Active Assigned Runs (${assignedJobs.length})</div>
              ${assignedJobs.length === 0
                ? `<div style="color:var(--text-muted);">No active runs assigned right now.</div>`
                : assignedJobs.map(j => `<div style="margin-bottom:4px;"><strong style="color:var(--gold);">${escapeHtml(j.confirmation_code)}</strong> (${escapeHtml(j.pickup_datetime)}): ${escapeHtml(j.customer_name)}</div>`).join('')
              }
              <div style="margin-top:10px;display:flex;gap:6px;flex-wrap:wrap;">
                <button type="button" class="excel-act-btn gold" onclick="openDriverCommsModal('${escapeHtml(ch.id)}')">💬 Message Driver</button>
                <button type="button" class="excel-act-btn" onclick="openFleetManageModal(); editFleetChauffeur('${escapeHtml(ch.id)}')">✏️ Edit Vehicle / Chauffeur</button>
              </div>
            </div>
          </div>
        </td>
      </tr>
    `;

    return mainRow + expandRow;
  }).join('');
}

async function inlineAllocateVehicle(bookingId, chauffeurId) {
  try {
    const res = await fetch(`/api/bookings/${bookingId}/allocate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chauffeur_id: chauffeurId })
    });
    const data = await res.json();
    if (data.success) {
      playStatusBlipSound();
      if (chauffeurId === 'UNALLOCATE') {
        showToast('Job marked as Unallocated.');
      } else {
        showToast(`🚘 Allocated ${data.chauffeur ? data.chauffeur.name + ' [' + data.chauffeur.license_plate + ']' : ''} & notified customer!`);
      }
      loadData();
    } else {
      alert(data.error || 'Could not allocate vehicle');
      loadData();
    }
  } catch (err) {
    showToast('Failed to update allocation');
  }
}

async function inlineChangeStatus(bookingId, action) {
  if (action === 'UNALLOCATE') {
    await inlineAllocateVehicle(bookingId, 'UNALLOCATE');
    return;
  }
  await triggerAction(bookingId, action);
}

function openModal(modalId) {
  const el = document.getElementById(modalId);
  if (el) el.style.display = 'flex';
}

function openFleetManageModal() {
  resetFleetForm();
  renderFleetManageList();
  openModal('modal-fleet-manage');
}

function resetFleetForm() {
  const f = document.getElementById('fleet-manage-form');
  if (f) f.reset();
  const idEl = document.getElementById('fm-id');
  if (idEl) idEl.value = '';
  const titleEl = document.getElementById('fleet-form-title');
  if (titleEl) titleEl.textContent = '+ Add New Chauffeur & Vehicle';
}

function editFleetChauffeur(chId) {
  const ch = App.chauffeurs.find(c => c.id === chId);
  if (!ch) return;
  document.getElementById('fm-id').value = ch.id;
  document.getElementById('fm-name').value = ch.name || '';
  document.getElementById('fm-call-sign').value = ch.call_sign || '';
  document.getElementById('fm-phone').value = ch.phone || '';
  document.getElementById('fm-model').value = ch.vehicle_model || '';
  document.getElementById('fm-plate').value = ch.license_plate || '';
  document.getElementById('fm-bag-capacity').value = ch.luggage_capacity ?? '';
  document.getElementById('fm-class').value = ch.vehicle_class || 'mercedes_s_class';
  const pcoEl = document.getElementById('fm-pco');
  if (pcoEl) pcoEl.value = ch.pco_license || '';
  const pinEl = document.getElementById('fm-pin');
  if (pinEl) pinEl.value = '';
  const verEl = document.getElementById('fm-verified');
  if (verEl) verEl.checked = Number(ch.docs_verified) !== 0;
  const titleEl = document.getElementById('fleet-form-title');
  if (titleEl) titleEl.textContent = `✏️ Editing ${ch.name} [${ch.license_plate}]`;
}

function renderFleetManageList() {
  const container = document.getElementById('fleet-manage-list');
  if (!container) return;
  container.innerHTML = App.chauffeurs.map(ch => `
    <div style="background:#141b18;border:1px solid var(--border);border-radius:6px;padding:10px 14px;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
      <div>
        <div style="font-weight:700;color:#fff;font-size:13.5px;">
          👤 ${escapeHtml(ch.name)}
          <span style="color:var(--gold);font-family:monospace;">[${escapeHtml(ch.license_plate)}]</span>
          <span style="color:#34d399;font-size:11px;margin-left:6px;">${escapeHtml(ch.call_sign || '')} · ${ch.driver_pin && ch.driver_pin !== '1234' ? 'Password set' : 'Set password'}</span>
        </div>
        <div style="font-size:12px;color:var(--text-muted);">${escapeHtml(ch.vehicle_model)} • 📞 ${escapeHtml(ch.phone)} ${ch.pco_license ? '• PCO: ' + escapeHtml(ch.pco_license) : ''}</div>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-gold" style="padding:5px 10px;font-size:11.5px;" onclick="sendDriverAppInvite('${escapeHtml(ch.id)}')">📲 Send App to Phone</button>
        <button type="button" class="btn btn-secondary" style="padding:5px 10px;font-size:11.5px;" onclick="copyDriverAppLink('${escapeHtml(ch.id)}')">🔗 Copy Link</button>
        <button type="button" class="btn btn-secondary" style="padding:5px 10px;font-size:11.5px;" onclick="editFleetChauffeur('${escapeHtml(ch.id)}')">✏️ Edit</button>
        <button type="button" class="btn btn-secondary" style="padding:5px 10px;font-size:11.5px;border-color:rgba(239,68,68,0.4);color:#f87171;" onclick="deleteFleetChauffeur('${escapeHtml(ch.id)}')">🗑️</button>
      </div>
    </div>
  `).join('');
}

async function saveFleetChauffeur(e) {
  e.preventDefault();
  const id = document.getElementById('fm-id').value;
  const existing = App.chauffeurs.find(ch => ch.id === id);
  const luggageCapacity = document.getElementById('fm-bag-capacity').valueAsNumber;
  const payload = {
    id,
    email: existing?.email,
    passenger_capacity: existing?.passenger_capacity,
    luggage_capacity: Number.isNaN(luggageCapacity) ? existing?.luggage_capacity : luggageCapacity,
    name: document.getElementById('fm-name').value,
    call_sign: document.getElementById('fm-call-sign').value,
    phone: document.getElementById('fm-phone').value,
    vehicle_model: document.getElementById('fm-model').value,
    license_plate: document.getElementById('fm-plate').value,
    vehicle_class: document.getElementById('fm-class').value,
    pco_license: document.getElementById('fm-pco')?.value || '',
    driver_pin: document.getElementById('fm-pin')?.value || undefined,
    docs_verified: document.getElementById('fm-verified')?.checked ?? true
  };
  try {
    const res = await fetch('/api/chauffeurs/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (data.success) {
      showToast('🚘 Verified chauffeur & vehicle saved! Tap "📲 Send App to Phone" to share their app.');
      resetFleetForm();
      await loadData();
      renderFleetManageList();
    } else {
      alert(data.error || 'Could not save vehicle & driver');
    }
  } catch (err) {
    alert('Failed to save vehicle & driver');
  }
}

function getDriverAppInstallUrl() {
  return new URL('/driver/', window.location.origin).href;
}

function copyDriverAppLink(chId) {
  const ch = App.chauffeurs.find(c => c.id === chId);
  if (!ch) return;
  const url = getDriverAppInstallUrl();
  navigator.clipboard?.writeText(url);
  showToast(`🔗 Chauffeur App link copied for ${ch.name}!`);
}

function sendDriverAppInvite(chId) {
  const ch = App.chauffeurs.find(c => c.id === chId);
  if (!ch) return;
  const url = getDriverAppInstallUrl();
  const cleanPhone = (ch.phone || '').replace(/[^0-9]/g, '');
  const msg = [
    `🚘 *GA Chauffeur Services — Verified Chauffeur App*`,
    `Hello ${ch.name}, your chauffeur profile is ready.`,
    ``,
    `📲 *Install Your Personal Chauffeur App:*`,
    url,
    ``,
    `*Call sign:* ${ch.call_sign}`,
    `🔑 Use the password provided by Dispatch.`,
    `(Open the link in Safari on your iPhone -> tap Share -> "Add to Home Screen". Allocated jobs & live Dispatch chat will appear there automatically.)`
  ].join('\n');
  navigator.clipboard?.writeText(url);
  const waUrl = cleanPhone
    ? `https://wa.me/${cleanPhone}?text=${encodeURIComponent(msg)}`
    : `https://wa.me/?text=${encodeURIComponent(msg)}`;
  window.open(waUrl, '_blank');
  showToast(`📲 Opening WhatsApp to send ${ch.name}'s Chauffeur App link!`);
}

function checkIncomingDriverMessages(messages) {
  if (!Array.isArray(messages)) return;
  const unreadDriverMsgs = messages.filter(m => m.sender_role === 'DRIVER' && Number(m.is_read) === 0);

  ['badge-driver-msgs', 'tab-badge-driver-msgs', 'm-driver-msg-badge'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (unreadDriverMsgs.length > 0) {
      el.style.display = 'inline-block';
      el.textContent = unreadDriverMsgs.length;
    } else {
      el.style.display = 'none';
    }
  });

  updateDispatchAlarm();
}

function openUnreadChauffeurMessage() {
  const unread = App.driverMessages.find(m => m.sender_role === 'DRIVER' && !Number(m.is_read));
  if (unread) openDriverCommsModal(unread.chauffeur_id);
}

function openDriverCommsModal(chauffeurId) {
  if (chauffeurId) {
    App.activeCommsChauffeurId = chauffeurId;
  } else if (!App.activeCommsChauffeurId && App.chauffeurs.length > 0) {
    const unread = (App.driverMessages || []).find(m => m.sender_role === 'DRIVER' && Number(m.is_read) === 0);
    App.activeCommsChauffeurId = unread ? unread.chauffeur_id : App.chauffeurs[0].id;
  }
  renderDriverCommsModal();
  openModal('modal-driver-comms');
  markDriverMessagesRead(App.activeCommsChauffeurId);
}

function selectCommsChauffeur(chId) {
  App.activeCommsChauffeurId = chId;
  renderDriverCommsModal();
  markDriverMessagesRead(chId);
}

async function markDriverMessagesRead(chId) {
  if (!chId) return;
  try {
    const ids = App.driverMessages.filter(message =>
      message.chauffeur_id === chId && message.sender_role === 'DRIVER' && !Number(message.is_read)
    ).map(message => message.id);
    if (!ids.length) return;
    const response = await fetch('/api/driver-messages/mark-read', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chauffeur_id: chId, ids })
    });
    if (!response.ok) return;
    (App.driverMessages || []).forEach(m => {
      if (ids.includes(m.id)) m.is_read = 1;
    });
    checkIncomingDriverMessages(App.driverMessages);
  } catch (_) {}
}

function renderDriverCommsModal() {
  const sel = document.getElementById('comms-driver-select');
  const chatBox = document.getElementById('comms-chat-history');
  if (!sel || !chatBox) return;

  if (!App.activeCommsChauffeurId && App.chauffeurs.length > 0) {
    App.activeCommsChauffeurId = App.chauffeurs[0].id;
  }

  sel.innerHTML = App.chauffeurs.map(ch => {
    const unreadCnt = (App.driverMessages || []).filter(m => m.chauffeur_id === ch.id && m.sender_role === 'DRIVER' && Number(m.is_read) === 0).length;
    return `<option value="${escapeHtml(ch.id)}" ${ch.id === App.activeCommsChauffeurId ? 'selected' : ''}>${escapeHtml(ch.name)} • ${escapeHtml(ch.vehicle_model)} [${escapeHtml(ch.license_plate)}]${unreadCnt > 0 ? ` (${unreadCnt} new)` : ''}</option>`;
  }).join('');

  const ch = App.chauffeurs.find(c => c.id === App.activeCommsChauffeurId);
  const msgs = (App.driverMessages || []).filter(m => m.chauffeur_id === App.activeCommsChauffeurId);
  if (msgs.length === 0) {
    chatBox.innerHTML = `<div style="margin:auto;text-align:center;color:var(--text-muted);font-size:12.5px;">No messages with ${ch ? escapeHtml(ch.name) : 'this chauffeur'} yet.</div>`;
  } else {
    chatBox.innerHTML = msgs.map(m => {
      const isDriver = m.sender_role === 'DRIVER';
      return `
        <div style="align-self:${isDriver ? 'flex-start' : 'flex-end'};max-width:82%;background:${isDriver ? '#1f2b25' : 'var(--gold)'};color:${isDriver ? '#fff' : '#121715'};border:1px solid ${isDriver ? 'var(--gold)' : 'var(--gold)'};padding:8px 12px;border-radius:10px;font-size:13px;">
          <div style="font-weight:${isDriver ? '500' : '700'};">${escapeHtml(m.message)}</div>
          <div style="font-size:10px;opacity:0.75;margin-top:3px;">${isDriver ? '🚘 ' + escapeHtml(m.sender_name) : '🛡️ Dispatch Control'} • ${escapeHtml((m.created_at || '').slice(11, 16))}</div>
        </div>
      `;
    }).join('');
    chatBox.scrollTop = chatBox.scrollHeight;
  }
}

async function submitDispatchReplyToDriver(e) {
  e.preventDefault();
  const inp = document.getElementById('comms-reply-input');
  const text = inp ? inp.value.trim() : '';
  if (!text || !App.activeCommsChauffeurId) return;
  inp.value = '';
  try {
    const res = await fetch('/api/driver-messages/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chauffeur_id: App.activeCommsChauffeurId,
        message: text
      })
    });
    const data = await res.json();
    if (data.success) {
      playStatusBlipSound();
      await loadData();
      renderDriverCommsModal();
    }
  } catch (err) {
    showToast('Could not send message');
  }
}

async function deleteFleetChauffeur(chId) {
  if (!confirm('Remove this vehicle & chauffeur from your fleet roster?')) return;
  try {
    const res = await fetch('/api/chauffeurs/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: chId })
    });
    const data = await res.json();
    if (data.success) {
      showToast('Vehicle & chauffeur removed.');
      await loadData();
      renderFleetManageList();
    }
  } catch (err) {}
}

// Live Action execution
async function triggerAction(bookingId, action) {
  if (action === 'CANCEL') {
    renderJobsList();
    openCancelBookingModal(bookingId);
    return;
  }
  try {
    const res = await fetch(`/api/bookings/${bookingId}/action`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, actor: 'Dispatch Console' })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.details || `Status updated: ${action}`);
      loadData();
    } else {
      showToast(data.error || 'Action failed');
      renderJobsList();
    }
  } catch (err) {
    showToast('Action failed');
    renderJobsList();
  }
}

async function captureBookingPayment(bookingId, amount) {
  if (!confirm(`Capture pre-authorised hold of £${parseFloat(amount).toFixed(2)} now?`)) return;
  try {
    const res = await fetch(`/api/bookings/${bookingId}/capture-payment`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ amount })
    });
    const data = await res.json();
    if (data.success) {
      showToast(`Payment of £${parseFloat(amount).toFixed(2)} captured successfully!`);
      loadData();
    } else {
      showToast(data.error || 'Capture failed');
    }
  } catch (e) {
    showToast('Failed to connect to dispatch');
  }
}

// Allocate Modal
function allocationVehicleClass(value) {
  const key = String(value || '').toLowerCase().trim().replace(/[‐‑‒–—]/g, '-');
  if (/^(mercedes_v_class|luxury_van)$|\bv[ -]?class\b|\bv[ -]?(220|250|300)\b/.test(key)) return 'mercedes_v_class';
  if (/^(range_rover_autobiography|executive_suv)$|\brange rover\b/.test(key)) return 'range_rover_autobiography';
  if (/^(mercedes_s_class|first_class|business_sedan)$|\bs[ -]?class\b|\bs[ -]?(350|400|450|500|560|580|600|63|65)e?\b/.test(key)) return 'mercedes_s_class';
  return '';
}

async function openAllocateModal(bookingId) {
  App.allocatingJobId = bookingId;
  const booking = App.bookings.find(b => b.id === bookingId);
  if (!booking) return;

  const summary = document.getElementById('modal-job-summary');
  if (summary) {
    summary.innerHTML = `
      <strong>${escapeHtml(booking.confirmation_code)}</strong>: ${escapeHtml(booking.customer_name)}<br>
      ${escapeHtml(booking.pickup_address)} &rarr; ${escapeHtml(booking.dropoff_address)}
    `;
  }

  const choiceList = document.querySelector('#modal-allocate .car-choice-list');
  const bookedClass = allocationVehicleClass(booking.vehicle_class);
  let fleet;
  try {
    const response = await fetch('/api/dispatch/fleet');
    if (!response.ok) throw Error();
    fleet = await response.json();
  } catch {
    showToast('Could not load fleet vehicles.');
    return;
  }
  if (App.allocatingJobId !== bookingId) return;
  const matchingVehicles = fleet.vehicles.filter(vehicle => {
    const configured = allocationVehicleClass(vehicle.vehicle_class);
    const model = allocationVehicleClass(vehicle.vehicle_model);
    return vehicle.license_plate && bookedClass && bookedClass === configured && (!model || model === configured);
  });
  const vehicles = matchingVehicles;
  if (choiceList) {
    const canEmailClient = Boolean(booking.customer_email && String(booking.customer_email).includes('@'));
    const defaultSendAlloc = canEmailClient && booking.send_booking_confirmation !== 0;
    choiceList.innerHTML = vehicles.length ? `
      <form id="allocate-vehicle-form">
        <label for="allocation-vehicle">Vehicle</label>
        <select required id="allocation-vehicle" class="dispatch-job-action">
          <option value="">Select vehicle</option>
          ${vehicles.map(vehicle => `<option value="fleet:${escapeHtml(vehicle.id)}">${escapeHtml(vehicle.vehicle_model)} · ${escapeHtml(vehicle.license_plate)}</option>`).join('')}
        </select>
        <label for="allocation-chauffeur">Chauffeur</label>
        <select required id="allocation-chauffeur" class="dispatch-job-action">
          <option value="">Select chauffeur</option>
          ${App.chauffeurs.map(ch => `<option value="${escapeHtml(ch.id)}">${escapeHtml([ch.call_sign, ch.name].filter(Boolean).join(' · '))}</option>`).join('')}
        </select>
        <label style="display:flex;align-items:center;gap:8px;margin:8px 0 12px;font-size:12.5px;color:#e2e8f0;cursor:${canEmailClient ? 'pointer' : 'not-allowed'};opacity:${canEmailClient ? '1' : '0.6'};">
          <input type="checkbox" id="allocation-send-email" ${defaultSendAlloc ? 'checked' : ''} ${canEmailClient ? '' : 'disabled'} style="width:15px;height:15px;accent-color:#c9b894;">
          <span>Email chauffeur &amp; vehicle details to client${canEmailClient ? ` (${escapeHtml(booking.customer_email)})` : ' (no client email on booking)'}</span>
        </label>
        <button type="submit" class="btn btn-gold">Allocate vehicle and chauffeur</button>
      </form>
    ` : '<p>No fleet vehicles match the booked vehicle class.</p>';
    const form = document.getElementById('allocate-vehicle-form');
    if (form) {
      const vehicle = document.getElementById('allocation-vehicle');
      const chauffeur = document.getElementById('allocation-chauffeur');
      const sendEmailEl = document.getElementById('allocation-send-email');
      chauffeur.value = booking.chauffeur_id || '';
      const assigned = vehicles.find(candidate => candidate.license_plate === booking.license_plate);
      if (assigned) vehicle.value = 'fleet:' + assigned.id;
      chauffeur.onchange = () => {
        const profile = fleet.chauffeurs.find(entry => entry.id === chauffeur.value);
        const car = vehicles.find(entry => entry.id === profile?.fleet_vehicle_id);
        vehicle.value = car ? 'fleet:' + car.id : '';
      };
      if (!assigned && chauffeur.value) chauffeur.onchange();
      form.onsubmit = async event => {
        event.preventDefault();
        const submit = form.querySelector('button');
        submit.disabled = true;
        try {
          const sendAllocEmail = Boolean(sendEmailEl && !sendEmailEl.disabled && sendEmailEl.checked);
          await assignVehicle(chauffeur.value, vehicle.value, sendAllocEmail);
        } finally {
          submit.disabled = false;
        }
      };
    }
  }

  document.getElementById('modal-allocate').style.display = 'flex';
}

async function assignVehicle(chauffeurId, vehicleId, sendAllocationEmail = true) {
  if (!App.allocatingJobId) return;

  try {
    const res = await fetch(`/api/bookings/${App.allocatingJobId}/allocate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chauffeur_id: chauffeurId,
        vehicle_id: vehicleId,
        send_allocation_email: Boolean(sendAllocationEmail)
      })
    });
    const data = await res.json();
    if (data.success) {
      closeModal('modal-allocate');
      if (sendAllocationEmail) {
        if (data.allocation_email_sent) {
          showToast('✅ Vehicle & chauffeur allocated — driver details emailed to client.');
        } else if (data.allocation_email_note) {
          showToast(`⚠️ Allocated, but driver details email failed: ${data.allocation_email_note}`);
        } else {
          showToast('Vehicle and chauffeur allocated.');
        }
      } else {
        showToast('Vehicle and chauffeur allocated (no email sent).');
      }
      loadData();
    } else {
      showToast(data.error || 'Unable to allocate this vehicle.');
    }
  } catch {
    showToast('Unable to reach Dispatch.');
  }
}

function closeModal(modalId) {
  const el = document.getElementById(modalId);
  if (el) el.style.display = 'none';
}

// Driver Handset View
function changeDriverCar(carId) {
  App.activeDriverCarId = carId;
  renderDriverView();
}

function renderDriverView() {
  const container = document.getElementById('driver-trip-view');
  if (!container) return;

  const ch = App.chauffeurs.find(c => c.id === App.activeDriverCarId) || App.chauffeurs[0];
  if (!ch) return;

  const assignedJobs = App.bookings.filter(b => b.chauffeur_id === ch.id && b.status !== 'COMPLETED' && b.status !== 'CANCELLED');
  const appUrl = getDriverAppInstallUrl();

  const installCardHtml = `
    <div style="background:#141b18;border:1px solid var(--gold-border);border-radius:10px;padding:14px 16px;margin-bottom:14px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
      <div>
        <div style="font-size:11px;font-weight:700;color:var(--gold);text-transform:uppercase;letter-spacing:0.08em;">📲 Standalone Chauffeur Phone App</div>
        <div style="font-size:13px;color:#fff;margin-top:3px;"><strong>${escapeHtml(ch.name)}</strong> • ${escapeHtml(ch.vehicle_model)} [${escapeHtml(ch.license_plate)}] • <strong style="color:var(--gold);">${escapeHtml(ch.call_sign || '')}</strong></div>
      </div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;">
        <button type="button" class="btn btn-gold" style="padding:7px 12px;font-size:12px;" onclick="sendDriverAppInvite('${escapeHtml(ch.id)}')">📲 Send App to Driver's Phone</button>
        <button type="button" class="btn btn-secondary" style="padding:7px 12px;font-size:12px;" onclick="openDriverCommsModal('${escapeHtml(ch.id)}')">💬 Live Chauffeur Chat</button>
        <a href="${appUrl}" target="_blank" class="btn btn-secondary" style="padding:7px 12px;font-size:12px;text-decoration:none;">↗ Open Chauffeur App</a>
      </div>
    </div>
  `;

  if (assignedJobs.length === 0) {
    container.innerHTML = installCardHtml + `
      <div style="text-align: center; padding: 36px 20px; color: var(--text-muted);">
        <div style="font-size: 36px; margin-bottom: 10px;">🟢</div>
        <h3 style="color: #fff; margin-bottom: 6px;">${escapeHtml(ch.name)} • ${escapeHtml(ch.vehicle_model)} [${escapeHtml(ch.license_plate)}]</h3>
        <p style="font-size: 13px;">Currently Available &amp; Ready for Assigned Runs</p>
      </div>
    `;
    return;
  }

  const driverStages = [
    { action: 'CONFIRMED', match: ['PENDING', 'ASSIGNED', 'CONFIRMED', 'ACCEPTED'], label: '1. ✓ Confirmed' },
    { action: 'EN_ROUTE_PICKUP', match: ['EN_ROUTE'], label: '2. 🚗 En Route' },
    { action: 'ARRIVED', match: ['ARRIVED'], label: '3. 📍 Arrived' },
    { action: 'ON_BOARD', match: ['ON_BOARD'], label: '4. 🟢 POB (Passenger On Board)' },
    { action: 'NEXT_STOP', match: ['NEXT_STOP'], label: '5. ➡️ Next Stop' },
    { action: 'DROPPED_OFF', match: ['DROPPED_OFF'], label: '6. 🛬 Dropped Off' },
    { action: 'COMPLETED', match: ['COMPLETED'], label: '7. 🏁 Job is Complete' }
  ];

  container.innerHTML = installCardHtml + assignedJobs.map(b => {
    const cleanPhone = (b.customer_phone || '').replace(/[^0-9+]/g, '');
    const mapsPu = googleDirections(b.pickup_address);
    const mapsDo = googleDirections(b.dropoff_address);

    const stageBtns = driverStages.map(st => {
      const isCurrent = st.match.includes(b.status);
      const bgStyle = isCurrent
        ? 'background: #10b981; color: #052e16; border-color: #10b981; font-weight: 800;'
        : '';
      return `<button class="btn btn-gold btn-block" style="margin-bottom: 8px; ${bgStyle}" onclick="triggerAction('${b.id}', '${st.action}')">${st.label}${isCurrent ? ' (CURRENT)' : ''}</button>`;
    }).join('');

    return `
      <div style="background: #111116; border: 1px solid ${b.status === 'ON_BOARD' ? '#10b981' : 'var(--gold-border)'}; border-radius: 12px; padding: 20px; display: flex; flex-direction: column; gap: 14px; margin-bottom: 16px;">
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <div>
            <span class="job-ref-code">${escapeHtml(b.confirmation_code)}</span>
            <div style="font-size: 13px; color: var(--gold); font-weight: 700; margin-top: 2px;">📅 ${escapeHtml(b.pickup_datetime)}</div>
          </div>
          <span class="status-badge ${b.status.toLowerCase()}">${escapeHtml(b.status.replace('_', ' '))}</span>
        </div>

        <div>
          <div style="font-size: 20px; font-weight: 700; color: #fff;">${escapeHtml(b.customer_name)}</div>
          <div style="font-size: 13px; color: var(--gold-accent); margin-top: 4px; display: flex; gap: 12px; align-items: center; flex-wrap: wrap;">
            <a href="tel:${cleanPhone}" style="color: var(--gold); text-decoration: none; font-weight: 700;">📞 Call ${escapeHtml(b.customer_phone)}</a>
            <a href="https://wa.me/${cleanPhone.replace('+', '')}" target="_blank" style="color: #4ade80; text-decoration: none; font-weight: 700;">💬 WhatsApp</a>
            <span style="color: var(--text-muted);">👥 ${b.passenger_count || 1} Pax · 🧳 ${b.luggage_count || 0} Bags</span>
          </div>
        </div>

        <div style="background: #09090c; border-radius: 8px; padding: 12px; font-size: 13px;">
          <div style="display: flex; justify-content: space-between; align-items: center;">
            <span style="color: var(--gold-accent); font-weight: 700; font-size: 11px;">PICKUP:</span>
            <a href="${mapsPu}" target="_blank" style="color: #38bdf8; font-size: 11.5px; text-decoration: none; font-weight: 700;">Google Maps ↗</a>
          </div>
          <div style="color: #fff; margin: 3px 0 10px;">${escapeHtml(b.pickup_address)}</div>
          <div style="display: flex; justify-content: space-between; align-items: center;">
            <span style="color: #38bdf8; font-weight: 700; font-size: 11px;">DESTINATION:</span>
            <a href="${mapsDo}" target="_blank" style="color: #38bdf8; font-size: 11.5px; text-decoration: none; font-weight: 700;">Google Maps ↗</a>
          </div>
          <div style="color: #fff; margin-top: 3px;">${escapeHtml(b.dropoff_address)}</div>
          ${b.flight_number ? `<div style="margin-top: 8px; color: #38bdf8; font-weight: 700;">✈️ Flight: ${escapeHtml(b.flight_number)}</div>` : ''}
          ${b.special_requests ? `<div style="margin-top: 8px; color: #fde68a;">📝 Notes: ${escapeHtml(b.special_requests)}</div>` : ''}
        </div>

        <div style="margin-top: 6px;">
          ${stageBtns}
        </div>
      </div>
    `;
  }).join('');
}

// Intake Form Logic, Smart Autocomplete, & Live VAT Pricing Engine
let editStops;
function bookingStops(value) {
  try { return Array.isArray(value) ? value : JSON.parse(value || '[]'); }
  catch (_) { return []; }
}

function initForm() {
  const form = document.getElementById('simple-intake-form');
  const intakeStops = GAJourneyStops.mount(document.getElementById('dispatch-new-stops'), () => {
    clearTimeout(previewTimer);
    ++previewRequest;
    previewTimer = setTimeout(updatePricePreview, 350);
  }, {inputClass:'dispatch-intake-address', numbered:true});
  editStops = GAJourneyStops.mount(document.getElementById('dispatch-edit-stops'), undefined, {inputClass:'dispatch-edit-address', numbered:true});
  for (const id of ['eb-pickup', 'eb-dropoff']) GAJourneyStops.address(document.getElementById(id));
  const dtInput = document.getElementById('f-datetime');
  const vSelect = document.getElementById('f-vehicle');
  const serviceSelect = document.getElementById('f-service-type');
  const hoursSelect = document.getElementById('f-hours');
  const wrapHours = document.getElementById('wrap-hours');
  const serviceBadge = document.getElementById('f-service-badge');

  const pInput = document.getElementById('f-pickup');
  const dInput = document.getElementById('f-dropoff');
  GAJourneyStops.address(dInput, {suggestions:false});
  const pDropdown = document.getElementById('dropdown-pickup');
  const dDropdown = document.getElementById('dropdown-dropoff');

  const passSelect = document.getElementById('f-passengers');
  const lgCases = document.getElementById('f-large-cases');
  const medCases = document.getElementById('f-medium-cases');
  const handLug = document.getElementById('f-hand-luggage');

  if (dtInput) {
    const d = new Date(Date.now() + 60 * 60000);
    dtInput.value = d.toISOString().slice(0, 16);
  }

  // Autocomplete setup
  let googlePlacesLib = null;
  setupAutocomplete(pInput, pDropdown, 'pickup');
  setupAutocomplete(dInput, dDropdown, 'dropoff');

  function renderSuggestionItems(dropdown, field, items) {
    dropdown.replaceChildren();
    if (!items || items.length === 0) {
      dropdown.style.display = 'none';
      return;
    }

    items.forEach(item => {
      const row = document.createElement('div');
      row.className = 'autocomplete-item';

      const icon = document.createElement('span');
      icon.className = 'auto-icon';
      icon.textContent = item.category === 'airport' ? '✈️' : item.category === 'hotel' ? '🏨' : item.category === 'fbo' ? '🛩️' : '📍';

      const textWrap = document.createElement('div');
      textWrap.className = 'auto-text';
      const strong = document.createElement('strong');
      strong.textContent = item.title || '';
      const span = document.createElement('span');
      span.textContent = item.subtitle || '';
      textWrap.appendChild(strong);
      textWrap.appendChild(span);

      row.appendChild(icon);
      row.appendChild(textWrap);

      const handleSelect = async (e) => {
        e.preventDefault();
        e.stopPropagation();
        let fullText = item.full_address || (
          item.subtitle
            ? (item.subtitle.toLowerCase().includes((item.title || '').toLowerCase()) ? item.subtitle : `${item.title}, ${item.subtitle}`)
            : (item.title || '')
        );

        // Apply immediately so the dropdown closes and field populates right away
        window.applySuggestion(field, fullText);

        // If this came from Google Places v1 (has place_id), resolve full postcode address in background
        if (item.place_id) {
          try {
            const pRes = await fetch(`/api/place-details?place_id=${encodeURIComponent(item.place_id)}`);
            const pData = await pRes.json();
            if (pData && pData.ok && pData.full_address && document.getElementById('f-' + field).value === fullText) {
              window.applySuggestion(field, pData.full_address);
            }
          } catch (_) {}
        }
      };

      row.addEventListener('mousedown', handleSelect);
      row.addEventListener('click', handleSelect);
      dropdown.appendChild(row);
    });

    dropdown.style.display = 'block';
  }

  function setupAutocomplete(input, dropdown, field) {
    if (!input || !dropdown) return;
    let timer;
    let reqSeq = 0;

    async function fetchAndShowSuggestions(rawVal) {
      const mySeq = ++reqSeq;
      const val = (rawVal || '').trim();

      try {
        const res = await fetch(`/api/suggestions?q=${encodeURIComponent(val)}`);
        const data = await res.json();
        if (mySeq !== reqSeq) return;
        const serverItems = data.suggestions || [];

        // Show server suggestions immediately
        if (serverItems.length > 0) {
          renderSuggestionItems(dropdown, field, serverItems);
        }

        // Also enrich with client-side Google Places Autocomplete for any UK address/airport/hotel
        if (val.length >= 2 && window.google && window.google.maps && window.google.maps.importLibrary) {
          try {
            if (!googlePlacesLib) {
              googlePlacesLib = await window.google.maps.importLibrary('places');
            }
            const { suggestions } = await googlePlacesLib.AutocompleteSuggestion.fetchAutocompleteSuggestions({
              input: val,
              includedRegionCodes: ['gb']
            });
            if (mySeq !== reqSeq) return;
            if (serverItems.some(item => item.full_address === 'One Hyde Park, 100 Knightsbridge, London SW1X 7LJ, UK')) return;
            const googleItems = (suggestions || [])
              .filter(s => s.placePrediction)
              .map(s => {
                const full = s.placePrediction.text ? s.placePrediction.text.toString() : '';
                const parts = full.split(',');
                const title = (parts[0] || full).trim();
                const subtitle = parts.slice(1).join(',').trim() || full;
                const low = full.toLowerCase();
                const category = (low.includes('airport') || low.includes('terminal') || low.includes('heathrow') || low.includes('gatwick'))
                  ? 'airport'
                  : (low.includes('hotel') || low.includes('claridge') || low.includes('connaught') || low.includes('dorchester') || low.includes('ritz') || low.includes('savoy') || low.includes('coworth'))
                    ? 'hotel'
                    : 'address';
                return {
                  title,
                  subtitle,
                  category,
                  placePrediction: s.placePrediction
                };
              });

            if (googleItems.length > 0) {
              const seen = new Set(serverItems.map(i => (i.title + ' ' + i.subtitle).toLowerCase()));
              const merged = [...serverItems];
              for (const g of googleItems) {
                const key = (g.title + ' ' + g.subtitle).toLowerCase();
                if (!seen.has(key)) {
                  seen.add(key);
                  merged.push(g);
                }
              }
              renderSuggestionItems(dropdown, field, merged.slice(0, 10));
            } else if (serverItems.length === 0) {
              dropdown.style.display = 'none';
            }
          } catch (_) {
            if (serverItems.length === 0) dropdown.style.display = 'none';
          }
        } else if (serverItems.length === 0) {
          dropdown.style.display = 'none';
        }
      } catch (e) {
        if (mySeq === reqSeq) dropdown.style.display = 'none';
      }
    }

    input.addEventListener('input', () => {
      const fromSuggestion = input.dataset.suppressAutocomplete === '1';
      delete input.dataset.suppressAutocomplete;
      clearTimeout(timer);
      const val = input.value.trim();
      autoDetectServiceType();
      journeySpec();
      ++previewRequest;
      if (!document.getElementById('f-manual-price-enabled')?.checked) {
        document.getElementById('calc-fare-total').textContent = '—';
        document.getElementById('calc-fare-sub').textContent = '';
      }
      clearTimeout(previewTimer);
      previewTimer = setTimeout(updatePricePreview, 350);

      if (fromSuggestion) return;
      if (val.length === 0) {
        timer = setTimeout(() => fetchAndShowSuggestions(''), 100);
        return;
      }

      timer = setTimeout(() => fetchAndShowSuggestions(val), 120);
    });

    input.addEventListener('focus', () => {
      clearTimeout(timer);
      fetchAndShowSuggestions(input.value.trim());
    });

    document.addEventListener('click', (e) => {
      if (!input.contains(e.target) && !dropdown.contains(e.target)) {
        dropdown.style.display = 'none';
      }
    });
  }

  const hourlyToggle = document.getElementById('f-hourly-toggle');
  const clientSelect = document.getElementById('f-client-select');
  const emailField = document.getElementById('f-email');
  const nameField = document.getElementById('f-name');
  const corpInvField = document.getElementById('f-corporate-invoice-name');

  if (clientSelect) {
    clientSelect.addEventListener('change', () => {
      const val = clientSelect.value || '';
      if (!val) {
        updateNewBookingCorporateDetection();
        return;
      }
      if (val.startsWith('corp:')) {
        const idx = parseInt(val.slice(5), 10);
        const corps = (App.corporateAccounts || []).filter(c => c.active !== 0 && c.email);
        const corp = corps[idx];
        if (corp) {
          if (nameField) nameField.value = corp.contact_name || corp.company_name || '';
          if (emailField) emailField.value = corp.email || '';
          if (corpInvField) {
            corpInvField.value = corp.company_name || corp.contact_name || '';
            corpInvField.dataset.autoFilled = '1';
          }
        }
      } else if (val.startsWith('client:')) {
        const cid = val.slice(7);
        const client = (App.invoiceClients || []).find(c => String(c.id) === cid);
        if (client) {
          if (nameField) nameField.value = client.name || '';
          if (emailField) emailField.value = client.email || '';
        }
      }
      updateNewBookingCorporateDetection();
    });
  }
  if (emailField) {
    emailField.addEventListener('input', updateNewBookingCorporateDetection);
    emailField.addEventListener('change', updateNewBookingCorporateDetection);
  }
  if (corpInvField) {
    corpInvField.addEventListener('input', () => { delete corpInvField.dataset.autoFilled; });
  }

  // Automatic Service Type Detector
  function autoDetectServiceType() {
    if (!serviceSelect) return;
    if (hourlyToggle && hourlyToggle.checked) {
      serviceSelect.value = 'Hourly chauffeur service';
      return;
    }

    const p = (pInput ? pInput.value : '').toLowerCase();
    const d = (dInput ? dInput.value : '').toLowerCase();
    const combined = p + ' ' + d;

    const airportKws = ['lhr', 't5', 't2', 't3', 't4', 'heathrow', 'gatwick', 'lgw', 'city airport', 'lcy', 'luton', 'ltn', 'stansted', 'stn', 'farnborough', 'fab', 'biggin', 'airport', 'terminal'];

    const hasAirport = airportKws.some(k => combined.includes(k));
    if (hasAirport) {
      if (airportKws.some(k => p.includes(k))) {
        serviceSelect.value = 'Airport arrival';
      } else {
        serviceSelect.value = 'Airport departure';
      }
      if (serviceBadge) {
        serviceBadge.textContent = 'AIRPORT';
        serviceBadge.style.color = 'var(--status-blue)';
      }
    } else {
      serviceSelect.value = 'Point-to-point transfer';
      if (serviceBadge) {
        serviceBadge.textContent = 'POINT-TO-POINT';
        serviceBadge.style.color = 'var(--status-green)';
      }
    }
  }

  function applyHourlyToggleState() {
    const isHourly = Boolean(hourlyToggle && hourlyToggle.checked);
    if (isHourly) {
      if (serviceSelect) serviceSelect.value = 'Hourly chauffeur service';
    } else {
      autoDetectServiceType();
    }
    if (wrapHours) wrapHours.style.display = isHourly ? 'block' : 'none';
    const lblDrop = document.getElementById('lbl-dropoff');
    if (lblDrop) {
      lblDrop.textContent = isHourly ? 'Destination (optional / As directed)' : 'Destination *';
    }
    if (dInput) {
      dInput.required = !isHourly;
      if (isHourly && !dInput.value) dInput.value = 'As directed';
      else if (!isHourly && dInput.value === 'As directed') dInput.value = '';
    }
    updatePricePreview();
  }

  if (hourlyToggle) {
    hourlyToggle.addEventListener('change', applyHourlyToggleState);
  }
  if (serviceSelect) {
    serviceSelect.addEventListener('change', () => {
      if (hourlyToggle) hourlyToggle.checked = serviceSelect.value === 'Hourly chauffeur service';
      applyHourlyToggleState();
    });
  }

  if (hoursSelect) hoursSelect.addEventListener('change', updatePricePreview);
  if (vSelect) vSelect.addEventListener('change', () => {
    if (vSelect.value === 'mercedes_s_class') {
      if (lgCases && parseInt(lgCases.value) > 1) lgCases.value = '1';
      if (medCases && parseInt(medCases.value) > 0) medCases.value = '0';
      if (handLug && parseInt(handLug.value) > 1) handLug.value = '1';
      if (passSelect && parseInt(passSelect.value) > 3) passSelect.value = '3';
    }
    checkCapacity();
    updatePricePreview();
  });
  if (passSelect) passSelect.addEventListener('change', checkCapacity);
  if (lgCases) lgCases.addEventListener('change', checkCapacity);
  if (medCases) medCases.addEventListener('change', checkCapacity);
  if (handLug) handLug.addEventListener('change', checkCapacity);

  // Check vehicle passenger & luggage capacity (S-Class: max 3 pax, 1 large case, 0 medium, 1 hand luggage)
  function checkCapacity() {
    const pax = parseInt(passSelect ? passSelect.value : 1);
    const large = parseInt(lgCases ? lgCases.value : 0);
    const med = parseInt(medCases ? medCases.value : 0);
    const hand = parseInt(handLug ? handLug.value : 0);
    const v = vSelect ? vSelect.value : 'mercedes_s_class';

    if (v === 'mercedes_s_class' && (pax > 3 || large > 1 || med > 0 || hand > 1)) {
      vSelect.value = 'mercedes_v_class';
      updatePricePreview();
      showToast('S-Class takes max 1 large case & 1 hand luggage — switched to Mercedes V-Class');
    }
  }

  let previewRequest = 0;
  let previewTimer;
  function journeySpec() {
    autoDetectServiceType();
    const pickup = pInput.value.trim();
    const hourly = Boolean(hourlyToggle && hourlyToggle.checked) || serviceSelect.value === 'Hourly chauffeur service';
    const dropoff = dInput.value.trim() || (hourly ? 'As directed' : '');
    const service = hourly ? 'Hourly chauffeur service' : serviceSelect.value;
    wrapHours.style.display = hourly ? 'block' : 'none';
    if (hourly && (!hoursSelect.value || hoursSelect.value === '2')) hoursSelect.value = '4';
    const duration = hourly ? (hoursSelect.value || '4') : '0';
    return {pickup, dropoff, vehicle: vSelect.value,
      service: duration === 'open' ? 'Open hours chauffeur service' : service,
      hours: duration === 'open' ? '0' : duration, stops: JSON.stringify(intakeStops.values())};
  }

  const manualPriceToggle = document.getElementById('f-manual-price-enabled');
  const includeVatToggle = document.getElementById('f-include-vat');
  const includeCongestionToggle = document.getElementById('f-include-congestion');
  const congestionHint = document.getElementById('f-congestion-hint');
  const manualPriceWrap = document.getElementById('wrap-manual-price');
  const manualPriceInput = document.getElementById('f-manual-price');
  const manualPriceBreakdown = document.getElementById('manual-price-breakdown');
  const openInvoiceAfter = document.getElementById('f-open-invoice-after');
  let congestionManuallyToggled = false;

  function isAddressInCongestionZone(address) {
    const text = String(address || '').trim().toLowerCase();
    if (!text) return false;
    const postcodePatterns = [
      /\b(ec1[a-z]?|ec2[a-z]?|ec3[a-z]?|ec4[a-z]?)\b/i,
      /\b(wc1[a-z]?|wc2[a-z]?)\b/i,
      /\b(w1[a-z]?)\b/i,
      /\b(sw1[a-z]?)\b/i,
      /\b(se1\s*[0-9]?[a-z]{0,2})\b/i,
      /\b(nw1\s*[0-9]?[a-z]{0,2})\b/i
    ];
    if (postcodePatterns.some(rx => rx.test(text))) return true;
    const keywords = [
      'mayfair', 'soho', 'westminster', 'covent garden', 'fitzrovia',
      'marylebone', 'city of london', 'bank', 'st paul', 'st james',
      'belgravia', 'knightsbridge', 'victoria', 'waterloo', 'southwark',
      'london bridge', 'borough', 'bloomsbury', 'strand', 'holborn',
      'charing cross', 'piccadilly', 'albridge', 'whitehall', 'clerkenwell',
      'barbican', 'farringdon', 'aldgate', 'moorgate', 'bishopsgate',
      'cannon street', 'blackfriars', 'embankment', 'temple', 'pimlico'
    ];
    return keywords.some(kw => text.includes(kw));
  }
  window.isAddressInCongestionZone = isAddressInCongestionZone;

  function detectCongestionFromAddresses(spec) {
    const stopsList = Array.isArray(intakeStops.values()) ? intakeStops.values() : [];
    const addrs = [spec?.pickup || '', spec?.dropoff || '', ...stopsList];
    return addrs.some(isAddressInCongestionZone);
  }

  function syncCongestionAutoDetect(spec, serverDetected = null) {
    const localDetected = detectCongestionFromAddresses(spec);
    const detected = serverDetected === true || localDetected;
    if (!congestionManuallyToggled && includeCongestionToggle) {
      includeCongestionToggle.checked = detected;
    }
    if (congestionHint) {
      if (detected && includeCongestionToggle?.checked) {
        congestionHint.textContent = '(Auto-detected in Congestion Charge zone)';
      } else if (detected && !includeCongestionToggle?.checked) {
        congestionHint.textContent = '(Address in CC zone — manually unchecked)';
      } else {
        congestionHint.textContent = '';
      }
    }
  }

  function isIncludeVat() {
    return !includeVatToggle || includeVatToggle.checked;
  }

  function isIncludeCongestion() {
    return Boolean(includeCongestionToggle && includeCongestionToggle.checked);
  }

  function parseManualPricing() {
    if (!manualPriceToggle || !manualPriceToggle.checked) return null;
    const raw = (manualPriceInput ? manualPriceInput.value : '').trim();
    const num = Number(raw);
    if (!raw || !Number.isFinite(num) || num <= 0 || num > 1000000) {
      return { valid: false };
    }
    const netPence = Math.round(num * 100);
    const vatPence = isIncludeVat() ? Math.round(netPence * 20 / 100) : 0;
    const congPence = isIncludeCongestion() ? 1800 : 0;
    const totalPence = netPence + vatPence + congPence;
    return {
      valid: true,
      includeVat: isIncludeVat(),
      includeCongestion: isIncludeCongestion(),
      net: (netPence / 100).toFixed(2),
      vat: (vatPence / 100).toFixed(2),
      congestion: (congPence / 100).toFixed(2),
      total: (totalPence / 100).toFixed(2)
    };
  }

  function syncManualPriceUi() {
    const enabled = Boolean(manualPriceToggle && manualPriceToggle.checked);
    if (manualPriceWrap) manualPriceWrap.style.display = enabled ? 'block' : 'none';
    if (manualPriceInput) manualPriceInput.required = enabled;
    updatePricePreview();
  }

  if (manualPriceToggle) {
    manualPriceToggle.addEventListener('change', () => {
      syncManualPriceUi();
      if (manualPriceToggle.checked && manualPriceInput) manualPriceInput.focus();
    });
  }
  if (includeVatToggle) {
    includeVatToggle.addEventListener('change', updatePricePreview);
  }
  if (includeCongestionToggle) {
    includeCongestionToggle.addEventListener('change', () => {
      congestionManuallyToggled = true;
      updatePricePreview();
    });
  }
  if (manualPriceInput) {
    manualPriceInput.addEventListener('input', updatePricePreview);
  }

  form.addEventListener('duplicate-booking', ({detail: booking}) => {
    form.reset();
    congestionManuallyToggled = false;
    if (manualPriceToggle) manualPriceToggle.checked = false;
    if (includeVatToggle) includeVatToggle.checked = Number(booking.vat_amount || 0) > 0 || Number(booking.fare_amount || 0) === 0;
    if (includeCongestionToggle) includeCongestionToggle.checked = Number(booking.congestion_charge || 0) > 0;
    if (manualPriceWrap) manualPriceWrap.style.display = 'none';
    if (manualPriceInput) {
      manualPriceInput.value = '';
      manualPriceInput.required = false;
    }
    if (openInvoiceAfter) openInvoiceAfter.checked = false;
    const fields = {name:'customer_name', title:'customer_title', phone:'customer_phone', email:'customer_email',
      pickup:'pickup_address', dropoff:'dropoff_address', vehicle:'vehicle_class', flight:'flight_number',
      passengers:'passenger_count', 'large-cases':'large_cases', 'medium-cases':'medium_cases',
      'hand-luggage':'hand_luggage', notes:'special_requests'};
    for (const [field, key] of Object.entries(fields)) {
      const input = document.getElementById('f-' + field);
      if (booking[key] != null) input.value = booking[key];
    }
    const service = booking.service_type || '';
    const isHourlyDup = /hour|directed/i.test(service);
    if (hourlyToggle) hourlyToggle.checked = isHourlyDup;
    if (isHourlyDup) serviceSelect.value = 'Hourly chauffeur service';
    else if (/arrival/i.test(service)) serviceSelect.value = 'Airport arrival';
    else if (/departure/i.test(service)) serviceSelect.value = 'Airport departure';
    else serviceSelect.value = 'Point-to-point transfer';
    hoursSelect.value = /open hours/i.test(service) ? 'open' : String(Math.max(4, Number(booking.hours_booked || 4)));
    if (wrapHours) wrapHours.style.display = isHourlyDup ? 'block' : 'none';
    const pickup = String(booking.pickup_datetime || '').replace(' ', 'T').slice(0,16);
    const nextDay = new Date(pickup + 'Z');
    if (Number.isFinite(nextDay.getTime())) {
      nextDay.setUTCDate(nextDay.getUTCDate() + 1);
      dtInput.value = nextDay.toISOString().slice(0,16);
    } else dtInput.value = '';
    document.getElementById('f-test-no-charge').checked = false;
    intakeStops.set(bookingStops(booking.stops));
    updatePricePreview();
  });

  async function updatePricePreview() {
    const id = ++previewRequest;
    const spec = journeySpec();
    const total = document.getElementById('calc-fare-total');
    const sub = document.getElementById('calc-fare-sub');
    const title = document.getElementById('fare-service-title');
    syncCongestionAutoDetect(spec);
    const addVat = isIncludeVat();
    const addCong = isIncludeCongestion();
    const manual = parseManualPricing();
    if (manual) {
      title.textContent = 'MANUAL PRICE · ' + spec.service;
      if (!manual.valid) {
        total.textContent = 'Enter price';
        const congPart = addCong ? ' + £18.00 Congestion Charge' : '';
        sub.textContent = (addVat ? 'Enter net price before 20% VAT below' : 'Enter price (No VAT) below') + congPart;
        if (manualPriceBreakdown) manualPriceBreakdown.textContent = (addVat ? 'Enter the net price before 20% VAT.' : 'No VAT will be added (0%).') + (addCong ? ' £18.00 Congestion Charge will be added.' : '');
      } else {
        total.textContent = `£${manual.total}`;
        const congPart = manual.includeCongestion ? ' + £18.00 Congestion' : '';
        sub.textContent = addVat ? `Manual £${manual.net} + £${manual.vat} VAT (20%)${congPart}` : `Manual £${manual.net} · No VAT (0%)${congPart}`;
        if (manualPriceBreakdown) manualPriceBreakdown.textContent = addVat ? `VAT (20%): £${manual.vat}${congPart} · Total: £${manual.total}` : `No VAT (0%)${congPart} · Total: £${manual.total}`;
      }
      return;
    }
    total.textContent = '—';
    sub.textContent = '';
    title.textContent = spec.service;
    if (!spec.pickup || !spec.dropoff) return;
    if (!spec.vehicle) {
      total.textContent = 'Select Vehicle';
      sub.textContent = 'Choose S-Class, V-Class, or Range Rover above to calculate exact fare';
      return;
    }
    if (spec.service.startsWith('Open hours')) {
      title.textContent = 'Open hours';
      total.textContent = 'Billed after the journey';
      return;
    }
    total.textContent = 'Checking route…';
    try {
      const response = await fetch('/api/route-quote?' + new URLSearchParams(spec));
      const quote = await response.json();
      if (!response.ok) throw Error(quote.error);
      if (id !== previewRequest) return;
      const serverCong = Number(quote.congestion_charge || 0) > 0;
      syncCongestionAutoDetect(spec, serverCong);
      const effectiveCong = isIncludeCongestion() ? 18.0 : 0.0;
      const basePlusFees = Number(quote.total_fare || 0) - Number(quote.vat_amount || 0) - Number(quote.congestion_charge || 0);
      const shownTotal = Math.max(0, basePlusFees + (addVat ? Number(quote.vat_amount || 0) : 0) + effectiveCong);
      total.textContent = `£${shownTotal.toFixed(2)}`;
      const vatText = addVat ? `includes £${Number(quote.vat_amount || 0).toFixed(2)} VAT` : 'No VAT (0%)';
      const congText = effectiveCong > 0 ? ' · +£18.00 Congestion Charge' : '';
      sub.textContent = quote.billable_hours
        ? `${quote.billable_hours} billable hours · ${quote.included_miles} miles included · ${quote.excess_miles} excess miles · ${vatText}${congText}`
        : (addVat ? `Includes £${Number(quote.vat_amount || 0).toFixed(2)} VAT${congText}` : `No VAT (0% — VAT excluded)${congText}`);
      title.textContent = quote.service_label;
    } catch (error) {
      if (id !== previewRequest) return;
      total.textContent = 'Quote unavailable';
      sub.textContent = error.message;
    }
  }

  updatePricePreview();

  if (form) {
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!vSelect || !vSelect.value) {
        alert('Please select a vehicle before creating the booking.');
        if (vSelect) vSelect.focus();
        return;
      }
      const sendConfirmation = document.getElementById('f-send-confirmation').checked;
      const emailInput = document.getElementById('f-email');
      const emailValue = emailInput ? emailInput.value.trim() : '';
      if (sendConfirmation && !emailValue) {
        alert('Please enter a customer email address to email the booking confirmation.');
        if (emailInput) emailInput.focus();
        return;
      }
      const addVat = isIncludeVat();
      const manual = parseManualPricing();
      if (manual && !manual.valid) {
        alert('Please enter a valid manual price (greater than £0.00).');
        if (manualPriceInput) manualPriceInput.focus();
        return;
      }
      const submitBtn = document.getElementById('btn-submit-booking');
      submitBtn.disabled = true;
      submitBtn.textContent = 'Creating booking…';

      const payload = {
        customer_name: document.getElementById('f-name').value,
        customer_title: document.getElementById('f-title').value,
        customer_phone: document.getElementById('f-phone').value,
        customer_email: emailValue,
        service_type: journeySpec().service,
        hours_booked: Number(journeySpec().hours),
        stops: intakeStops.values(),
        pickup_address: pInput.value,
        pickup_unit: document.getElementById('f-pickup-unit') ? document.getElementById('f-pickup-unit').value : '',
        dropoff_address: dInput.value,
        dropoff_unit: document.getElementById('f-dropoff-unit') ? document.getElementById('f-dropoff-unit').value : '',
        pickup_datetime: dtInput.value.replace('T', ' '),
        flight_number: document.getElementById('f-flight').value || null,
        vehicle_class: vSelect.value,
        passenger_count: parseInt(passSelect ? passSelect.value : 1),
        large_cases: parseInt(lgCases ? lgCases.value : 0),
        medium_cases: parseInt(medCases ? medCases.value : 0),
        hand_luggage: parseInt(handLug ? handLug.value : 0),
        special_requests: document.getElementById('f-notes').value || '',
        test_no_charge: document.getElementById('f-test-no-charge') ? document.getElementById('f-test-no-charge').checked : false,
        send_confirmation: sendConfirmation,
        send_arrival_notification: document.getElementById('f-send-arrival-notification') ? document.getElementById('f-send-arrival-notification').checked : true,
        include_vat: addVat,
        include_congestion: isIncludeCongestion(),
        congestion_charge: isIncludeCongestion() ? 18.0 : 0.0,
        corporate_invoice_name: document.getElementById('f-corporate-invoice-name').value.trim(),
        source: 'DISPATCH_PORTAL'
      };
      if (manual) {
        payload.manual_price_enabled = true;
        payload.manual_net_fare = manual.net;
      }

      try {
        if (manual) {
          const congSuffix = manual.includeCongestion ? ' + £18.00 Congestion Charge' : '';
          const confirmMsg = addVat
            ? `Manual price: £${manual.net} + £${manual.vat} VAT (20%)${congSuffix} = £${manual.total} total. Create this booking and draft invoice?`
            : `Manual price: £${manual.net} (No VAT)${congSuffix} = £${manual.total} total. Create this booking and draft invoice?`;
          if (!confirm(confirmMsg)) {
            submitBtn.disabled = false;
            submitBtn.textContent = 'Create booking ↗';
            return;
          }
        } else {
          const config=await fetch('/api/forms-config').then(r=>r.json());
          if(config.server_quotes){
            const spec={pickup:payload.pickup_address,dropoff:payload.dropoff_address,vehicle:payload.vehicle_class,service:payload.service_type,hours:payload.hours_booked,stops:JSON.stringify(payload.stops)};
            const qr=await fetch('/api/route-quote?'+new URLSearchParams(spec));const q=await qr.json();
            if(!qr.ok)throw Error(q.error||'Unable to verify route.');
            const effCong = payload.include_congestion ? 18.0 : 0.0;
            const baseAndFees = Number(q.total_fare || 0) - Number(q.vat_amount || 0) - Number(q.congestion_charge || 0);
            const confirmTotal = Math.max(0, baseAndFees + (addVat ? Number(q.vat_amount || 0) : 0) + effCong);
            const vatSuffix = addVat ? '' : ' (No VAT)';
            const congSuffix = effCong > 0 ? ' (incl. £18.00 Congestion Charge)' : '';
            if(!confirm(payload.service_type.startsWith('Open hours') ? 'Create this open-hours booking with billing after the journey?' : 'Verified journey total: £'+confirmTotal.toFixed(2)+vatSuffix+congSuffix+'. Create this booking?')){submitBtn.disabled=false;submitBtn.textContent='Create booking ↗';return;}
            payload.quote_token=q.quote_token;
          }
        }
        const shouldOpenInvoice = Boolean(openInvoiceAfter && openInvoiceAfter.checked);
        const res = await fetch('/api/bookings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (data.success) {
          const delivery = payload.send_confirmation
            ? (data.booking.confirmation_sent ? ' Confirmation sent.' : ' Confirmation could not be sent.')
            : ' No confirmation sent.';
          const invoiceLabel = data.booking.invoice_number ? ` Draft invoice ${data.booking.invoice_number} created.` : '';
          form.reset();
          congestionManuallyToggled = false;
          if (includeCongestionToggle) includeCongestionToggle.checked = false;
          if (congestionHint) congestionHint.textContent = '';
          if (hourlyToggle) hourlyToggle.checked = false;
          if (wrapHours) wrapHours.style.display = 'none';
          if (dInput) dInput.required = true;
          if (manualPriceToggle) manualPriceToggle.checked = false;
          if (manualPriceWrap) manualPriceWrap.style.display = 'none';
          if (manualPriceInput) {
            manualPriceInput.value = '';
            manualPriceInput.required = false;
          }
          if (openInvoiceAfter) openInvoiceAfter.checked = false;
          intakeStops.set([]);
          submitBtn.disabled = false;
          submitBtn.textContent = 'Create booking ↗';
          if (shouldOpenInvoice && data.booking.invoice_id) {
            window.location.href = `/invoices.html?edit=${encodeURIComponent(data.booking.invoice_id)}`;
            return;
          }
          showToast(`Job ${data.booking.confirmation_code} created.${invoiceLabel}${delivery}`);
          switchTab('jobs');
          loadData();
        } else {
          alert(data.error || 'Failed to create job');
          submitBtn.disabled = false;
          submitBtn.textContent = 'Create booking ↗';
        }
      } catch (err) {
        alert((err && err.message) || 'Network error submitting job');
        submitBtn.disabled = false;
        submitBtn.textContent = 'Create booking ↗';
      }
    });
  }
}

window.openBookingInvoice = function(bookingId) {
  const b = App.bookings.find(x => x.id === bookingId);
  if (b && b.invoice_id) {
    window.location.href = `/invoices.html?edit=${encodeURIComponent(b.invoice_id)}`;
    return;
  }
  window.location.href = '/invoices.html';
};

window.createOrOpenBookingInvoice = async function(bookingId) {
  const b = App.bookings.find(x => x.id === bookingId);
  if (b && b.invoice_id) {
    window.location.href = `/invoices.html?edit=${encodeURIComponent(b.invoice_id)}`;
    return;
  }
  try {
    const res = await fetch('/api/dispatch/invoices/from-booking', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ booking_id: bookingId })
    });
    const data = await res.json();
    if (!res.ok || !data.id) {
      throw Error(data.error || 'Could not create invoice for this booking.');
    }
    if (b) b.invoice_id = data.id;
    window.location.href = `/invoices.html?edit=${encodeURIComponent(data.id)}`;
  } catch (err) {
    alert((err && err.message) || 'Could not create invoice.');
  }
};

// Global Suggestion Applier
window.applySuggestion = function(field, text) {
  const input = document.getElementById(field === 'pickup' ? 'f-pickup' : 'f-dropoff');
  const dropdown = document.getElementById(field === 'pickup' ? 'dropdown-pickup' : 'dropdown-dropoff');
  if (input) {
    input.dataset.suppressAutocomplete = '1';
    input.value = text;
    if (dropdown) dropdown.style.display = 'none';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }
};

// Render Outbox
window.setOutboxFilter = function(filter, btn) {
  App.outboxFilter = filter || 'ALL';
  document.querySelectorAll('[data-outbox-filter]').forEach(b => b.classList.toggle('active', b === btn));
  renderOutboxTable();
};

function renderOutboxTable() {
  const tbody = document.getElementById('outbox-table-body');
  const totalBadge = document.getElementById('badge-outbox-count');
  const allEmails = App.confirmations || [];
  if (totalBadge) totalBadge.textContent = String(allEmails.length);
  if (!tbody) return;

  const filter = App.outboxFilter || 'ALL';
  const query = String(document.getElementById('outbox-search')?.value || '').trim().toLowerCase();
  const rows = allEmails.filter(c => {
    const cat = String(c.category || (c.channel === 'INVOICE' ? 'INVOICE' : 'CONFIRMATION')).toUpperCase();
    if (filter !== 'ALL' && cat !== filter) return false;
    if (query) {
      const hay = [c.recipient, c.customer_name, c.confirmation_code, c.reference, c.subject, c.sent_at, cat].join(' ').toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const countSummary = document.getElementById('outbox-count-summary');
  if (countSummary) {
    countSummary.textContent = rows.length === allEmails.length
      ? `(${allEmails.length} total sent)`
      : `(Showing ${rows.length} of ${allEmails.length})`;
  }

  if (rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" style="text-align: center; color: var(--text-muted); padding: 20px;">No matching sent emails or invoices logged yet.</td></tr>';
    return;
  }

  const queuedById = new Map();
  for (const q of (App.queuedEmails || [])) {
    if (q.confirmation_id) queuedById.set(q.confirmation_id, q);
    if (q.sent_email_id) queuedById.set('SENT-' + q.sent_email_id, q);
    queuedById.set(q.id, q);
  }

  tbody.innerHTML = rows.map(c => {
    const rawStatus = String(c.delivery_status || c.status || '').toUpperCase();
    const qMatch = queuedById.get(c.id);
    const isQueued = Boolean(qMatch) || rawStatus === 'QUEUED';
    const isRetrieved = rawStatus === 'RETRIEVED';
    const isFailed = rawStatus.includes('FAIL') || rawStatus === 'BOUNCED';
    const isDelayed = !isQueued && !isRetrieved && !isFailed && rawStatus === 'DELAYED';
    const isOpened = !isQueued && !isRetrieved && !isFailed && (rawStatus === 'OPENED' || Boolean(c.opened_at) || Number(c.open_count || 0) > 0);
    const isDelivered = !isQueued && !isRetrieved && !isFailed && !isDelayed && (rawStatus === 'DELIVERED' || Boolean(c.delivered_at));
    const openCount = Number(c.open_count || 0);
    const shortTime = ts => ts ? String(ts).slice(11, 16) : '';
    let statusBadgeHtml = '';
    if (isQueued) {
      const secs = qMatch ? Math.max(0, Math.ceil(qMatch.send_after - Date.now() / 1000)) : '';
      statusBadgeHtml = `<span class="email-status-pill email-status-queued">⏳ Queued${secs !== '' ? ` (${secs}s)` : ''}</span>`;
    } else if (isRetrieved) {
      statusBadgeHtml = `<span class="email-status-pill email-status-retrieved">↩️ Retrieved (Not Sent)</span>`;
    } else if (isFailed) {
      statusBadgeHtml = `<span class="email-status-pill email-status-failed" title="${escapeHtml(c.detail || 'Delivery failed')}">❌ ${rawStatus === 'BOUNCED' ? 'Bounced' : 'Failed'}</span>`;
    } else if (isDelayed) {
      statusBadgeHtml = `<span class="email-status-pill email-status-queued" title="${escapeHtml(c.detail || 'Delivery delayed by recipient mail server')}">⏱️ Delayed</span>`;
    } else if (isOpened) {
      const openMeta = [shortTime(c.opened_at), openCount > 1 ? `${openCount}×` : ''].filter(Boolean).join(' · ');
      statusBadgeHtml = `<span class="email-status-pill email-status-opened" title="Delivered: ${escapeHtml(c.delivered_at || c.sent_at || '')} · Opened: ${escapeHtml(c.opened_at || '')}">👁️ Opened${openMeta ? ` (${escapeHtml(openMeta)})` : ''}</span>`;
    } else if (isDelivered) {
      const delMeta = shortTime(c.delivered_at);
      statusBadgeHtml = `<span class="email-status-pill email-status-delivered" title="Delivered: ${escapeHtml(c.delivered_at || c.sent_at || '')}">✅ Delivered${delMeta ? ` (${escapeHtml(delMeta)})` : ''}</span>`;
    } else {
      statusBadgeHtml = `<span class="email-status-pill email-status-sent" title="${escapeHtml(c.detail || 'Accepted by mail provider, awaiting recipient delivery confirmation')}">📤 Sent</span>`;
    }
    const catUpper = String(c.category || c.channel || '').toUpperCase();
    const isInvoice = catUpper === 'INVOICE';
    const isWhatsApp = catUpper === 'WHATSAPP';
    const isArrival = catUpper === 'ARRIVAL';
    const isAllocation = catUpper === 'ALLOCATION';
    const isDisregard = catUpper === 'DISREGARD';
    const typeBadge = isInvoice
      ? '<span style="background:rgba(201,184,148,0.18);border:1px solid var(--gold-accent);color:var(--gold-accent);font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">INVOICE</span>'
      : isWhatsApp
        ? '<span style="background:rgba(37,211,102,0.18);border:1px solid rgba(37,211,102,0.55);color:#4ade80;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">WHATSAPP</span>'
      : isArrival
        ? '<span style="background:rgba(16,185,129,0.16);border:1px solid rgba(16,185,129,0.45);color:#34d399;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">ARRIVAL</span>'
        : isAllocation
          ? '<span style="background:rgba(168,85,247,0.18);border:1px solid rgba(168,85,247,0.5);color:#d8b4fe;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">ALLOCATION</span>'
          : isDisregard
            ? '<span style="background:rgba(245,158,11,0.18);border:1px solid rgba(245,158,11,0.5);color:#fcd34d;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">DISREGARD</span>'
            : '<span style="background:rgba(56,189,248,0.14);border:1px solid rgba(56,189,248,0.4);color:#38bdf8;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;">CONFIRMATION</span>';
    const viewBtn = `<button type="button" class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px; border-color: rgba(201,184,148,0.5); color: var(--gold-accent);" onclick="openSentEmailCopy('${escapeHtml(c.id)}')">👁️ View Copy</button>`;
    let actionHtml = '';
    if (isQueued) {
      const targetId = qMatch ? qMatch.id : c.id;
      actionHtml = `<div style="display:flex;gap:5px;flex-wrap:wrap;">
        ${viewBtn}
        <button class="btn btn-gold" style="font-size: 11px; padding: 4px 9px; background:#dc2626; border-color:#ef4444; color:#fff;" onclick="retrieveQueuedEmail('${escapeHtml(targetId)}')">↩️ Retrieve Email</button>
        <button class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="sendQueuedEmailNow('${escapeHtml(targetId)}')">Send Now</button>
      </div>`;
    } else if (isInvoice && c.invoice_id) {
      actionHtml = `<div style="display:flex;gap:5px;flex-wrap:wrap;">
        ${viewBtn}
        <a class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px; text-decoration:none;" href="/invoices.html?edit=${encodeURIComponent(c.invoice_id)}">Open Invoice</a>
        ${!isRetrieved ? `<button class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="sendDisregardNotice('${escapeHtml(c.recipient)}', '${escapeHtml(c.reference || '')}', '${escapeHtml(c.subject || '')}', '${escapeHtml(c.booking_id || '')}')">Disregard Notice</button>` : ''}
      </div>`;
    } else {
      actionHtml = `<div style="display:flex;gap:5px;flex-wrap:wrap;">
        ${viewBtn}
        <button class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="resendConf('${escapeHtml(c.id)}')">Resend</button>
        ${!isRetrieved && !isFailed ? `<button class="btn btn-secondary" style="font-size: 11px; padding: 4px 8px;" onclick="sendDisregardNotice('${escapeHtml(c.recipient)}', '${escapeHtml(c.reference || '')}', '${escapeHtml(c.subject || '')}', '${escapeHtml(c.booking_id || '')}')">Disregard Notice</button>` : ''}
      </div>`;
    }
    return `
    <tr>
      <td>${statusBadgeHtml}</td>
      <td>${typeBadge}</td>
      <td><strong>${escapeHtml(c.recipient)}</strong>${c.customer_name ? `<div style="font-size:11px;color:var(--text-dim);">${escapeHtml(c.customer_name)}</div>` : ''}</td>
      <td><span style="font-family: var(--font-mono); color: var(--gold-accent);">${escapeHtml(c.reference || c.confirmation_code || '-')}</span></td>
      <td style="max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer; text-decoration: underline; text-decoration-color: rgba(201,184,148,0.4);" title="Click to read full email copy — ${escapeHtml(c.subject)}" onclick="openSentEmailCopy('${escapeHtml(c.id)}')">${escapeHtml(c.subject)}</td>
      <td style="font-size: 11px; color: var(--text-dim);">${escapeHtml(c.sent_at)}</td>
      <td>${actionHtml}</td>
    </tr>
  `}).join('');
}

let lastViewedEmailCopyText = '';
window.openSentEmailCopy = function(emailId) {
  const item = (App.confirmations || []).find(c => String(c.id) === String(emailId));
  if (!item) return;
  const titleEl = document.getElementById('email-copy-modal-title');
  const bodyEl = document.getElementById('email-copy-modal-body');
  if (!bodyEl) return;
  const catUpper = String(item.category || item.channel || 'CONFIRMATION').toUpperCase();
  const ref = item.reference || item.confirmation_code || '-';
  if (titleEl) titleEl.textContent = `Sent ${catUpper} Copy · ${ref}`;
  const rawBody = String(item.content || item.detail || '').trim() || '(No plain-text copy stored for this record.)';
  lastViewedEmailCopyText = `Subject: ${item.subject || ''}\nTo: ${item.recipient || ''}\nSent: ${item.sent_at || ''}\nReference: ${ref}\n\n${rawBody}`;
  const statusText = String(item.delivery_status || item.status || 'DELIVERED').toUpperCase();
  const openInfo = item.opened_at ? `Opened ${item.opened_at}${Number(item.open_count || 0) > 1 ? ` (${item.open_count}×)` : ''}` : 'Not opened yet';
  const delInfo = item.delivered_at ? `Delivered ${item.delivered_at}` : (item.sent_at || '');
  const isInvoice = catUpper === 'INVOICE';
  bodyEl.innerHTML = `
    <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(190px, 1fr)); gap:8px; background:rgba(15,23,20,0.65); border:1px solid var(--border); border-radius:8px; padding:12px; font-size:12px;">
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">From</span><strong>enquiries@gachauffeurs.co.uk</strong></div>
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">To (Client)</span><strong>${escapeHtml(item.recipient || '-')}</strong></div>
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">Reference / Passenger</span><strong style="color:var(--gold-accent);">${escapeHtml(ref)}</strong>${item.customer_name ? ` · ${escapeHtml(item.customer_name)}` : ''}</div>
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">Sent At</span><strong>${escapeHtml(item.sent_at || '-')}</strong></div>
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">Delivery Status</span><strong>${escapeHtml(statusText)}</strong> (${escapeHtml(delInfo)})</div>
      <div><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">Client Read Status</span><strong>${escapeHtml(openInfo)}</strong></div>
      ${item.detail ? `<div style="grid-column:1 / -1;"><span style="display:block;font-size:10px;text-transform:uppercase;color:var(--text-dim);">Provider / Delivery Note</span><span style="color:${statusText.includes('FAIL') || statusText === 'BOUNCED' ? '#f87171' : '#e2e8f0'};">${escapeHtml(item.detail)}</span></div>` : ''}
    </div>
    <div style="font-size:13px; color:#f8fafc;"><strong>Subject:</strong> ${escapeHtml(item.subject || '(No subject)')}</div>
    <pre style="margin:0; padding:14px; background:#0d1310; border:1px solid var(--border); border-radius:8px; color:#edf0ea; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12.5px; line-height:1.55; white-space:pre-wrap; word-break:break-word; max-height:46vh; overflow-y:auto;">${escapeHtml(rawBody)}</pre>
    <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
      <button type="button" class="btn btn-secondary" onclick="copySentEmailBody()">📋 Copy Full Email Text</button>
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        ${isInvoice && item.invoice_id
          ? `<a class="btn btn-gold" style="text-decoration:none;" href="/invoices.html?edit=${encodeURIComponent(item.invoice_id)}">Open Invoice / PDF ↗</a>`
          : `<button type="button" class="btn btn-gold" onclick="closeModal('modal-view-email-copy'); resendConf('${escapeHtml(item.id)}')">Resend This Email</button>`}
        <button type="button" class="btn btn-secondary" onclick="closeModal('modal-view-email-copy')">Close</button>
      </div>
    </div>
  `;
  openModal('modal-view-email-copy');
};

window.copySentEmailBody = async function() {
  try {
    await navigator.clipboard.writeText(lastViewedEmailCopyText || '');
    showToast('📋 Copied email copy to clipboard.');
  } catch (e) {
    alert('Could not copy automatically — please select and copy the text manually.');
  }
};

let emailUndoTickTimer = null;
function renderEmailUndoBar() {
  const bar = document.getElementById('email-undo-bar');
  if (!bar) return;
  const nowSec = Date.now() / 1000;
  const active = (App.queuedEmails || []).filter(q => (q.send_after - nowSec) > -1);
  if (!active.length) {
    bar.hidden = true;
    bar.innerHTML = '';
    if (emailUndoTickTimer) { clearInterval(emailUndoTickTimer); emailUndoTickTimer = null; }
    return;
  }
  bar.hidden = false;
  bar.innerHTML = active.map(q => {
    const rem = Math.max(0, Math.ceil(q.send_after - nowSec));
    const kind = q.category === 'INVOICE' ? 'Invoice' : 'Email';
    return `<div class="email-undo-row">
      <div>⏳ <strong>Sending ${escapeHtml(kind)} ${escapeHtml(q.reference || '')}</strong> to <strong>${escapeHtml(q.recipient)}</strong> in <strong style="color:#fde68a;">${rem}s</strong>…</div>
      <div style="display:flex;gap:8px;">
        <button type="button" class="btn btn-gold" style="padding:6px 12px;font-size:12px;background:#dc2626;border-color:#ef4444;color:#fff;" onclick="retrieveQueuedEmail('${escapeHtml(q.id)}')">↩️ Retrieve Email</button>
        <button type="button" class="btn btn-secondary" style="padding:6px 10px;font-size:12px;" onclick="sendQueuedEmailNow('${escapeHtml(q.id)}')">Send Now</button>
      </div>
    </div>`;
  }).join('');
  if (!emailUndoTickTimer) {
    emailUndoTickTimer = setInterval(() => {
      renderEmailUndoBar();
      if (document.getElementById('pane-outbox')?.classList.contains('active')) renderOutboxTable();
    }, 1000);
  }
}

async function retrieveQueuedEmail(id) {
  try {
    const res = await fetch('/api/emails/retrieve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    const data = await res.json();
    if (!res.ok) {
      alert(data.error || 'Could not retrieve email.');
    } else {
      playStatusBlipSound();
      showToast(`↩️ ${data.message || 'Email retrieved before sending!'}`);
    }
    loadData();
  } catch (err) {
    alert('Failed to retrieve email.');
  }
}

async function sendQueuedEmailNow(id) {
  try {
    const res = await fetch('/api/emails/send-now', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id })
    });
    if (res.ok) {
      showToast('📤 Sending email now…');
      loadData();
    }
  } catch (err) {}
}

async function sendDisregardNotice(recipient, reference, subject, bookingId) {
  if (!confirm(`Send a polite "Please disregard previous email" notice to ${recipient} for ${reference || 'this email'}?`)) return;
  try {
    const res = await fetch('/api/emails/disregard', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recipient, reference, subject, booking_id: bookingId || null })
    });
    const data = await res.json();
    if (!res.ok) throw Error(data.error || 'Could not send disregard notice.');
    playStatusBlipSound();
    showToast(`✅ ${data.message || 'Disregard notice sent.'}`);
    loadData();
  } catch (err) {
    alert(err.message || 'Failed to send disregard notice.');
  }
}

async function resendConf(confId) {
  try {
    const res = await fetch('/api/confirmations/resend', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirmation_id: confId, queue_for_undo: true })
    });
    const data = await res.json();
    if (data.success) {
      showToast(data.queued ? `⏳ Email queued (${data.delay_seconds || 60}s) — click "Retrieve Email" to cancel before sending.` : 'Confirmation email resent!');
      loadData();
    } else {
      alert(data.error || 'Could not resend confirmation email.');
      loadData();
    }
  } catch (err) {}
}

// View Voucher Modal
async function viewVoucher(bookingId) {
  try {
    const res = await fetch(`/api/bookings/${bookingId}`);
    const data = await res.json();
    if (!data.booking) return;

    const b = data.booking;
    const body = document.getElementById('voucher-details-body');
    if (!body) return;

    body.innerHTML = `
      <a class="btn btn-secondary" href="/api/bookings/${encodeURIComponent(b.id)}/confirmation.pdf">Download booking confirmation PDF</a>
      <div style="background: #09090c; border: 1px solid var(--gold-border); border-radius: 10px; padding: 20px; display: flex; flex-direction: column; gap: 14px;">
        <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px dashed var(--gold-border); padding-bottom: 10px;">
          <div>
            <div style="font-family: var(--font-serif); font-size: 16px; color: #fff; font-weight: 700;">GA CHAUFFEUR SERVICES</div>
            <div style="font-size: 12px; color: var(--gold-accent);">Ref: ${b.confirmation_code}</div>
          </div>
          <div style="text-align: right; font-size: 20px; font-weight: 700; color: var(--gold-accent); font-family: var(--font-mono);">
            £${parseFloat(b.fare_amount).toFixed(2)} GBP
          </div>
        </div>

        <div>
          <span style="font-size: 10px; color: var(--text-dim); text-transform: uppercase;">PASSENGER</span>
          <div style="font-size: 16px; font-weight: 700; color: #fff;">${escapeHtml(b.customer_name)}</div>
          <div style="font-size: 12px; color: var(--text-muted);">${escapeHtml(b.customer_phone)} • ${escapeHtml(b.customer_email)}</div>
        </div>

        <div style="background: #141418; padding: 12px; border-radius: 6px; font-size: 13px;">
          <div style="color: var(--gold-accent); font-size: 11px; font-weight: 700;">PICKUP:</div>
          <div style="color: #fff; margin-bottom: 6px;">${escapeHtml(b.pickup_address)} (${escapeHtml(b.pickup_datetime)})</div>
          <div style="color: #38bdf8; font-size: 11px; font-weight: 700;">DESTINATION:</div>
          <div style="color: #fff;">${escapeHtml(b.dropoff_address)}</div>
        </div>

        <!-- Pricing Breakdown -->
        <div style="background: #141418; padding: 12px; border-radius: 6px; font-size: 12px; display: flex; flex-direction: column; gap: 4px;">
          <div style="display: flex; justify-content: space-between; color: var(--text-muted);">
            <span>Base Journey Fare:</span>
            <span style="color: #fff;">£${parseFloat(b.fare_amount || 0).toFixed(2)}</span>
          </div>
          ${parseFloat(b.parking_fee || 0) > 0 ? `
            <div style="display: flex; justify-content: space-between; color: #38bdf8;">
              <span>Airport Parking &amp; Meet/Greet:</span>
              <span>+£${parseFloat(b.parking_fee).toFixed(2)}</span>
            </div>
          ` : ''}
          ${parseFloat(b.congestion_charge || 0) > 0 ? `
            <div style="display: flex; justify-content: space-between; color: #facc15;">
              <span>London Congestion Charge:</span>
              <span>+£${parseFloat(b.congestion_charge).toFixed(2)}</span>
            </div>
          ` : ''}
          <div style="display: flex; justify-content: space-between; color: var(--text-muted); border-top: 1px solid var(--border); padding-top: 4px;">
            <span>VAT (20%):</span>
            <span style="color: #fff;">£${parseFloat(b.vat_amount || 0).toFixed(2)}</span>
          </div>
          <div style="display: flex; justify-content: space-between; color: var(--gold-accent); font-weight: bold; font-size: 14px; border-top: 1px solid var(--border-light); padding-top: 6px;">
            <span>Total Pre-Authorised:</span>
            <span>£${parseFloat(b.total_fare || b.fare_amount || 0).toFixed(2)} GBP</span>
          </div>
          ${b.payment_status === 'PRE_AUTHORIZED' ? `
            <div style="background: rgba(74, 222, 128, 0.1); border: 1px solid rgba(74, 222, 128, 0.3); border-radius: 4px; padding: 6px 10px; margin-top: 6px; font-size: 11px; color: #4ade80;">
              💳 <strong>Pre-Authorised Hold:</strong> ${escapeHtml(b.card_brand || 'Card')} ending in •••• ${escapeHtml(b.card_last4 || '')} (Ref: ${escapeHtml(b.card_auth_code || 'VERIFIED')})
            </div>
          ` : ''}
        </div>

        <div style="display: flex; justify-content: space-between; font-size: 12px; color: var(--text-muted);">
          <span>Vehicle: <strong style="color: #fff;">${b.vehicle_model || 'To be allocated'}</strong></span>
          <span>Reg: <strong style="color: var(--gold-accent);">${b.license_plate || '-'}</strong></span>
        </div>
      </div>
    `;

    document.getElementById('modal-voucher').style.display = 'flex';
  } catch (err) {}
}

async function requestTaxInvoice(bookingId) {
  if (!confirm('Email Dispatch a request to prepare this tax invoice?')) return;
  try {
    const response = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}/request-invoice`, {method: 'POST'});
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not request the tax invoice.');
    showToast('Tax invoice request emailed to Dispatch.');
  } catch (error) {
    alert(error.message);
  }
}

function showToast(msg) {
  const stack = document.getElementById('toast-stack');
  if (!stack) return;

  const item = document.createElement('div');
  item.className = 'toast-item';
  item.textContent = msg;
  stack.appendChild(item);

  setTimeout(() => {
    item.remove();
  }, 3500);
}

function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}


function updateCustomerUnread(count) {
  const badge = document.getElementById('customer-chat-unread');
  App.customerUnread = count;
  badge.textContent = count;
  badge.hidden = count === 0;
}

async function customerChatRequest(action, code, message) {
  const response = await fetch('/api/customer-chat', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action, code, message})
  });
  const result = await response.json();
  if (!response.ok) throw Error(result.error || 'Unable to load the conversation.');
  return result;
}

async function openUnreadCustomerMessage() {
  try {
    const inbox = await customerChatRequest('inbox');
    const unread = inbox.threads.find(thread => thread.unread > 0);
    openCustomerChat(unread?.confirmation_code);
  } catch (error) {
    showToast(error.message);
  }
}

function openCustomerChat(reference) {
  const select = document.getElementById('customer-chat-select');
  if (reference && ![...select.options].some(option => option.value === reference)) {
    select.add(new Option(reference, reference));
  }
  if (reference) select.value = reference;
  openModal('modal-customer-chat');
  refreshCustomerChat();
}

function renderCustomerChatBookingDetails(reference) {
  const pane = document.getElementById('customer-chat-details-pane');
  if (!pane) return;
  if (!reference) {
    pane.innerHTML = '<p style="margin:0;color:#94a3b8;">Select a booking conversation to view its full journey &amp; enquiry details alongside the messages.</p>';
    return;
  }
  const b = (App.bookings || []).find(row => row.confirmation_code === reference);
  if (!b) {
    pane.innerHTML = `<p style="margin:0;color:#94a3b8;">Loading details for <strong>${escapeHtml(reference)}</strong>…</p>`;
    return;
  }
  const isUnpaidEnquiry = b.payment_status === 'UNPAID_ENQUIRY';
  const paymentBadge = isUnpaidEnquiry
    ? '<span style="background:rgba(251,191,36,0.2);border:1px solid rgba(251,191,36,0.6);color:#fbbf24;font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;">❓ UNPAID ENQUIRY (Not Paid)</span>'
    : b.payment_status === 'PRE_AUTHORIZED'
      ? `<span style="background:rgba(74,222,128,0.16);border:1px solid rgba(74,222,128,0.45);color:#4ade80;font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;">💳 PRE-AUTH</span>`
      : b.payment_status === 'CORPORATE_INVOICE'
        ? '<span style="background:rgba(201,184,148,0.2);border:1px solid #c9b894;color:#c9b894;font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;">🏢 CORPORATE</span>'
        : b.payment_status === 'PAID'
          ? '<span style="background:rgba(52,211,153,0.18);border:1px solid rgba(52,211,153,0.45);color:#34d399;font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;">✓ PAID</span>'
          : `<span style="background:rgba(148,163,184,0.18);border:1px solid rgba(148,163,184,0.4);color:#cbd5e1;font-size:11px;font-weight:700;padding:3px 8px;border-radius:999px;">${escapeHtml((b.payment_status || b.status || 'PENDING').replace(/_/g, ' '))}</span>`;
  let stopsText = '';
  try {
    const parsedStops = Array.isArray(b.stops) ? b.stops : (b.stops ? JSON.parse(b.stops) : []);
    if (Array.isArray(parsedStops) && parsedStops.length) stopsText = parsedStops.join(' → ');
  } catch (_) {}
  const fareNum = parseFloat(b.total_fare || b.fare_amount || 0);
  const fareDisplay = fareNum > 0
    ? `£${fareNum.toFixed(2)}${isUnpaidEnquiry ? ' (Not Paid Yet)' : ''}`
    : (isUnpaidEnquiry ? 'Custom quote requested (Not Paid Yet)' : '£0.00');
  const vehicleNames = {
    mercedes_s_class: 'Mercedes-Benz S-Class',
    mercedes_v_class: 'Mercedes-Benz V-Class',
    range_rover_autobiography: 'Range Rover Autobiography LWB'
  };
  const vehicleLabel = vehicleNames[b.vehicle_class] || b.vehicle_class || 'Not selected';
  const chauffeurLabel = b.chauffeur_name ? `${b.chauffeur_name}${b.license_plate ? ` [${b.license_plate}]` : ''}` : 'Unallocated';
  pane.innerHTML = `
    <h4>
      <span>${escapeHtml(b.confirmation_code)} · ${escapeHtml(b.customer_name || 'Customer')}</span>
      ${paymentBadge}
    </h4>
    <div style="font-size:12px;color:#94a3b8;margin-bottom:8px;">
      Status: <strong style="color:#f8fafc;">${escapeHtml(b.status || 'PENDING')}</strong> · Chauffeur: <strong style="color:#f8fafc;">${escapeHtml(chauffeurLabel)}</strong>
    </div>
    <div class="customer-chat-detail-grid">
      <div class="customer-chat-detail-item">
        <span>Phone</span>
        <strong>${b.customer_phone ? `<a href="tel:${escapeHtml(b.customer_phone)}" style="color:#c9b894;text-decoration:none;">${escapeHtml(b.customer_phone)}</a>` : 'Not provided'}</strong>
      </div>
      <div class="customer-chat-detail-item">
        <span>Email</span>
        <strong>${b.customer_email ? `<a href="mailto:${escapeHtml(b.customer_email)}" style="color:#c9b894;text-decoration:none;">${escapeHtml(b.customer_email)}</a>` : 'Not provided'}</strong>
      </div>
      <div class="customer-chat-detail-item">
        <span>Pickup Date &amp; Time</span>
        <strong>${escapeHtml(b.pickup_datetime || 'To be confirmed')}</strong>
      </div>
      <div class="customer-chat-detail-item">
        <span>Service &amp; Vehicle</span>
        <strong>${escapeHtml(b.service_type || 'Chauffeur service')} · ${escapeHtml(vehicleLabel)}</strong>
      </div>
      <div class="customer-chat-detail-item customer-chat-detail-full">
        <span>Pickup Address</span>
        <strong>${escapeHtml(b.pickup_address || 'Not specified')}</strong>
      </div>
      ${stopsText ? `<div class="customer-chat-detail-item customer-chat-detail-full"><span>Intermediate Stops</span><strong>${escapeHtml(stopsText)}</strong></div>` : ''}
      <div class="customer-chat-detail-item customer-chat-detail-full">
        <span>Drop-off Address</span>
        <strong>${escapeHtml(b.dropoff_address || 'Not specified')}</strong>
      </div>
      <div class="customer-chat-detail-item">
        <span>Passengers &amp; Luggage</span>
        <strong>${escapeHtml(String(b.passenger_count || 1))} pax · ${escapeHtml(String(b.large_cases || 0))} large, ${escapeHtml(String(b.medium_cases || 0))} med</strong>
      </div>
      <div class="customer-chat-detail-item">
        <span>Flight</span>
        <strong>${escapeHtml(b.flight_number || 'None')}</strong>
      </div>
      <div class="customer-chat-detail-item customer-chat-detail-full" style="background:rgba(201,184,148,0.1);border:1px solid rgba(201,184,148,0.28);border-radius:8px;padding:10px 12px;">
        <span>Estimated / Quoted Total</span>
        <strong style="color:#c9b894;font-size:15px;">${escapeHtml(fareDisplay)}</strong>
      </div>
      ${b.special_requests ? `<div class="customer-chat-detail-item customer-chat-detail-full" style="background:rgba(255,255,255,0.04);border-radius:8px;padding:10px 12px;"><span>Enquiry &amp; Special Requests</span><div style="white-space:pre-wrap;color:#e2e8f0;margin-top:3px;line-height:1.45;">${escapeHtml(b.special_requests)}</div></div>` : ''}
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px;padding-top:12px;border-top:1px solid rgba(255,255,255,0.1);">
      <button type="button" class="btn btn-secondary" style="font-size:12px;padding:6px 10px;" onclick="closeModal('modal-customer-chat'); openEditBookingModal('${escapeHtml(b.id)}')">✏️ Edit Booking</button>
      <button type="button" class="btn btn-secondary" style="font-size:12px;padding:6px 10px;" onclick="closeModal('modal-customer-chat'); openAllocateModal('${escapeHtml(b.id)}')">🚗 ${b.chauffeur_id ? 'Change Car' : 'Allocate Car'}</button>
      <button type="button" class="btn btn-secondary" style="font-size:12px;padding:6px 10px;" onclick="sendBookingConfirmationEmail('${escapeHtml(b.id)}')">✉️ Send Confirmation</button>
    </div>
  `;
}

async function refreshCustomerChat() {
  const select = document.getElementById('customer-chat-select');
  const status = document.getElementById('customer-chat-status');
  const history = document.getElementById('customer-chat-history');
  const form = document.getElementById('customer-chat-form');
  const download = document.getElementById('customer-chat-export');
  let reference = select.value;

  try {
    const inbox = await customerChatRequest('inbox');
    if (select.value !== reference) return;
    if (!reference && inbox.threads.length) {
      const preferred = inbox.threads.find(t => Number(t.unread || 0) > 0) || inbox.threads[0];
      if (preferred?.confirmation_code) reference = preferred.confirmation_code;
    }
    const active = document.createElement('optgroup');
    active.label = 'Active';
    const archive = document.createElement('optgroup');
    archive.label = 'Archived';
    const threads = new Map(inbox.threads.map(thread => [thread.confirmation_code, thread]));
    if (reference && !threads.has(reference)) {
      const booking = App.bookings.find(b => b.confirmation_code === reference);
      threads.set(reference, booking || {customer_name: '', status: ''});
    }
    for (const [code, thread] of threads) {
      const label = [code, thread.customer_name, thread.unread ? `${thread.unread} new` : ''].filter(Boolean).join(' · ');
      const group = ['COMPLETED', 'CANCELLED'].includes(thread.status) ? archive : active;
      group.append(new Option(label, code, false, code === reference));
    }
    const optionsSignature = JSON.stringify([...threads].map(([code, thread]) =>
      [code, thread.customer_name, thread.status, thread.unread]));
    if (select.dataset.options !== optionsSignature) {
      select.replaceChildren(new Option('Select a conversation', ''), active, archive);
      select.value = reference;
      select.dataset.options = optionsSignature;
    } else if (reference && select.value !== reference) {
      select.value = reference;
    }
    renderCustomerChatBookingDetails(reference);
    if (!reference) {
      history.replaceChildren();
      status.textContent = inbox.threads.length ? 'Select a booking to open its messages.' : 'No customer messages yet.';
      form.hidden = true;
      download.hidden = true;
      return;
    }
    const conversation = await customerChatRequest('read', reference);
    if (select.value !== reference) return;
    const transcript = JSON.stringify(conversation.messages);
    if (history.dataset.transcript !== transcript) {
      history.replaceChildren(...conversation.messages.map(row => {
        const item = document.createElement('li');
        const isCustomer = row.sender === 'customer';
        item.className = isCustomer ? 'chat-msg-customer' : 'chat-msg-dispatch';
        const meta = document.createElement('span');
        meta.className = 'chat-msg-meta';
        const stamp = row.sent_at ? String(row.sent_at).replace('T', ' ').slice(0, 16) : '';
        meta.textContent = `${isCustomer ? 'Customer' : 'Dispatch'}${stamp ? ' · ' + stamp : ''}`;
        const body = document.createElement('div');
        body.textContent = row.message;
        item.append(meta, body);
        return item;
      }));
      history.scrollTop = history.scrollHeight;
      history.dataset.transcript = transcript;
    }
    status.textContent = conversation.closed ? 'Booking closed. Download the transcript to keep a copy.'
      : 'Live chat is open — customer sees your replies instantly.';
    form.hidden = conversation.closed;
    download.hidden = !conversation.closed || !conversation.messages.length;
    updateCustomerUnread(inbox.threads.reduce((count, thread) =>
      count + (thread.confirmation_code === reference ? 0 : Number(thread.unread || 0)), 0));
    updateDispatchAlarm();
  } catch (error) {
    if (select.value === reference) status.textContent = error.message;
  }
}

async function sendCustomerChatReply(event) {
  event.preventDefault();
  const entry = document.getElementById('customer-chat-reply');
  const reference = document.getElementById('customer-chat-select').value;
  if (!entry.value.trim()) return;
  const button = event.submitter;
  if (button) button.disabled = true;
  try {
    await customerChatRequest('send', reference, entry.value);
    entry.value = '';
    await refreshCustomerChat();
  } catch (error) {
    document.getElementById('customer-chat-status').textContent = error.message;
  } finally {
    if (button) button.disabled = false;
  }
}

async function downloadCustomerChat() {
  const reference = document.getElementById('customer-chat-select').value;
  try {
    const transcript = await customerChatRequest('download', reference);
    const body = [`GA Chauffeurs · ${reference}`, ...transcript.messages.map(row =>
      `${row.sent_at} · ${row.sender === 'customer' ? 'Customer' : 'Dispatch'}\n${row.message}`
    )].join('\n\n');
    const url = URL.createObjectURL(new Blob([body], {type: 'text/plain'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = `${reference}-customer-chat.txt`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) {
    document.getElementById('customer-chat-status').textContent = error.message;
  }
}

async function enableDispatchPush(button, restore = false) {
  if (!button) return;
  const macBridge = window.webkit?.messageHandlers?.dispatchAlerts;
  if (macBridge) {
    button.textContent = 'Enable Mac notifications';
    if (!restore) macBridge.postMessage({enable: true});
    return;
  }
  await GAPhonePush[restore ? 'restore' : 'enable'](button, () => fetch('/api/dispatch/push-key'), subscription =>
    fetch('/api/dispatch/push-subscription', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(subscription)
    }), showToast, '/');
}

async function testDispatchPush(button) {
  const status = document.getElementById('dispatch-phone-test-status');
  button.disabled = true;
  status.textContent = 'Checking this device…';
  const macBridge = window.webkit?.messageHandlers?.dispatchAlerts;
  if (macBridge) {
    macBridge.postMessage({test: true});
    status.textContent = 'Check your Mac for a GA Dispatch test banner and sound.';
    button.disabled = false;
    return;
  }
  try {
    const registration = await navigator.serviceWorker?.getRegistration('/');
    const subscription = await registration?.pushManager.getSubscription();
    if (!subscription || window.Notification?.permission !== 'granted') {
      throw Error('Open Dispatch from your iPhone Home Screen and enable phone notifications first.');
    }
    const response = await fetch('/api/dispatch/test-push', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({endpoint:subscription.endpoint})
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not send the test notification.');
    status.textContent = 'The push service accepted the test for this device. Check Notification Centre.';
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

const lastMacAlerts = {};

function notifyMacDispatch(alertGroups) {
  const bridge = window.webkit?.messageHandlers?.dispatchAlerts;
  if (!bridge) return;
  const changes = {};
  for (const [type, items] of Object.entries(alertGroups)) {
    const previous = lastMacAlerts[type] || [];
    if (items.some(item => !previous.includes(item))) changes[type] = true;
    else if (!items.length && previous.length) changes[type] = false;
    lastMacAlerts[type] = items;
  }
  if (Object.keys(changes).length) bridge.postMessage(changes);
}

function updateDispatchAlarm() {
  const banner = document.getElementById('dispatch-persistent-alerts');
  const updates = App.pendingAlerts;
  const unreadChauffeurMessages = (App.driverMessages || []).filter(message => message.sender_role === 'DRIVER' && !Number(message.is_read));
  const driverMessages = unreadChauffeurMessages.length;
  const customers = App.customerUnread || 0;
  notifyMacDispatch({
    booking: updates.map(update => update.key),
    chauffeur: unreadChauffeurMessages.map(message => message.id),
    customer: Array.from({length: customers}, (_, index) => index),
    urgent: App.urgentBookings.map(({b}) => b.confirmation_code || b.id)
  });
  banner.hidden = !(updates.length || driverMessages || customers);
  const latest = updates[0];
  const heading = document.getElementById('dispatch-alert-heading');
  heading.textContent = latest ? `${updates.length} booking ${updates.length === 1 ? 'update' : 'updates'}` : 'Messages';
  const bookingButton = document.getElementById('dispatch-alert-booking');
  bookingButton.hidden = !latest;
  bookingButton.textContent = latest ? `${latest.confirmation_code} · ${shortBookingAlert(latest)}` : '';
  document.getElementById('dispatch-alert-drivers').hidden = driverMessages === 0;
  document.getElementById('dispatch-alert-customers').hidden = customers === 0;
  const shouldRing = App.audioEnabled && (!banner.hidden || App.urgentBookings.length > 0);
  if (shouldRing && App.alertTimer === null) {
    const ring = () => App.urgentBookings.length ? playOneHourUrgentSound() : playNewBookingSound();
    ring();
    App.alertTimer = setInterval(ring, 2500);
  } else if (!shouldRing && App.alertTimer !== null) {
    clearInterval(App.alertTimer);
    App.alertTimer = null;
  }
}

function shortBookingAlert(alert) {
  const labels = {
    BOOKING_CREATED: 'New booking',
    BOOKING_ENQUIRY: 'Unpaid booking enquiry',
    ALLOCATION_DUE: 'Allocation reminder',
    CHAUFFEUR_LATE: 'Chauffeur may be late',
    AMENDMENT_REQUESTED_2H: 'Amendment needs approval',
    CUSTOMER_AMENDMENT_APPROVED: 'Amendment approved'
  };
  if (labels[alert.action]) return labels[alert.action];
  const details = String(alert.details || '');
  return details.startsWith('Updated ') && details.length <= 100 ? details : 'Booking details changed';
}

async function reviewDispatchAlert() {
  const alert = App.pendingAlerts[0];
  if (!alert) return;
  if (alert.action === 'BOOKING_ENQUIRY' && alert.confirmation_code) {
    openCustomerChat(alert.confirmation_code);
  } else {
    const job = App.bookings.find(row => row.id === alert.booking_id);
    await showUrgentBooking(job || {id: alert.booking_id, confirmation_code: alert.confirmation_code});
  }
  const keys = [alert.key];
  try {
    const response = await fetch('/api/dispatch/ack-alerts', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({keys})
    });
    if (!response.ok) throw Error('Could not acknowledge the updates.');
    await loadData();
  } catch (error) {
    showToast(error.message);
  }
}


async function downloadDispatchBackup() {
  const status = document.getElementById('dispatch-backup-result');
  const filename = `dispatch-backup-${new Date().toISOString().slice(0, 10)}.json`;
  try {
    const macDownloader = window.webkit?.messageHandlers?.dispatchDownloads;
    if (macDownloader) {
      macDownloader.postMessage({
        url: new URL('/api/dispatch/backup', window.location.origin).href,
        filename,
        folder: ''
      });
      if (status) status.textContent = `Saving ${filename} to your Downloads folder…`;
      return;
    }
    const response = await fetch('/api/dispatch/backup');
    if (!response.ok) throw Error('Could not download the Dispatch backup.');
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (status) status.textContent = `Downloaded ${filename} to your Downloads folder.`;
  } catch (error) {
    if (status) status.textContent = error.message;
  }
}

async function restoreDispatchBackup(event) {
  event.preventDefault();
  const status = document.getElementById('dispatch-backup-result');
  const file = document.getElementById('dispatch-backup-file').files[0];
  const pasted = document.getElementById('dispatch-backup-content');
  if (!file && !pasted.value.trim()) { status.textContent = 'Select a file or paste backup JSON.'; return; }
  event.submitter.disabled = true;
  try {
    const response = await fetch('/api/dispatch/restore', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: file ? await file.text() : pasted.value
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not restore the Dispatch backup.');
    pasted.value = '';
    const invoices = result.restored.invoices || 0;
    status.textContent = `Restored ${result.restored.bookings} bookings${invoices ? ' and ' + invoices + ' invoices' : ''}.`;
    await loadData();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    event.submitter.disabled = false;
  }
}

function googleDirections(address) {
  return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(address || '')}&travelmode=driving&dir_action=navigate`;
}

async function openBookingLog(id) {
  const title = document.getElementById('booking-log-title');
  const history = document.getElementById('booking-log-history');
  history.textContent = 'Loading booking history…';
  openModal('modal-booking-log');
  try {
    const response = await fetch(`/api/bookings/${encodeURIComponent(id)}`);
    const result = await response.json();
    if (!response.ok) throw Error(result.error || 'Could not load booking history.');
    title.textContent = `Booking log · ${result.booking.confirmation_code}${result.booking.status === "DELETED" ? " · Deleted" : ""}`;
    if (!result.actions?.length) {
      history.textContent = 'No actions are recorded for this booking.';
      return true;
    }
    history.replaceChildren(...result.actions.map(action => {
      const row = document.createElement('section');
      const heading = document.createElement('strong');
      const details = document.createElement('p');
      const meta = document.createElement('small');
      heading.textContent = action.action.replaceAll('_', ' ');
      details.textContent = action.details || '';
      meta.textContent = [action.timestamp, action.actor, action.request_ip && `IP ${action.request_ip}`,
        action.network_trace && `Trace ${action.network_trace}`].filter(Boolean).join(' · ');
      row.append(heading, details, meta);
      return row;
    }));
    return true;
  } catch (error) {
    history.textContent = error.message;
    return false;
  }
}


let dispatchMapsLoad;
let dispatchMapsDenied = false;

function loadDispatchMaps(key) {
  if (window.google?.maps?.Map) return Promise.resolve(google.maps);
  dispatchMapsLoad ||= new Promise((resolve, reject) => {
    if (!key) return reject(Error('Google Maps is unavailable.'));
    const script = document.createElement('script');
    const url = new URL('https://maps.googleapis.com/maps/api/js');
    url.search = new URLSearchParams({key, callback:'gaDispatchMapsReady', loading:'async'});
    window.gaDispatchMapsReady = () => resolve(google.maps);
    window.gm_authFailure = () => {
      dispatchMapsDenied = true;
      document.getElementById('dispatch-map-status').textContent = 'Google Maps could not load for this Dispatch address.';
    };
    script.onerror = () => reject(Error('Google Maps could not load.'));
    script.src = url;
    script.async = true;
    document.head.append(script);
  }).catch(error => {
    dispatchMapsLoad = null;
    throw error;
  });
  return dispatchMapsLoad;
}

function drawTrackingVehicle(ctx, tier) {
  const van = tier === 'mercedes_v_class';
  const suv = tier === 'range_rover_autobiography';
  const width = van ? 22 : suv ? 21 : 18;
  const length = van ? 43 : suv ? 39 : 41;
  const nose = van ? 18 : suv ? 16 : 11;
  const tail = van ? 19 : suv ? 17 : 12;
  ctx.fillStyle = '#17191d';
  for (const y of [-length + 15, length - 24]) {
    ctx.fillRect(-width - 4, y, 8, 12);
    ctx.fillRect(width - 4, y, 8, 12);
  }
  ctx.beginPath();
  ctx.moveTo(-nose, -length);
  ctx.quadraticCurveTo(-width, -length + 4, -width, -length + 14);
  ctx.lineTo(-width, length - 14);
  ctx.quadraticCurveTo(-width, length - 2, -tail, length);
  ctx.lineTo(tail, length);
  ctx.quadraticCurveTo(width, length - 2, width, length - 14);
  ctx.lineTo(width, -length + 14);
  ctx.quadraticCurveTo(width, -length + 4, nose, -length);
  ctx.closePath();
  const paint = ctx.createLinearGradient(-width, 0, width, 0);
  paint.addColorStop(0, '#414850');
  paint.addColorStop(.3, '#171a1f');
  paint.addColorStop(.75, '#090b0e');
  paint.addColorStop(1, '#555e68');
  ctx.fillStyle = paint;
  ctx.fill();
  ctx.lineWidth = 2;
  ctx.strokeStyle = '#a3a9af';
  ctx.stroke();

  const cabinTop = van ? -24 : suv ? -21 : -15;
  ctx.fillStyle = '#293d4e';
  ctx.beginPath();
  ctx.moveTo(-width + 6, cabinTop + 10);
  ctx.lineTo(-width + 8, cabinTop);
  ctx.lineTo(width - 8, cabinTop);
  ctx.lineTo(width - 6, cabinTop + 10);
  ctx.lineTo(width - 6, van ? 34 : 25);
  ctx.lineTo(-width + 6, van ? 34 : 25);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = '#111419';
  const roofHeight = van ? 32 : suv ? 25 : 19;
  ctx.fillRect(-width + 8, cabinTop + 12, width * 2 - 16, roofHeight);
  ctx.fillStyle = '#545a62';
  ctx.fillRect(-width + 8, cabinTop + 12 + roofHeight, width * 2 - 16, 2);
  ctx.fillStyle = '#dbedf7';
  ctx.fillRect(-nose, -length + 4, 7, 3);
  ctx.fillRect(nose - 7, -length + 4, 7, 3);
  ctx.fillStyle = '#ef5e55';
  ctx.fillRect(-tail, length - 6, 7, 3);
  ctx.fillRect(tail - 7, length - 6, 7, 3);
}

function chauffeurShortTag(chauffeur) {
  const firstName = String(chauffeur?.name || '').trim().split(/\s+/)[0] || '';
  const sign = String(chauffeur?.call_sign || '').trim().toUpperCase();
  const label = [sign, firstName].filter(Boolean).join(' ').trim();
  return label.length > 18 ? label.slice(0, 17) + '…' : label;
}

function drawRoundedRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function liveVehicleIcon(maps, tier, heading, chauffeur, highlighted = false) {
  const tag = chauffeurShortTag(chauffeur);
  const canvas = document.createElement('canvas');
  canvas.width = 240;
  canvas.height = 148;
  const ctx = canvas.getContext('2d');
  const cx = 120;
  const cy = 92;

  // Soft gold highlight halo beneath the vehicle when selected
  if (highlighted) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, 46, 0, Math.PI * 2);
    ctx.fillStyle = 'rgba(201, 184, 148, 0.34)';
    ctx.fill();
    ctx.lineWidth = 4;
    ctx.strokeStyle = '#e6c88a';
    ctx.stroke();
    ctx.restore();
  }

  // Draw top-down vehicle + heading indicator
  ctx.save();
  ctx.translate(cx, cy);
  if (heading != null) {
    ctx.rotate(heading * Math.PI / 180);
    ctx.beginPath();
    ctx.moveTo(0, -52);
    ctx.lineTo(6, -42);
    ctx.lineTo(-6, -42);
    ctx.closePath();
    ctx.fillStyle = highlighted ? '#e6c88a' : '#c9b894';
    ctx.fill();
  }
  drawTrackingVehicle(ctx, tier);
  ctx.restore();

  // Compact luxury dark-green & gold pill badge above vehicle: e.g. "GA1 George"
  if (tag) {
    ctx.save();
    ctx.font = '700 20px "DM Sans", -apple-system, BlinkMacSystemFont, sans-serif';
    const textW = ctx.measureText(tag).width;
    const pillW = Math.min(228, Math.max(76, textW + 26));
    const pillH = 34;
    const px = cx - pillW / 2;
    const py = 6;

    ctx.shadowColor = 'rgba(0, 0, 0, 0.45)';
    ctx.shadowBlur = 8;
    ctx.shadowOffsetY = 2;
    drawRoundedRect(ctx, px, py, pillW, pillH, 17);
    ctx.fillStyle = highlighted ? '#e6c88a' : '#17211c';
    ctx.fill();

    ctx.shadowColor = 'transparent';
    ctx.lineWidth = highlighted ? 3 : 2.2;
    ctx.strokeStyle = highlighted ? '#ffffff' : '#c9b894';
    ctx.stroke();

    ctx.fillStyle = highlighted ? '#141e19' : '#e8d6ad';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(tag, cx, py + pillH / 2 + 1);
    ctx.restore();
  }

  return {
    url: canvas.toDataURL(),
    scaledSize: new maps.Size(120, 74),
    anchor: new maps.Point(60, 46)
  };
}

let liveTrackingController = null;

function highlightLiveJob(bookingId, scrollToRow = true) {
  App.highlightedBookingId = bookingId || null;
  if (bookingId) {
    App.expandedBookingIds.add(bookingId);
  }
  renderJobsList();
  if (bookingId && scrollToRow) {
    requestAnimationFrame(() => {
      const row = document.querySelector(`tr[data-booking-id="${CSS.escape(String(bookingId))}"]`);
      if (row) row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  }
}

function focusChauffeurOnLiveMap(chauffeurId, bookingId = null, opts = {}) {
  App.highlightedChauffeurId = chauffeurId || null;
  if (bookingId) App.highlightedBookingId = bookingId;
  App.pendingLiveFocus = { chauffeurId, bookingId };
  if (liveTrackingController && typeof liveTrackingController.focusById === 'function') {
    liveTrackingController.focusById(chauffeurId, bookingId);
    const panel = document.getElementById('dispatch-live-tracking');
    if (panel && !opts.keepExpanded) panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } else {
    openLiveTracking();
  }
}

function trackingBearing(from, to) {
  const radians = Math.PI / 180;
  const a = from.lat * radians;
  const b = to.lat * radians;
  const delta = (to.lng - from.lng) * radians;
  const east = Math.sin(delta) * Math.cos(b);
  const north = Math.cos(a) * Math.sin(b) - Math.sin(a) * Math.cos(b) * Math.cos(delta);
  const metres = Math.hypot(east, north) * 6371000;
  return {metres, degrees:(Math.atan2(east, north) / radians + 360) % 360};
}

function moveTrackingMarker(entry, point) {
  if (entry.target.lat === point.lat && entry.target.lng === point.lng) return;
  cancelAnimationFrame(entry.frame);
  const from = entry.marker.getPosition();
  const lat = from.lat();
  const lng = from.lng();
  const start = performance.now();
  entry.target = point;
  function animate(now) {
    const progress = Math.min((now - start) / 750, 1);
    entry.marker.setPosition({lat:lat + (point.lat - lat) * progress, lng:lng + (point.lng - lng) * progress});
    if (progress < 1) entry.frame = requestAnimationFrame(animate);
  }
  entry.frame = requestAnimationFrame(animate);
}

let trackingSession;

function closeLiveTracking(returnFocus = true) {
  if (!trackingSession) return;
  trackingSession.abort();
  trackingSession = null;
  liveTrackingController = null;
  document.getElementById('dispatch-live-tracking').hidden = true;
  const toggle = document.getElementById('live-tracking-toggle');
  toggle.setAttribute('aria-expanded', 'false');
  if (returnFocus) toggle.focus();
}

async function openLiveTracking() {
  if (trackingSession) return;
  switchTab('jobs');
  const panel = document.getElementById('dispatch-live-tracking');
  const list = document.getElementById('dispatch-live-locations');
  const status = document.getElementById('dispatch-map-status');
  const routeStatus = document.getElementById('dispatch-route-status');
  const container = document.getElementById('dispatch-live-map');
  const session = new AbortController();
  trackingSession = session;
  const markers = new Map();
  const streets = new Map();
  let geocoder;
  let maps, map, framed = false;
  const routes = new Map();
  const overview = document.getElementById('dispatch-fit-routes');
  overview.hidden = true;
  overview.onclick = () => {
    const bounds = new maps.LatLngBounds();
    markers.forEach(({marker}) => bounds.extend(marker.getPosition()));
    routes.forEach(route => (route.path || []).forEach(point => bounds.extend(point)));
    if (!bounds.isEmpty()) map.fitBounds(bounds, 45);
  };
  const colors = ['#21c7e8', '#f4b35b', '#b292fc', '#60d9a4', '#fb83ac'];
  let latest = [];
  panel.hidden = false;
  document.getElementById('live-tracking-toggle').setAttribute('aria-expanded', 'true');
  panel.scrollIntoView({block:'nearest'});
  container.replaceChildren();
  status.textContent = 'Loading Google Maps…';
  routeStatus.textContent = '';
  list.textContent = 'Checking chauffeur locations…';

  async function trackingJSON(url, milliseconds) {
    const request = new AbortController();
    const cancel = () => request.abort();
    session.signal.addEventListener('abort', cancel, {once:true});
    const timeout = setTimeout(cancel, milliseconds);
    try {
      const response = await fetch(url, {cache:'no-store', signal:request.signal});
      if (!response.ok) throw Error('Tracking request failed.');
      return await response.json();
    } finally {
      clearTimeout(timeout);
      session.signal.removeEventListener('abort', cancel);
    }
  }

  function lookupStreet(chauffeur, point) {
    if (!maps.Geocoder) return;
    const previous = streets.get(chauffeur.id);
    const now = Date.now();
    if (previous && (now - previous.when < 25000 || (previous.road && trackingBearing(previous.point, point).metres < 30))) return;
    const request = {point, when:now, road:previous?.road};
    streets.set(chauffeur.id, request);
    geocoder ||= new maps.Geocoder();
    geocoder.geocode({location:point, region:'uk'})
      .then(({results}) => {
        if (session.signal.aborted || streets.get(chauffeur.id) !== request) return;
        request.road = results.flatMap(result => result.address_components || [])
          .find(component => component.types.includes('route'))?.long_name;
      }).catch(() => {});
  }

  function clearRoute(id) {
    routes.get(id)?.overlays.forEach(overlay => overlay.setMap(null));
    routes.delete(id);
  }

  function refreshMarkerIcons() {
    if (!maps) return;
    for (const [id, entry] of markers) {
      const ch = latest.find(row => row.id === id) || entry.chauffeur;
      const isHi = String(App.highlightedChauffeurId || '') === String(id);
      entry.marker.setIcon(liveVehicleIcon(maps, entry.tier, entry.heading, ch, isHi));
      entry.marker.setZIndex(isHi ? 50 : 10);
      entry.highlighted = isHi;
    }
  }

  function formatLiveEtaText(chauffeur) {
    if (!chauffeur) return '';
    const mins = chauffeur.eta_minutes != null ? chauffeur.eta_minutes : chauffeur.eta_minutes_to_pickup;
    const dist = chauffeur.eta_distance_mi != null ? chauffeur.eta_distance_mi : chauffeur.distance_to_pickup_mi;
    if (mins == null && dist == null) return '';
    const targetLabel = chauffeur.eta_target === 'destination' ? 'to destination' : 'to pickup';
    const parts = [];
    if (dist != null) parts.push(`${Number(dist).toFixed(1)} mi ${targetLabel}`);
    if (mins != null) {
      const arrivalClock = chauffeur.eta_arrival_time ? ` · ETA ${chauffeur.eta_arrival_time}` : '';
      const srcTag = chauffeur.eta_source === 'google_live_traffic' ? ' · Live Google Traffic' : ' · Est.';
      parts.push(`${mins} min${arrivalClock}${srcTag}`);
    }
    return parts.join(' · ');
  }

  function focusVehicle(chauffeur, { syncJob = true } = {}) {
    if (!chauffeur) return;
    App.highlightedChauffeurId = chauffeur.id;
    refreshMarkerIcons();
    if (map && chauffeur.updated_at != null) {
      map.panTo({lat:chauffeur.latitude, lng:chauffeur.longitude});
      map.setZoom(15);
    }
    const tag = chauffeurShortTag(chauffeur) || chauffeur.name || 'Chauffeur';
    const infoBits = [
      tag,
      chauffeur.journey_reference,
      chauffeur.customer_name,
      formatLiveEtaText(chauffeur)
    ].filter(Boolean);
    if (infoBits.length) routeStatus.textContent = infoBits.join(' · ');
    if (syncJob && chauffeur.journey_id) {
      highlightLiveJob(chauffeur.journey_id, true);
    }
  }

  liveTrackingController = {
    focusById(chauffeurId, bookingId) {
      const target = latest.find(row =>
        (chauffeurId && String(row.id) === String(chauffeurId)) ||
        (bookingId && String(row.journey_id) === String(bookingId))
      );
      if (target) {
        App.pendingLiveFocus = null;
        focusVehicle(target, { syncJob: false });
      }
    }
  };

  function refreshRoutes(chauffeurs) {
    const followsGPS = row => ['EN_ROUTE','ON_BOARD','NEXT_STOP'].includes(row.job_status);
    const active = chauffeurs.filter(row => row.journey_id && (!followsGPS(row) || row.updated_at != null));
    for (const id of routes.keys()) if (!active.some(row => row.id === id)) clearRoute(id);
    for (const chauffeur of active) {
      const id = chauffeur.id;
      const enRoute = chauffeur.job_status === 'EN_ROUTE';
      const key = [chauffeur.journey_id, chauffeur.job_status, chauffeur.journey_revision].join(':');
      const previous = routes.get(id);
      const point = followsGPS(chauffeur) ? {lat:chauffeur.latitude, lng:chauffeur.longitude} : null;
      if (previous?.key === key) {
        const elapsed = Date.now() - previous.checked;
        const moved = point && previous.point && chauffeur.location_live &&
          trackingBearing(previous.point, point).metres >= 45;
        if (previous.pending || elapsed < 12000 || (!moved && !previous.failed)) continue;
      }
      const state = {key, point, pending:true, checked:Date.now(), overlays:previous?.overlays || [], path:previous?.path};
      const usedColors = new Set([...routes.values()].map(route => route.color));
      const color = previous?.color || colors.find(candidate => !usedColors.has(candidate)) || colors[active.indexOf(chauffeur) % colors.length];
      state.color = color;
      if (previous?.key !== key) {
        clearRoute(id);
        state.overlays = [];
      }
      routes.set(id, state);
      trackingJSON('/api/dispatch/live-route?' + new URLSearchParams({id:chauffeur.journey_id}), 40000)
        .then(route => {
          if (session.signal.aborted || routes.get(id) !== state) return;
          state.overlays.forEach(overlay => overlay.setMap(null));
          state.overlays = [];
          state.asDirected = route.as_directed && !enRoute;
          const path = route.path.map(([lng,lat]) => ({lat,lng}));
          state.path = path;
          overview.hidden = false;
          if (path.length < 2) return;
          const pin = (position, label, title) => new maps.Marker({map, position, label:{text:label,color:'#fff'}, title,
            icon:{path:maps.SymbolPath.CIRCLE,scale:10,fillColor:color,fillOpacity:1,strokeColor:'#263347',strokeWeight:2}});
          state.overlays = [
            new maps.Polyline({map, path, strokeColor:color, strokeOpacity:.9, strokeWeight:5}),
            ...(!route.from_vehicle && !enRoute ? [pin(route.pickup_location,'A','Pickup')] : []),
            ...(route.stop_locations || []).map((position,index) => pin(position,String(index + 1),'Stop ' + (index + 1))),
            pin(route.dropoff_location,enRoute?'A':route.as_directed?'S':'B',enRoute?'Pickup':route.as_directed?'Last scheduled stop':'Destination')
          ];
        }).catch(() => { state.failed = true; }).finally(() => { state.pending = false; });
    }
    routeStatus.textContent = [...routes.values()].some(route => route.asDirected)
      ? 'As directed journeys show scheduled stops only.'
      : [...routes.values()].some(route => route.failed) ? 'Some journey routes are temporarily unavailable.' : '';
  }

  session.signal.addEventListener('abort', () => {
    for (const id of routes.keys()) clearRoute(id);
    markers.forEach(({marker, frame}) => { cancelAnimationFrame(frame); marker.setMap(null); });
  }, {once:true});

  while (!session.signal.aborted) {
    try {
      const {chauffeurs, maps_key:key} = await trackingJSON('/api/dispatch/live-locations', 8000);
      if (session.signal.aborted) return;
      latest = chauffeurs;
      if (!map) {
        try {
          maps = await loadDispatchMaps(key);
          if (session.signal.aborted) return;
          map = new maps.Map(container, {
            center:{lat:51.5074,lng:-0.1278}, zoom:12, mapTypeId:'roadmap',
            mapTypeControl:false, streetViewControl:false, fullscreenControl:false,
            styles:[
              {elementType:'geometry', stylers:[{color:'#263439'}]},
              {featureType:'water', elementType:'geometry', stylers:[{color:'#142633'}]},
              {featureType:'poi.park', elementType:'geometry', stylers:[{color:'#354f46'}]},
              {featureType:'road', elementType:'geometry.fill', stylers:[{color:'#bec6c6'}]},
              {featureType:'road.highway', elementType:'geometry.fill', stylers:[{color:'#dfc08a'}]},
              {elementType:'labels.text.fill', stylers:[{color:'#eae7dd'}]},
              {elementType:'labels.text.stroke', stylers:[{color:'#263439'}]},
              {featureType:'poi.business', stylers:[{visibility:'off'}]},
              {featureType:'transit', stylers:[{visibility:'off'}]},
              {featureType:'administrative', elementType:'geometry.stroke', stylers:[{visibility:'off'}]}
            ]
          });
        } catch (error) {
          status.textContent = error.message;
        }
      }
      if (map) {
        const bounds = new maps.LatLngBounds();
        const ids = new Set(latest.filter(row => row.updated_at != null).map(row => row.id));
        for (const [id, {marker, frame}] of markers) {
          if (!ids.has(id)) {
            cancelAnimationFrame(frame);
            marker.setMap(null);
            markers.delete(id);
            streets.delete(id);
          }
        }
        for (const chauffeur of latest) {
          if (chauffeur.updated_at == null) continue;
          const point = {lat:chauffeur.latitude, lng:chauffeur.longitude};
          bounds.extend(point);
          const tier = allocationVehicleClass(chauffeur.vehicle_class);
          const existing = markers.get(chauffeur.id);
          let heading = chauffeur.heading ?? existing?.heading;
          const isHighlighted = String(App.highlightedChauffeurId || '') === String(chauffeur.id);
          if (existing) {
            const movement = trackingBearing(existing.point, point);
            if (chauffeur.heading == null && movement.metres >= Math.max(12, chauffeur.accuracy || 0)) heading = movement.degrees;
            moveTrackingMarker(existing, point);
            if (heading !== existing.heading || tier !== existing.tier || existing.highlighted !== isHighlighted) {
              existing.marker.setIcon(liveVehicleIcon(maps, tier, heading, chauffeur, isHighlighted));
              existing.marker.setZIndex(isHighlighted ? 50 : 10);
            }
            if (movement.metres >= Math.max(12, chauffeur.accuracy || 0)) existing.point = point;
            existing.heading = heading;
            existing.tier = tier;
            existing.chauffeur = chauffeur;
            existing.highlighted = isHighlighted;
          } else {
            const marker = new maps.Marker({
              map,
              position: point,
              icon: liveVehicleIcon(maps, tier, heading, chauffeur, isHighlighted),
              title: [chauffeur.call_sign, chauffeur.name, chauffeur.customer_name].filter(Boolean).join(' · '),
              zIndex: isHighlighted ? 50 : 10
            });
            marker.addListener('click', () => focusVehicle(latest.find(row => row.id === chauffeur.id), { syncJob: true }));
            markers.set(chauffeur.id, {marker, point, target:point, heading, tier, chauffeur, highlighted:isHighlighted});
          }
          markers.get(chauffeur.id).marker.setOpacity(chauffeur.location_live ? 1 : .55);
          lookupStreet(chauffeur, point);
        }
        if (App.pendingLiveFocus && liveTrackingController) {
          const pending = App.pendingLiveFocus;
          const found = latest.find(row =>
            (pending.chauffeurId && String(row.id) === String(pending.chauffeurId)) ||
            (pending.bookingId && String(row.journey_id) === String(pending.bookingId))
          );
          if (found) {
            App.pendingLiveFocus = null;
            framed = true;
            focusVehicle(found, { syncJob: false });
          }
        }
        if (!framed && !bounds.isEmpty()) {
          framed = true;
          if (ids.size === 1) {
            map.setCenter(bounds.getCenter());
            map.setZoom(14);
          } else map.fitBounds(bounds, 45);
        }
        overview.hidden = ids.size === 0 && ![...routes.values()].some(route => route.path?.length);
        if (!dispatchMapsDenied) {
          const liveCount = latest.filter(row => row.location_live).length;
          status.textContent = liveCount + ' live' +
            (latest.length > liveCount ? ' · ' + (latest.length - liveCount) + ' awaiting GPS updates' : '');
          refreshRoutes(latest);
        }
      }
      const focused = document.activeElement?.dataset.chauffeur;
      list.replaceChildren(...latest.map(chauffeur => {
        const row = document.createElement('li');
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-secondary';
        button.disabled = chauffeur.updated_at == null || !map;
        button.dataset.chauffeur = chauffeur.id;
        const tier = ({mercedes_v_class:'V-Class',mercedes_s_class:'S-Class',range_rover_autobiography:'Range Rover'})[allocationVehicleClass(chauffeur.vehicle_class)] || 'Vehicle';
        const job = {ASSIGNED:'Allocated', ACCEPTED:'Accepted', EN_ROUTE:'En route', ARRIVED:'At pickup', ON_BOARD:'Passenger on board', NEXT_STOP:'Passenger on board', DROPPED_OFF:'Dropped off'};
        const isSel = String(App.highlightedChauffeurId || '') === String(chauffeur.id);
        button.textContent = [chauffeur.call_sign, chauffeur.name, tier, job[chauffeur.job_status] || 'No active job'].filter(Boolean).join(' · ');
        button.onclick = () => focusVehicle(chauffeur, { syncJob: true });
        if (isSel) {
          button.style.background = '#c9b894';
          button.style.color = '#121715';
          button.style.borderColor = '#e6c88a';
        } else if (routes.get(chauffeur.id)?.color) {
          button.style.borderColor = routes.get(chauffeur.id).color;
        }
        const heading = markers.get(chauffeur.id)?.heading;
        const direction = heading == null ? '' : ['N','NE','E','SE','S','SW','W','NW'][Math.round(heading / 45) % 8];
        row.append(button, ' ' + [
          chauffeur.journey_reference, chauffeur.customer_name,
          formatLiveEtaText(chauffeur),
          streets.get(chauffeur.id)?.road, direction && 'Heading ' + direction,
          chauffeur.updated_at == null ? 'Waiting for driver GPS' : (chauffeur.location_live ? 'Updated ' : 'Last seen ') + new Date(chauffeur.updated_at * 1000).toLocaleTimeString('en-GB')
        ].filter(Boolean).join(' · '));
        return row;
      }));
      if (focused) Array.from(list.querySelectorAll('button')).find(button => button.dataset.chauffeur === focused)?.focus();
    } catch {
      if (session.signal.aborted) return;
      status.textContent = 'Unable to refresh chauffeur locations. Retrying…';
    }
    await new Promise(resolve => setTimeout(resolve, 2000));
  }
}

// Re-anchor navigation to the visible viewport after iOS keyboard and toolbar changes.
{
  const nav = document.querySelector('.mobile-bar');
  const viewport = window.visualViewport;
  const layoutNavigation = () => {
    const height = nav?.offsetHeight || 0;
    if (!height) return;
    const bottom = viewport ? viewport.height + viewport.offsetTop : window.innerHeight;
    nav.style.setProperty('--ga-mobile-bar-height', height + 'px');
    nav.style.top = Math.max(0, bottom - height) + 'px';
    nav.style.bottom = 'auto';
  };
  if (nav) new ResizeObserver(layoutNavigation).observe(nav);
  viewport?.addEventListener('resize', layoutNavigation);
  viewport?.addEventListener('scroll', layoutNavigation);
  window.addEventListener('pageshow', layoutNavigation);
}
