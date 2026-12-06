'use strict';

const $ = id => document.getElementById(id);
const gbp = new Intl.NumberFormat('en-GB', { style: 'currency', currency: 'GBP' });
const money = pence => gbp.format((Number(pence) || 0) / 100);
const esc = s => String(s ?? '').replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));

function msg(text) {
  $('rep-message').textContent = text || '';
}

async function apiGet(path) {
  const res = await fetch(path, { cache: 'no-store' });
  const data = await res.json();
  if (!res.ok) throw Error(data.error || 'Unable to load reports.');
  return data;
}

async function apiPost(path, payload) {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
  const data = await res.json();
  if (!res.ok) throw Error(data.error || 'Action failed.');
  return data;
}

function showTab(name) {
  for (const t of ['financial', 'jobs', 'audit', 'users']) {
    $('tab-' + t).hidden = t !== name;
  }
  document.querySelectorAll('[data-tab]').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.tab === name));
  });
  $('btn-download-pdf').hidden = name !== 'financial';
  msg('');
  if (name === 'financial') loadFinancial();
  else if (name === 'jobs') loadJobs();
  else if (name === 'audit') loadAudit();
  else if (name === 'users') loadUsers();
}

function syncPeriodControls() {
  const p = $('rep-period').value;
  $('wrap-year').hidden = p === 'all';
  $('wrap-month').hidden = p !== 'month';
  $('wrap-quarter').hidden = p !== 'quarter';
  $('wrap-half').hidden = p !== 'half_year';
}

function financialParams() {
  const params = new URLSearchParams({ period: $('rep-period').value });
  if ($('rep-year').value) params.set('year', $('rep-year').value);
  if ($('rep-period').value === 'month') params.set('month', $('rep-month').value);
  if ($('rep-period').value === 'quarter') params.set('quarter', $('rep-quarter').value);
  if ($('rep-period').value === 'half_year') params.set('half', $('rep-half').value);
  return params;
}

async function loadFinancial() {
  try {
    const report = await apiGet('/api/dispatch/reports/financial?' + financialParams());
    const s = report.summary;
    const yearSel = $('rep-year');
    const curYear = yearSel.value || String(new Date().getFullYear());
    if (report.years?.length) {
      yearSel.replaceChildren(...report.years.map(y => new Option(String(y), String(y))));
      yearSel.value = report.years.map(String).includes(curYear) ? curYear : String(report.years[0]);
    }

    $('rep-kpis').innerHTML = [
      ['Period', esc(s.period_label)],
      ['Total Jobs', String(s.total_jobs)],
      ['Total Invoices', `${s.total_invoices} (${s.vat_invoices_count} VAT · ${s.non_vat_invoices_count} No VAT)`],
      ['Gross Billed', money(s.total_pence)],
      ['VAT Collected / Billed', money(s.vat_pence)],
      ['Total Paid', money(s.paid_pence)],
      ['Outstanding Balance', money(s.balance_pence)]
    ].map(([k, v]) => `<div class="rep-kpi"><span>${k}</span><strong>${v}</strong></div>`).join('');

    $('tbl-monthly').innerHTML = report.monthly.length
      ? report.monthly.map(m => `<tr>
          <td><strong>${esc(m.month)}</strong></td>
          <td class="rep-num">${m.jobs_count}</td>
          <td class="rep-num">${m.invoices_count}</td>
          <td class="rep-num">${money(m.vat_total_pence)}</td>
          <td class="rep-num">${money(m.non_vat_total_pence)}</td>
          <td class="rep-num"><strong>${money(m.total_pence)}</strong></td>
          <td class="rep-num">${money(m.paid_pence)}</td>
          <td class="rep-num">${money(m.balance_pence)}</td>
        </tr>`).join('')
      : '<tr><td colspan="8">No figures for this period.</td></tr>';

    $('tbl-clients').innerHTML = report.per_client.length
      ? report.per_client.map(c => `<tr>
          <td><strong>${esc(c.client_name)}</strong>${c.client_email ? `<br><small style="color:#52645a">${esc(c.client_email)}</small>` : ''}</td>
          <td class="rep-num"><strong>${c.jobs_count}</strong></td>
          <td class="rep-num">${c.invoices_count}</td>
          <td class="rep-num">${money(c.subtotal_pence)}</td>
          <td class="rep-num">${money(c.vat_pence)}</td>
          <td class="rep-num"><strong>${money(c.total_pence)}</strong></td>
          <td class="rep-num">${money(c.paid_pence)}</td>
          <td class="rep-num">${money(c.balance_pence)}</td>
        </tr>`).join('')
      : '<tr><td colspan="8">No client records for this period.</td></tr>';

    const statusBadge = inv => inv.paid
      ? '<span class="badge badge-paid">Paid</span>'
      : inv.delivery === 'sent'
        ? '<span class="badge badge-sent">Sent</span>'
        : `<span class="badge badge-draft">${esc(inv.delivery)}</span>`;

    $('head-vat-inv').textContent = `Invoices With VAT (${report.vat_invoices.length} · ${money(s.vat_total_pence)})`;
    $('tbl-vat-invoices').innerHTML = report.vat_invoices.length
      ? report.vat_invoices.map(inv => `<tr>
          <td><a href="/invoices.html?edit=${inv.id}"><strong>${esc(inv.number)}</strong></a></td>
          <td>${esc(inv.issued)}</td>
          <td>${esc(inv.client_name)}</td>
          <td>${statusBadge(inv)}</td>
          <td class="rep-num">${money(inv.subtotal_pence)}</td>
          <td class="rep-num">${money(inv.vat_pence)}</td>
          <td class="rep-num"><strong>${money(inv.total_pence)}</strong></td>
          <td class="rep-num">${money(inv.balance_pence)}</td>
        </tr>`).join('')
      : '<tr><td colspan="8">No VAT invoices in this period.</td></tr>';

    $('head-nonvat-inv').textContent = `Invoices Without VAT (${report.non_vat_invoices.length} · ${money(s.non_vat_total_pence)})`;
    $('tbl-nonvat-invoices').innerHTML = report.non_vat_invoices.length
      ? report.non_vat_invoices.map(inv => `<tr>
          <td><a href="/invoices.html?edit=${inv.id}"><strong>${esc(inv.number)}</strong></a></td>
          <td>${esc(inv.issued)}</td>
          <td>${esc(inv.client_name)}</td>
          <td>${statusBadge(inv)}</td>
          <td class="rep-num"><strong>${money(inv.total_pence)}</strong></td>
          <td class="rep-num">${money(inv.paid_pence)}</td>
          <td class="rep-num">${money(inv.balance_pence)}</td>
        </tr>`).join('')
      : '<tr><td colspan="7">No non-VAT invoices in this period.</td></tr>';
  } catch (err) {
    msg(err.message);
  }
}

let mapsLoader;
function ensureGoogleMaps(key) {
  if (window.google?.maps) return Promise.resolve(window.google.maps);
  if (!key) return Promise.reject(Error('Google Maps key unavailable.'));
  if (!mapsLoader) {
    mapsLoader = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(key)}&v=weekly`;
      s.async = true;
      s.onload = () => window.google?.maps ? resolve(window.google.maps) : reject(Error('Google Maps unavailable.'));
      s.onerror = () => reject(Error('Could not load Google Maps.'));
      document.head.append(s);
    });
  }
  return mapsLoader;
}

async function loadJobs() {
  try {
    const q = $('jobs-report-search').value.trim();
    const data = await apiGet('/api/dispatch/reports/jobs?' + new URLSearchParams({ q }));
    const tbody = $('tbl-jobs');
    if (!data.jobs.length) {
      tbody.innerHTML = '<tr><td colspan="8">No matching jobs found.</td></tr>';
      return;
    }
    tbody.innerHTML = data.jobs.map(j => `<tr class="clickable" data-job-id="${esc(j.id)}">
      <td><strong>${esc(j.confirmation_code)}</strong></td>
      <td>${esc(j.pickup_datetime)}</td>
      <td><strong>${esc(j.customer_name)}</strong>${j.corporate_company ? ` · <small>${esc(j.corporate_company)}</small>` : ''}<br><small style="color:#52645a">${esc(j.customer_email || '')}</small></td>
      <td>${esc(String(j.vehicle_class || '').replace(/_/g, ' '))}</td>
      <td>${esc([j.chauffeur_call_sign, j.chauffeur_name].filter(Boolean).join(' · ') || 'Unallocated')}</td>
      <td><span class="badge badge-draft">${esc(j.status)}</span></td>
      <td class="rep-num"><strong>${j.actions_count || 0}</strong></td>
      <td class="rep-num">£${Number(j.total_fare || 0).toFixed(2)}</td>
    </tr>`).join('');
    tbody.querySelectorAll('tr[data-job-id]').forEach(tr => {
      tr.onclick = () => openJobDetail(tr.dataset.jobId);
    });
  } catch (err) {
    msg(err.message);
  }
}

let activeJobDetail = null;

async function saveJobMapSnapshotPdf() {
  if (!activeJobDetail?.booking?.id) {
    msg('Select a job first to save its map snapshot PDF.');
    return;
  }
  const b = activeJobDetail.booking;
  const ref = String(b.confirmation_code || b.id || 'job').replace(/[^A-Za-z0-9_-]+/g, '-');
  const day = String(b.pickup_datetime || '').slice(0, 10).replace(/[^0-9-]+/g, '') || new Date().toISOString().slice(0, 10);
  const filename = `GA-Job-${ref}-${day}-GPS-Tracking-Log.pdf`;
  const pdfPath = '/api/dispatch/reports/job-snapshot-pdf?' + new URLSearchParams({ id: b.id });
  const btn = $('btn-save-map-snapshot');
  if (btn) { btn.disabled = true; btn.textContent = 'Creating PDF…'; }
  msg('Generating GPS tracking map snapshot PDF…');
  try {
    const macDownloader = window.webkit?.messageHandlers?.dispatchDownloads;
    if (macDownloader) {
      macDownloader.postMessage({
        url: new URL(pdfPath, window.location.origin).href,
        filename,
        folder: 'GA Chauffeur services jobs GPS tracking log'
      });
      msg(`Saving ${filename} into Downloads/GA Chauffeur services jobs GPS tracking log/…`);
      return;
    }
    const res = await fetch(pdfPath, { cache: 'no-store' });
    if (!res.ok) {
      let errText = 'Could not generate map snapshot PDF.';
      try { const j = await res.json(); if (j.error) errText = j.error; } catch (_) {}
      throw Error(errText);
    }
    const blob = await res.blob();
    const blobUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = blobUrl;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
    msg(`Downloaded ${filename} to your Downloads folder.`);
  } catch (err) {
    msg(err.message || 'Could not create map snapshot PDF.');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Save Map Snapshot PDF'; }
  }
}

window.onMacPdfSaved = function(savedPath) {
  msg(`✅ Map snapshot PDF saved automatically to: ${savedPath}`);
};

async function openJobDetail(bookingId) {
  try {
    const data = await apiGet('/api/dispatch/reports/job-detail?' + new URLSearchParams({ id: bookingId }));
    activeJobDetail = data;
    const b = data.booking;
    const card = $('job-detail-card');
    card.hidden = false;
    $('jd-title').textContent = `${b.confirmation_code} · ${b.customer_name}` + (b.corporate_company ? ` (${b.corporate_company})` : '');
    const stopsTxt = (data.stops || []).length ? ` (via ${(data.stops || []).join(' → ')})` : '';
    $('jd-sub').textContent = `${b.pickup_datetime} · ${b.pickup_address} → ${b.dropoff_address}${stopsTxt} · Chauffeur: ${[b.chauffeur_call_sign, b.chauffeur_name].filter(Boolean).join(' ') || 'Unallocated'}`;
    $('jd-actions-heading').textContent = `Actions Taken (${data.actions_count})`;

    $('jd-actions').innerHTML = data.actions.length
      ? data.actions.map((a, idx) => {
          const gps = (a.lat != null && a.lng != null)
            ? ` · GPS ${Number(a.lat).toFixed(5)}, ${Number(a.lng).toFixed(5)}`
              + (a.pickup_dist_mi != null ? ` (${Number(a.pickup_dist_mi).toFixed(2)} mi from pickup` : '')
              + (a.dropoff_dist_mi != null ? `, ${Number(a.dropoff_dist_mi).toFixed(2)} mi from drop-off)` : (a.pickup_dist_mi != null ? ')' : ''))
            : '';
          return `<div class="timeline-item"><strong>#${idx + 1} ${esc(a.action)}</strong> — ${esc(a.actor)}<div>${esc(a.details || '')}</div><small>${esc(a.timestamp)}${esc(gps)}</small></div>`;
        }).join('')
      : '<p>No actions logged for this booking yet.</p>';

    const msgs = [];
    for (const m of data.customer_messages || []) {
      msgs.push(`<div class="timeline-item"><strong>Customer Chat (${esc(m.sender || m.sender_role || '')})</strong><div>${esc(m.message)}</div><small>${esc(m.sent_at || m.created_at || '')}</small></div>`);
    }
    for (const m of data.driver_messages || []) {
      msgs.push(`<div class="timeline-item"><strong>Driver Chat (${esc(m.sender_name || m.sender_role)})</strong><div>${esc(m.message)}</div><small>${esc(m.created_at)}</small></div>`);
    }
    for (const c of data.confirmations || []) {
      const ev = c.opened_at ? `Opened (${c.open_count || 1}×)` : (c.delivered_at ? 'Delivered' : c.status);
      msgs.push(`<div class="timeline-item"><strong>Email (${esc(ev)})</strong> — ${esc(c.recipient)}<div>${esc(c.subject)}</div><small>${esc(c.sent_at)}</small></div>`);
    }
    $('jd-messages').innerHTML = msgs.length ? msgs.join('') : '<p>No messages or emails recorded for this job.</p>';

    card.scrollIntoView({ behavior: 'smooth', block: 'start' });

    const mapEl = $('job-audit-map');
    mapEl.innerHTML = '';
    const rt = data.route_tracking || {};
    const approach = rt.approach_leg || null;
    const journey = rt.journey_leg || null;
    const pickupWait = rt.pickup_wait || null;
    const gpsActions = data.actions.filter(a => a.lat != null && a.lng != null);

    // Render color-coded route legend
    const legendParts = [];
    if (approach) {
      legendParts.push(`<span><span class="legend-swatch" style="background:#d97706;"></span><strong>Leg 1 (Approach):</strong> S (Departure) → A (Pickup)</span>`);
    }
    if (journey) {
      legendParts.push(`<span><span class="legend-swatch" style="background:#2563eb;"></span><strong>Leg 2 (Passenger Journey):</strong> A (Pickup) → B (Drop-off)</span>`);
    }
    legendParts.push(`<span><strong>Pins:</strong> S = Departure · A = Pickup · B = Drop-off</span>`);
    if ($('jd-map-legend')) $('jd-map-legend').innerHTML = legendParts.join('');

    $('jd-map-note').textContent = rt.has_live_breadcrumbs
      ? `Showing exact live chauffeur GPS track (${rt.breadcrumbs_count} GPS points) for both approach and passenger journey.`
      : (approach || journey)
        ? `Showing real driving road route computed through recorded chauffeur GPS pins (${gpsActions.length} pins). Live trips also record continuous 4-second GPS breadcrumbs.`
        : 'Showing A (Pickup) and B (Drop-off).';

    // Render Leg-by-Leg Tracking Summary Cards (visible directly on screen & screenshots)
    const legCards = [];
    if (approach) {
      const win = approach.started_hhmm && approach.ended_hhmm ? `${approach.started_hhmm} → ${approach.ended_hhmm}` : '';
      legCards.push(`<div class="leg-card leg-approach">
        <div class="leg-title">Leg 1 · Approach to Pickup (S → A)</div>
        <div class="leg-metric">${esc(approach.duration_label || '—')} · ${Number(approach.distance_miles || 0).toFixed(1)} mi</div>
        <div class="leg-sub">${win ? `<strong>${esc(win)}</strong> · ` : ''}${esc(approach.road_summary || '')}<br>From: ${esc(approach.from_label || '')}<br>To: ${esc(approach.to_label || '')}</div>
      </div>`);
    }
    if (pickupWait) {
      legCards.push(`<div class="leg-card leg-wait">
        <div class="leg-title">Pickup Waiting Time (At A)</div>
        <div class="leg-metric">${esc(pickupWait.duration_label || '—')}</div>
        <div class="leg-sub"><strong>${esc(pickupWait.started_hhmm || '')} → ${esc(pickupWait.ended_hhmm || '')}</strong><br>Arrived at pickup → Passenger on board</div>
      </div>`);
    }
    if (journey) {
      const win = journey.started_hhmm && journey.ended_hhmm ? `${journey.started_hhmm} → ${journey.ended_hhmm}` : '';
      legCards.push(`<div class="leg-card leg-journey">
        <div class="leg-title">Leg 2 · Passenger Journey (A → B)</div>
        <div class="leg-metric">${esc(journey.duration_label || '—')} · ${Number(journey.distance_miles || 0).toFixed(1)} mi</div>
        <div class="leg-sub">${win ? `<strong>${esc(win)}</strong> · ` : ''}${esc(journey.road_summary || '')}<br>From: ${esc(journey.from_label || '')}<br>To: ${esc(journey.to_label || '')}</div>
      </div>`);
    }
    if (approach || journey) {
      legCards.push(`<div class="leg-card leg-total">
        <div class="leg-title">Total Active Chauffeur Trip</div>
        <div class="leg-metric">${esc(rt.total_duration_label || '—')} · ${Number(rt.total_distance_miles || 0).toFixed(1)} mi</div>
        <div class="leg-sub">GPS Action Pins: ${gpsActions.length} · Live Breadcrumbs: ${rt.breadcrumbs_count || 0}</div>
      </div>`);
    }
    if ($('jd-leg-summary')) $('jd-leg-summary').innerHTML = legCards.join('');

    try {
      const maps = await ensureGoogleMaps(data.maps_key);
      const map = new maps.Map(mapEl, { center: { lat: 51.5074, lng: -0.1278 }, zoom: 11, mapTypeControl: false, streetViewControl: false });
      const bounds = new maps.LatLngBounds();

      const amberArrow = { path: maps.SymbolPath.FORWARD_CLOSED_ARROW, scale: 2.5, strokeColor: '#ffffff', fillColor: '#d97706', fillOpacity: 1 };
      const blueArrow = { path: maps.SymbolPath.FORWARD_CLOSED_ARROW, scale: 2.7, strokeColor: '#ffffff', fillColor: '#2563eb', fillOpacity: 1 };

      const keyPins = [];
      const nearExistingPin = (pt, miles = 0.25) => keyPins.some(kp => {
        const dLat = (pt.lat - kp.lat) * 69.0;
        const dLng = (pt.lng - kp.lng) * 69.0 * Math.cos((pt.lat * Math.PI) / 180);
        return Math.hypot(dLat, dLng) <= miles;
      });

      // Draw Leg 1 (Approach to Pickup) real road polyline
      if (approach?.path?.length >= 2) {
        const path1 = approach.path.map(p => ({ lat: Number(p.lat), lng: Number(p.lng) }));
        path1.forEach(pt => bounds.extend(pt));
        new maps.Polyline({
          map,
          path: path1,
          strokeColor: '#d97706',
          strokeOpacity: 0.92,
          strokeWeight: 5,
          icons: [{ icon: amberArrow, offset: '24px', repeat: '95px' }],
          zIndex: 18
        });
        if (approach.start_point) {
          const sp = { lat: Number(approach.start_point.lat), lng: Number(approach.start_point.lng) };
          keyPins.push(sp);
          bounds.extend(sp);
          const sm = new maps.Marker({
            map, position: sp,
            label: { text: 'S', color: '#fff', fontWeight: '700' },
            title: `Chauffeur Departure (${approach.started_hhmm || ''}): ${approach.from_label || ''}`,
            icon: { path: maps.SymbolPath.CIRCLE, scale: 11, fillColor: '#d97706', fillOpacity: 1, strokeColor: '#fff', strokeWeight: 2 },
            zIndex: 32
          });
          const siw = new maps.InfoWindow({ content: `<strong>Chauffeur Departure (S)</strong><br>${esc(approach.started_hhmm || '')} · ${esc(approach.from_label || '')}<br>Approach: ${esc(approach.duration_label || '')} · ${Number(approach.distance_miles || 0).toFixed(1)} mi` });
          sm.addListener('click', () => siw.open({ map, anchor: sm }));
        }
      }

      // Draw Leg 2 (Passenger Journey A -> B) real road polyline
      if (journey?.path?.length >= 2) {
        const path2 = journey.path.map(p => ({ lat: Number(p.lat), lng: Number(p.lng) }));
        path2.forEach(pt => bounds.extend(pt));
        new maps.Polyline({
          map,
          path: path2,
          strokeColor: '#2563eb',
          strokeOpacity: 0.95,
          strokeWeight: 5.5,
          icons: [{ icon: blueArrow, offset: '24px', repeat: '90px' }],
          zIndex: 22
        });
      }

      const ptA = (b.pickup_lat != null && b.pickup_lng != null)
        ? { lat: Number(b.pickup_lat), lng: Number(b.pickup_lng) }
        : (journey?.start_point ? { lat: Number(journey.start_point.lat), lng: Number(journey.start_point.lng) }
          : (approach?.end_point ? { lat: Number(approach.end_point.lat), lng: Number(approach.end_point.lng) } : null));
      if (ptA) {
        keyPins.push(ptA);
        bounds.extend(ptA);
        const mA = new maps.Marker({ map, position: ptA, label: { text: 'A', color: '#fff', fontWeight: '700' }, title: 'Pickup: ' + b.pickup_address,
          icon: { path: maps.SymbolPath.CIRCLE, scale: 12, fillColor: '#15803d', fillOpacity: 1, strokeColor: '#fff', strokeWeight: 2 }, zIndex: 35 });
        const iwA = new maps.InfoWindow({ content: `<strong>Pickup (A)</strong><br>${esc(b.pickup_address)}` + (pickupWait ? `<br>Wait at pickup: ${esc(pickupWait.duration_label)} (${esc(pickupWait.started_hhmm)} → ${esc(pickupWait.ended_hhmm)})` : '') });
        mA.addListener('click', () => iwA.open({ map, anchor: mA }));
      }
      const ptB = (b.dropoff_lat != null && b.dropoff_lng != null)
        ? { lat: Number(b.dropoff_lat), lng: Number(b.dropoff_lng) }
        : (journey?.end_point ? { lat: Number(journey.end_point.lat), lng: Number(journey.end_point.lng) } : null);
      if (ptB) {
        keyPins.push(ptB);
        bounds.extend(ptB);
        const mB = new maps.Marker({ map, position: ptB, label: { text: 'B', color: '#fff', fontWeight: '700' }, title: 'Drop-off: ' + b.dropoff_address,
          icon: { path: maps.SymbolPath.CIRCLE, scale: 12, fillColor: '#1d4ed8', fillOpacity: 1, strokeColor: '#fff', strokeWeight: 2 }, zIndex: 35 });
        const iwB = new maps.InfoWindow({ content: `<strong>Drop-off (B)</strong><br>${esc(b.dropoff_address)}` + (journey ? `<br>Journey A→B: ${esc(journey.duration_label)} · ${Number(journey.distance_miles || 0).toFixed(1)} mi` : '') });
        mB.addListener('click', () => iwB.open({ map, anchor: mB }));
      }
      // Only show extra GPS pins when recorded away from S, A, and B (e.g. extra stop / alternate drop-off)
      let extraPinIdx = 0;
      gpsActions.forEach(a => {
        const pt = { lat: Number(a.lat), lng: Number(a.lng) };
        if (nearExistingPin(pt, 0.25)) return;
        keyPins.push(pt);
        extraPinIdx += 1;
        bounds.extend(pt);
        const info = `${a.action} at ${a.timestamp}` + (a.pickup_dist_mi != null ? ` · ${Number(a.pickup_dist_mi).toFixed(2)} mi from pickup` : '') + (a.dropoff_dist_mi != null ? ` · ${Number(a.dropoff_dist_mi).toFixed(2)} mi from drop-off` : '');
        const m = new maps.Marker({ map, position: pt, label: { text: String(extraPinIdx), color: '#17211c', fontWeight: '700' }, title: info,
          icon: { path: maps.SymbolPath.CIRCLE, scale: 9, fillColor: '#e8d6ad', fillOpacity: 1, strokeColor: '#17211c', strokeWeight: 2 }, zIndex: 26 });
        const iw = new maps.InfoWindow({ content: `<strong>${esc(a.action)}</strong><br>${esc(a.timestamp)}<br>${esc(a.details || '')}` });
        m.addListener('click', () => iw.open({ map, anchor: m }));
      });

      if (!bounds.isEmpty()) map.fitBounds(bounds, 50);
    } catch (e) {
      mapEl.innerHTML = `<p style="color:#fff;padding:18px;">Map preview unavailable (${esc(e.message)}).</p>`;
    }
  } catch (err) {
    msg(err.message);
  }
}

async function loadAudit() {
  try {
    const params = new URLSearchParams();
    if ($('audit-user-filter').value) params.set('username', $('audit-user-filter').value);
    if ($('audit-search').value.trim()) params.set('q', $('audit-search').value.trim());
    const data = await apiGet('/api/dispatch/audit-logs?' + params);
    const sel = $('audit-user-filter');
    const prev = sel.value;
    sel.replaceChildren(new Option('All users (including deleted)', ''), ...(data.actors || []).map(a =>
      new Option(`${a.display_name} (${a.username})${a.deleted ? ' [Deleted]' : ''}`, a.username)
    ));
    sel.value = prev;

    $('tbl-audit').innerHTML = data.logs.length
      ? data.logs.map(l => `<tr>
          <td style="white-space:nowrap">${esc(l.created_at)}</td>
          <td><strong>${esc(l.display_name)}</strong> <small>(${esc(l.username)})</small>${l.user_deleted ? ' <span class="badge badge-del">Deleted</span>' : ''}</td>
          <td><code>${esc(l.action)}</code></td>
          <td>${esc(l.target_ref || l.target_type || '-')}</td>
          <td>${esc(l.details)}</td>
        </tr>`).join('')
      : '<tr><td colspan="5">No user activity recorded yet.</td></tr>';
  } catch (err) {
    msg(err.message);
  }
}

async function loadUsers() {
  try {
    const data = await apiGet('/api/dispatch/users');
    $('tbl-users').innerHTML = data.users.map(u => {
      const deleted = Boolean(u.deleted_at) || !u.active;
      const roleBadge = u.role === 'admin' ? '<span class="badge badge-admin">Admin</span>' : '<span class="badge badge-staff">Staff</span>';
      const statusBadge = deleted ? '<span class="badge badge-del">Deleted</span>' : '<span class="badge badge-paid">Active</span>';
      const action = u.builtin
        ? '<small style="color:#52645a">Primary Admin</small>'
        : deleted
          ? `<button type="button" class="secondary" onclick="viewUserAudit('${esc(u.username)}')">View activity</button>`
          : `<button type="button" class="secondary" onclick="viewUserAudit('${esc(u.username)}')">Activity</button>
             <button type="button" class="danger-btn" onclick="deleteUser(${u.id}, '${esc(u.username)}')">Delete user</button>`;
      return `<tr>
        <td><strong>${esc(u.display_name)}</strong></td>
        <td><code>${esc(u.username)}</code></td>
        <td>${roleBadge}</td>
        <td>${statusBadge}</td>
        <td>${esc(u.created_at || 'Built-in')}</td>
        <td style="display:flex;gap:6px;flex-wrap:wrap;">${action}</td>
      </tr>`;
    }).join('');
  } catch (err) {
    msg(err.message);
  }
}

window.viewUserAudit = username => {
  showTab('audit');
  setTimeout(() => {
    $('audit-user-filter').value = username;
    loadAudit();
  }, 150);
};

window.deleteUser = async (id, username) => {
  if (!confirm(`Delete user "${username}"? They will be signed out immediately, while all of their activity & message logs stay preserved.`)) return;
  try {
    await apiPost('/api/dispatch/users/delete', { id });
    msg(`User "${username}" deleted. Their full activity history remains available under User Activity Log.`);
    loadUsers();
  } catch (err) {
    msg(err.message);
  }
};

document.addEventListener('DOMContentLoaded', () => {
  const now = new Date();
  $('rep-month').value = String(now.getMonth() + 1);
  $('rep-quarter').value = String(Math.floor(now.getMonth() / 3) + 1);
  $('rep-half').value = now.getMonth() < 6 ? '1' : '2';
  syncPeriodControls();

  document.querySelectorAll('[data-tab]').forEach(btn => {
    btn.onclick = () => showTab(btn.dataset.tab);
  });
  $('rep-period').onchange = () => { syncPeriodControls(); loadFinancial(); };
  $('rep-year').onchange = loadFinancial;
  $('rep-month').onchange = loadFinancial;
  $('rep-quarter').onchange = loadFinancial;
  $('rep-half').onchange = loadFinancial;
  $('btn-refresh-report').onclick = loadFinancial;
  $('btn-download-pdf').onclick = () => {
    window.location.href = '/api/dispatch/reports/pdf?' + financialParams();
  };
  $('btn-search-jobs').onclick = loadJobs;
  $('jobs-report-search').addEventListener('keydown', e => { if (e.key === 'Enter') loadJobs(); });
  $('btn-close-job-detail').onclick = () => { $('job-detail-card').hidden = true; };
  $('btn-save-map-snapshot').onclick = saveJobMapSnapshotPdf;
  $('btn-refresh-audit').onclick = loadAudit;
  $('audit-user-filter').onchange = loadAudit;
  $('audit-search').addEventListener('keydown', e => { if (e.key === 'Enter') loadAudit(); });

  $('user-create-form').onsubmit = async e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.currentTarget));
    try {
      await apiPost('/api/dispatch/users/save', data);
      e.currentTarget.reset();
      msg(`User "${data.username}" saved.`);
      loadUsers();
    } catch (err) {
      msg(err.message);
    }
  };

  const tabParam = new URLSearchParams(location.search).get('tab');
  showTab(['financial', 'jobs', 'audit', 'users'].includes(tabParam) ? tabParam : 'financial');
});
