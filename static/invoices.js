'use strict';

const $ = id => document.getElementById(id);
const form = $('invoice-form');
const state = {invoices: [], invoice_clients: [], invoice_items: [], corporate_accounts: [], invFilter: 'open'};
const currency = new Intl.NumberFormat('en-GB', {style:'currency', currency:'GBP'});
const money = pence => currency.format((Number(pence) || 0) / 100);
const code = id => 'GA-INV-' + String(id).padStart(5, '0');
const statuses = {draft:'Draft', review:'Review charges', queued:'Ready to send', sending:'Check delivery', sent:'Sent', failed:'Email failed'};
const statusOf = invoice => {
  if (invoice.paid) return 'Paid';
  if (invoice.delivery === 'sent') {
    if (invoice.email_opened_at || invoice.email_delivery_status === 'OPENED') {
      const cnt = Number(invoice.email_open_count || 1);
      return cnt > 1 ? `Opened (${cnt}×)` : 'Opened';
    }
    if (invoice.email_delivered_at || invoice.email_delivery_status === 'DELIVERED') {
      return 'Delivered';
    }
  }
  return statuses[invoice.delivery] || invoice.delivery || 'Draft';
};
const yearOfInvoice = invoice => {
  const src = invoice.paid_at || invoice.issued || invoice.due || invoice.created_at || '';
  const m = String(src).match(/(\d{4})/);
  return m ? m[1] : String(new Date().getFullYear());
};

function notice(message) {
  $('message').textContent = message;
}

async function api(operation, data) {
  const response = await fetch('/api/dispatch/invoices' + (operation ? '/' + operation : ''), data && {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  });
  const responseData = await response.json();
  if (!response.ok) throw Error(responseData.error || 'Invoicing is unavailable.');
  return responseData;
}

function show(view) {
  for (const name of ['invoices','clients','items','editor','settings','invoice-preview']) $(name).hidden = view !== name;
  document.querySelectorAll('nav [data-view]').forEach(button =>
    button.setAttribute('aria-pressed', String(button.dataset.view === view)));
  notice('');
}

function button(text, action) {
  const control = document.createElement('button');
  control.type = 'button';
  control.className = 'secondary';
  control.textContent = text;
  control.onclick = async () => {
    control.disabled = true;
    try { await action(); } catch (error) { notice(error.message); }
    finally { control.disabled = false; }
  };
  return control;
}

function entry(title, summary, actions) {
  const row = document.createElement('article');
  const details = document.createElement('div');
  const name = document.createElement('strong');
  const description = document.createElement('p');
  const controls = document.createElement('div');
  name.textContent = title;
  description.textContent = summary;
  controls.className = 'actions';
  details.append(name, description);
  controls.append(...actions);
  row.append(details, controls);
  return row;
}

function invoiceSendIssue(invoice) {
  if (invoice.archived_at) return 'Restore this invoice before emailing it.';
  if (invoice.delivery === 'review') return 'Edit and save the final charges before sending.';
  if (invoice.delivery === 'sending') return 'Check the previous email delivery before trying again.';
  if (invoice.booking_id && invoice.booking_status !== 'COMPLETED') return 'Complete the booking before sending its invoice.';
  if (!invoice.client_email) return 'Add the client’s billing email before sending.';
  return '';
}

async function changeInvoiceArchive(invoice) {
  const restoring = Boolean(invoice.archived_at);
  if (!restoring && !confirm('Move ' + code(invoice.id) + ' to Deleted invoices? (You can retrieve/reinstate it anytime.)')) return;
  await api(restoring ? 'restore' : 'delete', {id:invoice.id});
  await load();
  show('invoices');
  notice(restoring ? code(invoice.id) + ' reinstated to active invoices.' : code(invoice.id) + ' moved to Deleted. Search for it or open the Deleted tab anytime to retrieve it.');
}

async function markInvoicePaidFull(invoice) {
  if (!invoice || invoice.archived_at || !(invoice.balance_pence > 0)) return;
  if (!confirm('Mark ' + code(invoice.id) + ' as PAID IN FULL (' + money(invoice.balance_pence) + ')?')) return;
  await api('mark-paid', {id: invoice.id, memo: 'Paid in full'});
  await load();
  const updated = state.invoices.find(row => row.id === invoice.id);
  if (updated && !$('invoice-preview').hidden) previewInvoice(updated);
  notice(code(invoice.id) + ' marked as Paid in full.');
}

function openPayment(invoice) {
  fill($('payment-form'), {id:invoice.id});
  $('payment-balance').textContent = 'Outstanding balance ' + money(invoice.balance_pence);
  $('payment-form').elements.amount.max = (invoice.balance_pence / 100).toFixed(2);
  $('payment-dialog').showModal();
}

function defaultEmailSignature() {
  const saved = String((state.payment_details && state.payment_details.email_signature) || '').trim();
  return saved || 'Best regards,\nGeorge\nGA Chauffeur Services';
}

function extractSignatureFromBody(bodyText) {
  const blocks = String(bodyText || '').trim().split(/\r?\n\s*\r?\n/).filter(Boolean);
  return blocks.length > 1 ? blocks[blocks.length - 1].trim() : '';
}

function sendInvoice(invoice) {
  const issue = invoiceSendIssue(invoice);
  if (issue) throw Error(issue);
  const resend = invoice.delivery === 'sent';
  const dlg = $('send-email-dialog');
  const sform = $('send-email-form');
  if (!dlg || !sform) return;
  const invCode = code(invoice.id);
  const recipientName = (invoice.client_name || 'Customer').trim();
  const sig = defaultEmailSignature();
  sform.reset();
  sform.elements.id.value = String(invoice.id);
  sform.elements.resend.value = resend ? '1' : '';
  sform.elements.email_subject.value = 'GA Chauffeurs invoice ' + invCode + (resend ? ' (Resent)' : '');
  sform.elements.email_body.value = `Dear ${recipientName},\n\nPlease find attached your invoice for chauffeur services.\n\n${sig}`;
  $('send-email-title').textContent = (resend ? 'Resend ' : 'Email ') + invCode;
  $('send-email-to').textContent = 'To: ' + invoice.client_email;
  dlg.showModal();
  sform.elements.email_body.focus();
}

let invUndoTimer = null;
function showInvoiceUndoBar(q) {
  let bar = document.getElementById('inv-email-undo-bar');
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'inv-email-undo-bar';
    bar.style.cssText = 'position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:9999;max-width:620px;width:calc(100% - 28px);background:#17211c;color:#fff;border:2px solid #c9b894;border-radius:10px;padding:12px 16px;box-shadow:0 12px 32px rgba(0,0,0,.45);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:13px;';
    document.body.append(bar);
  }
  const render = () => {
    const rem = Math.max(0, Math.ceil((q.send_after || 0) - Date.now() / 1000));
    if (rem <= 0) {
      clearInterval(invUndoTimer);
      bar.remove();
      load().catch(() => {});
      return;
    }
    bar.innerHTML = `<span>⏳ Sending invoice <strong>${q.reference || ''}</strong> to <strong>${q.recipient || ''}</strong> in <strong style="color:#e8d6ad;">${rem}s</strong>…</span>
      <span style="display:flex;gap:8px;">
        <button type="button" id="inv-btn-retrieve" style="background:#dc2626;color:#fff;border:1px solid #ef4444;border-radius:6px;padding:6px 12px;font-weight:700;cursor:pointer;">↩️ Retrieve Email</button>
        <button type="button" id="inv-btn-sendnow" style="background:#334155;color:#fff;border:1px solid #64748b;border-radius:6px;padding:6px 10px;cursor:pointer;">Send Now</button>
      </span>`;
    bar.querySelector('#inv-btn-retrieve').onclick = async () => {
      const r = await fetch('/api/emails/retrieve', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:q.queue_id}) });
      const d = await r.json();
      clearInterval(invUndoTimer);
      bar.remove();
      notice(r.ok ? (d.message || 'Invoice email retrieved before sending!') : (d.error || 'Could not retrieve email.'));
      load().catch(() => {});
    };
    bar.querySelector('#inv-btn-sendnow').onclick = async () => {
      await fetch('/api/emails/send-now', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id:q.queue_id}) });
      clearInterval(invUndoTimer);
      bar.remove();
      notice('Invoice emailed now.');
      load().catch(() => {});
    };
  };
  clearInterval(invUndoTimer);
  render();
  invUndoTimer = setInterval(render, 1000);
}

function previewInvoice(invoice) {
  show('invoice-preview');
  $('preview-title').textContent = code(invoice.id) + ' · ' + invoice.client_name + (invoice.archived_at ? ' (Deleted)' : '');
  const pdf = '/api/dispatch/invoices/' + invoice.id + '/pdf';
  const printUrl = '/api/dispatch/invoices/' + invoice.id + '/print';
  $('preview-pdf').src = pdf + '?v=' + Date.now();
  $('invoice-card-payment-note').hidden = Boolean(invoice.archived_at || invoice.delivery === 'sent' || !invoice.balance_pence);

  const backInv = button('← Back to Invoices', () => show('invoices'));
  const backDisp = document.createElement('a');
  backDisp.href = '/';
  backDisp.className = 'secondary';
  backDisp.textContent = '← Back to Dispatch';
  backDisp.style.cssText = 'display:inline-flex;align-items:center;padding:8px 12px;border-radius:8px;text-decoration:none;border:1px solid #c6cfc3;color:#17211c;font-weight:600;background:#fff;';

  const dlPdf = document.createElement('a');
  dlPdf.href = pdf + '?download=1';
  dlPdf.download = code(invoice.id) + '.pdf';
  dlPdf.textContent = 'Download PDF';
  dlPdf.style.cssText = 'display:inline-flex;align-items:center;padding:8px 12px;border-radius:8px;text-decoration:none;background:#17211c;color:#fff;font-weight:600;';

  const htmlView = document.createElement('a');
  htmlView.href = printUrl;
  htmlView.textContent = 'Printable View';
  htmlView.style.cssText = 'display:inline-flex;align-items:center;padding:8px 12px;border-radius:8px;text-decoration:none;border:1px solid #c6cfc3;color:#17211c;font-weight:600;background:#fff;';

  const controls = [backInv, backDisp, dlPdf, htmlView];
  if (!invoice.archived_at && invoice.delivery !== 'sending') controls.push(button(invoice.delivery === 'sent' ? 'Revise invoice' : 'Edit invoice', () => editInvoice(invoice)));
  controls.push(button('Duplicate invoice', () => duplicateInvoice(invoice)));
  if (!invoice.archived_at && invoice.balance_pence > 0) {
    const paidBtn = button('✓ Paid in full', () => markInvoicePaidFull(invoice));
    paidBtn.style.cssText = 'background:#15803d;color:#fff;border-color:#15803d;font-weight:700;';
    controls.push(paidBtn);
    controls.push(button('Partial / Deduction', () => openPayment(invoice)));
  }
  if (invoice.checkout_session) controls.push(button('Refresh card status', async () => {
    await api('sync-payment', {id:invoice.id});
    await load();
    previewInvoice(state.invoices.find(row => row.id === invoice.id));
  }));
  $('preview-actions').replaceChildren(...controls);
  const send = button(invoice.delivery === 'sent' ? 'Email another copy' : 'Email invoice to client', () => sendInvoice(invoice));
  send.classList.remove('secondary');
  const archiveBtn = button(invoice.archived_at ? '↩ Retrieve / Reinstate' : 'Delete invoice', () => changeInvoiceArchive(invoice));
  if (invoice.archived_at) archiveBtn.style.cssText = 'background:#15803d;color:#fff;border-color:#15803d;font-weight:700;';
  $('preview-footer').replaceChildren(
    button('← Back to Invoices', () => show('invoices')),
    archiveBtn,
    ...(!invoice.archived_at ? [send] : [])
  );
}

function renderInvoiceKpis() {
  const host = $('invoice-kpis');
  if (!host) return;
  const active = state.invoices.filter(inv => !inv.archived_at);
  const unpaid = active.filter(inv => !inv.paid);
  const paidAll = active.filter(inv => Boolean(inv.paid));
  const currentYear = String((state.today || '').slice(0, 4) || new Date().getFullYear());
  const paidThisYear = paidAll.filter(inv => yearOfInvoice(inv) === currentYear);
  const outstandingPence = unpaid.reduce((s, inv) => s + (Number(inv.balance_pence) || 0), 0);
  const paidYearPence = paidThisYear.reduce((s, inv) => s + (Number(inv.total_pence) || 0), 0);
  const paidAllPence = paidAll.reduce((s, inv) => s + (Number(inv.total_pence) || 0), 0);
  const cards = [
    {cls:'kpi-due', label:'Outstanding Balance', val:money(outstandingPence), sub:`${unpaid.length} open / unpaid`},
    {cls:'kpi-paid', label:`Paid in ${currentYear}`, val:money(paidYearPence), sub:`${paidThisYear.length} completed invoice${paidThisYear.length === 1 ? '' : 's'}`},
    {cls:'kpi-paid', label:'Completed & Paid (All Years)', val:money(paidAllPence), sub:`${paidAll.length} paid total`},
    {cls:'', label:'Total Active Invoices', val:String(active.length), sub:`${active.filter(i => Number(i.vat_pence) > 0).length} VAT · ${active.filter(i => !(Number(i.vat_pence) > 0)).length} Non-VAT`}
  ];
  host.replaceChildren(...cards.map(c => {
    const el = document.createElement('div');
    el.className = 'inv-kpi' + (c.cls ? ' ' + c.cls : '');
    const l = document.createElement('div'); l.className = 'inv-kpi-label'; l.textContent = c.label;
    const v = document.createElement('div'); v.className = 'inv-kpi-value'; v.textContent = c.val;
    const s = document.createElement('div'); s.className = 'inv-kpi-sub'; s.textContent = c.sub;
    el.append(l, v, s);
    return el;
  }));
}

function buildInvoiceCard(invoice) {
  const row = document.createElement('article');
  const main = document.createElement('div');
  main.className = 'inv-row-main';
  const head = document.createElement('div');
  head.className = 'inv-row-head';

  const codeEl = document.createElement('span');
  codeEl.className = 'inv-code';
  codeEl.textContent = code(invoice.id);

  const clientEl = document.createElement('span');
  clientEl.className = 'inv-client';
  clientEl.textContent = invoice.client_name || 'Unnamed Client';

  const statusBadge = document.createElement('span');
  const stClass = invoice.paid ? 'paid' : (invoice.delivery || 'draft');
  statusBadge.className = 'inv-badge ' + stClass;
  statusBadge.textContent = statusOf(invoice);

  const hasVat = Number(invoice.vat_pence) > 0 || Number(invoice.vat_percent) > 0;
  const vatBadge = document.createElement('span');
  vatBadge.className = 'inv-badge ' + (hasVat ? 'vat' : 'draft');
  vatBadge.textContent = hasVat ? `VAT ${Number(invoice.vat_percent || 20)}%` : 'No VAT';

  head.append(codeEl, clientEl, statusBadge, vatBadge);
  if (invoice.archived_at) {
    const delBadge = document.createElement('span');
    delBadge.className = 'inv-badge failed';
    delBadge.textContent = 'Deleted';
    head.append(delBadge);
  }

  const journeyStatus = invoice.booking_id && invoice.booking_status !== 'COMPLETED' ? 'Awaiting journey completion' : '';
  const meta = document.createElement('p');
  meta.textContent = [
    invoice.issued ? ('Issued ' + invoice.issued) : '',
    invoice.due ? ('Due ' + invoice.due) : '',
    invoice.booking_reference ? ('Ref ' + invoice.booking_reference) : '',
    journeyStatus
  ].filter(Boolean).join(' · ');
  main.append(head, meta);

  const amounts = document.createElement('div');
  amounts.className = 'inv-amounts';
  const totalEl = document.createElement('div');
  totalEl.className = 'inv-total-amt';
  totalEl.textContent = money(invoice.total_pence);
  const balEl = document.createElement('div');
  const isOverdue = !invoice.paid && invoice.due && state.today && invoice.due < state.today;
  balEl.className = 'inv-bal-amt' + (invoice.paid ? ' paid' : isOverdue ? ' overdue' : '');
  balEl.textContent = invoice.paid ? 'Paid in full' : ('Balance ' + money(invoice.balance_pence));
  amounts.append(totalEl, balEl);

  const controls = document.createElement('div');
  controls.className = 'inv-row-actions';
  const viewBtn = button('View PDF', () => previewInvoice(invoice));
  viewBtn.classList.add('primary-sm');
  controls.append(viewBtn);
  if (!invoice.archived_at && invoice.delivery !== 'sending') controls.append(button(invoice.delivery === 'sent' ? 'Revise' : 'Edit', () => editInvoice(invoice)));
  controls.append(button('Duplicate', () => duplicateInvoice(invoice)));
  if (!invoice.archived_at && !invoiceSendIssue(invoice)) controls.append(button(invoice.delivery === 'sent' ? 'Resend' : 'Email', () => sendInvoice(invoice)));
  if (!invoice.archived_at && invoice.balance_pence > 0) {
    const paidBtn = button('✓ Paid', () => markInvoicePaidFull(invoice));
    paidBtn.style.cssText = 'background:#15803d;color:#fff;border-color:#15803d;font-weight:700;';
    controls.append(paidBtn);
    controls.append(button('Partial / Deduct', () => openPayment(invoice)));
  }
  const archBtn = button(invoice.archived_at ? '↩ Retrieve' : 'Delete', () => changeInvoiceArchive(invoice));
  if (invoice.archived_at) archBtn.style.cssText = 'background:#15803d;color:#fff;border-color:#15803d;font-weight:700;';
  controls.append(archBtn);

  row.append(main, amounts, controls);
  return row;
}

function renderInvoices() {
  renderInvoiceKpis();
  const search = $('search').value.toLowerCase().trim();
  const delCount = state.invoices.filter(i => Boolean(i.archived_at)).length;
  const delTab = $('tab-deleted-invoices');
  if (delTab) delTab.textContent = delCount ? `Deleted (${delCount})` : 'Deleted';
  const deleted = state.invFilter === 'deleted' || $('show-deleted-invoices').checked;
  const yearSelect = $('paid-year-filter');
  const filterMode = deleted ? 'deleted' : (state.invFilter || 'open');

  document.querySelectorAll('[data-inv-filter]').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.invFilter === filterMode));
  });

  const matching = state.invoices.filter(invoice => {
    const isDeleted = Boolean(invoice.archived_at);
    const matchesQuery = [code(invoice.id), invoice.client_name, invoice.booking_reference, statusOf(invoice), yearOfInvoice(invoice), isDeleted ? 'deleted' : '']
      .join(' ').toLowerCase().includes(search);
    if (!matchesQuery) return false;
    if (filterMode === 'deleted') return isDeleted;
    // When searching, also surface matching deleted invoices so they can be retrieved/reinstated immediately!
    if (search && isDeleted) return true;
    if (isDeleted) return false;
    if (filterMode === 'open' && invoice.paid) return false;
    if (filterMode === 'paid_by_year' && !invoice.paid) return false;
    return true;
  });

  if (!deleted && filterMode === 'paid_by_year') {
    const allPaidYears = Array.from(new Set(
      state.invoices.filter(i => !i.archived_at && i.paid).map(yearOfInvoice)
    )).sort((a, b) => b.localeCompare(a));
    if (yearSelect) {
      const prev = yearSelect.value || 'all';
      yearSelect.hidden = false;
      yearSelect.replaceChildren(option('all', 'All years'), ...allPaidYears.map(y => option(y, y)));
      yearSelect.value = allPaidYears.includes(prev) ? prev : 'all';
    }
    const chosenYear = yearSelect ? yearSelect.value : 'all';
    const filteredPaid = chosenYear && chosenYear !== 'all'
      ? matching.filter(inv => yearOfInvoice(inv) === chosenYear)
      : matching;

    const groups = new Map();
    for (const inv of filteredPaid) {
      const yr = yearOfInvoice(inv);
      if (!groups.has(yr)) groups.set(yr, []);
      groups.get(yr).push(inv);
    }
    const years = Array.from(groups.keys()).sort((a, b) => b.localeCompare(a));
    if (!years.length) {
      const empty = document.createElement('div');
      empty.className = 'inv-empty';
      empty.textContent = search ? 'No completed paid invoices match your search.' : 'No completed paid invoices recorded yet.';
      $('invoice-list').replaceChildren(empty);
      return;
    }
    $('invoice-list').replaceChildren(...years.map(yr => {
      const items = groups.get(yr);
      const totalPence = items.reduce((s, i) => s + (Number(i.total_pence) || 0), 0);
      const vatCount = items.filter(i => Number(i.vat_pence) > 0).length;
      const section = document.createElement('div');
      section.className = 'year-group';
      const hdr = document.createElement('div');
      hdr.className = 'year-group-header';
      const title = document.createElement('div');
      title.className = 'year-group-title';
      title.textContent = `${yr} · Completed & Paid`;
      const meta = document.createElement('div');
      meta.className = 'year-group-meta';
      const cnt = document.createElement('span');
      cnt.textContent = `${items.length} invoice${items.length === 1 ? '' : 's'} (${vatCount} VAT · ${items.length - vatCount} Non-VAT)`;
      const tot = document.createElement('span');
      tot.className = 'year-group-total';
      tot.textContent = money(totalPence);
      meta.append(cnt, tot);
      hdr.append(title, meta);
      section.append(hdr, ...items.map(buildInvoiceCard));
      return section;
    }));
    return;
  }

  if (yearSelect) yearSelect.hidden = true;
  if (!matching.length) {
    const empty = document.createElement('div');
    empty.className = 'inv-empty';
    empty.textContent = search ? 'No invoices match your search.' : (filterMode === 'open' ? 'All invoices are settled — check Completed & Paid (by Year).' : 'No invoices yet.');
    $('invoice-list').replaceChildren(empty);
    return;
  }
  $('invoice-list').replaceChildren(...matching.map(buildInvoiceCard));
}

$('show-deleted-invoices').onchange = renderInvoices;
if ($('paid-year-filter')) $('paid-year-filter').onchange = renderInvoices;
document.querySelectorAll('[data-inv-filter]').forEach(btn => {
  btn.onclick = () => {
    $('show-deleted-invoices').checked = false;
    state.invFilter = btn.dataset.invFilter;
    renderInvoices();
  };
});

function option(value, title) {
  return new Option(title, value);
}

function renderClients() {
  const search = $('client-search').value.trim().toLowerCase();
  const reverse = $('client-sort').value === 'desc' ? -1 : 1;
  const showDeleted = $('show-deleted-clients').checked;
  const clients = state.invoice_clients.filter(client => Boolean(client.archived_at) === showDeleted &&
    [client.name, client.email].join(' ').toLowerCase().includes(search))
    .sort((a, b) => reverse * a.name.localeCompare(b.name, 'en-GB', {sensitivity:'base', numeric:true}));
  $('client-list').replaceChildren(...clients.map(client => {
    const details = [client.email, client.address, ...Object.entries(JSON.parse(client.source_details || '{}'))
      .filter(([key]) => !['Email','Billing address'].includes(key)).map(([key, value]) => key + ' · ' + value)]
      .filter(Boolean).join(' · ');
    const controls = [];
    if (!client.archived_at) {
      const emailLow = String(client.email || '').trim().toLowerCase();
      const nameLow = String(client.name || '').trim().toLowerCase();
      const isCorp = (state.corporate_accounts || []).some(a =>
        (emailLow && String(a.email || '').trim().toLowerCase() === emailLow) ||
        (nameLow && String(a.company_name || '').trim().toLowerCase() === nameLow)
      );
      if (isCorp) {
        const badgeBtn = button('✓ Corporate Account', () => {
          notice(client.name + ' is already in Corporate Accounts.');
        });
        badgeBtn.disabled = true;
        badgeBtn.style.opacity = '0.85';
        controls.push(badgeBtn);
      } else {
        controls.push(button('🏢 Add to Corporate Account', async () => {
          let email = String(client.email || '').trim();
          if (!email) {
            const entered = prompt(`Enter the booking/billing email address for ${client.name} to add them as a Corporate Account:`);
            if (!entered || !entered.trim()) return;
            email = entered.trim();
            try {
              await api('client', { id: client.id, name: client.name, email, address: client.address || '' });
            } catch (_) {}
          }
          const resp = await fetch('/api/corporate-accounts', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ company_name: client.name, contact_name: '', email })
          });
          const data = await resp.json();
          if (!resp.ok || !data.success) {
            notice(data.error || 'Could not add client to Corporate Accounts.');
            return;
          }
          state.corporate_accounts = data.corporate_accounts || state.corporate_accounts;
          await load();
          notice(`🏢 Added ${client.name} (${email}) to Corporate Accounts.`);
        }));
      }
      controls.push(button('Edit client', () => fill($('client-form'), client)));
    }
    controls.push(button(client.archived_at ? 'Restore client' : 'Delete client', async () => {
      if (!client.archived_at && !confirm('Delete ' + client.name + ' from the active client list? Existing invoices will stay in your records.')) return;
      await api(client.archived_at ? 'client-restore' : 'client-delete', {id:client.id});
      if ($('client-form').elements.id.value === String(client.id)) $('client-form').reset();
      await load();
      notice(client.archived_at ? 'Client restored.' : 'Client deleted. You can restore it under Show deleted clients.');
    }));
    return entry(client.name, details, controls);
  }));
  if (!clients.length) $('client-list').textContent = search ? 'No clients match.' : showDeleted ? 'No deleted clients.' : 'No clients yet.';
}

function updateClientOptions(selected) {
  const clients = state.invoice_clients.filter(client => !client.archived_at || String(client.id) === String(selected))
    .sort((a, b) => a.name.localeCompare(b.name, 'en-GB', {sensitivity:'base', numeric:true}));
  form.elements.client_id.replaceChildren(option('', 'Select a client'),
    ...clients.map(client => option(client.id, client.name + (client.archived_at ? ' (deleted)' : ''))));
  form.elements.client_id.value = selected ?? '';
}

function updatePaymentProfileOptions() {
  const select = form.elements.payment_profile;
  if (!select) return;
  const pd = state.payment_details || {};
  const primaryLabel = pd.account_name ? `Option 1 · ${pd.account_name}` : 'Option 1 (Default bank details)';
  const secName = pd.secondary_label || pd.secondary_account_name || 'Alternative bank details';
  const secondaryLabel = `Option 2 · ${secName}`;
  const current = select.value || 'primary';
  select.replaceChildren(option('primary', primaryLabel), option('secondary', secondaryLabel));
  select.value = current === 'secondary' ? 'secondary' : 'primary';
}

async function load() {
  Object.assign(state, await api());
  try {
    const corpRes = await fetch('/api/corporate-accounts');
    if (corpRes.ok) {
      const corpData = await corpRes.json();
      state.corporate_accounts = corpData.corporate_accounts || [];
    }
  } catch (_) {}
  updateClientOptions(form.elements.client_id.value);
  updatePaymentProfileOptions();
  $('catalog').replaceChildren(option('', 'Select an item'),
    ...state.invoice_items.map(item => option(item.id, item.description)));
  renderClients();
  $('item-list').replaceChildren(...state.invoice_items.map(item =>
    entry(item.description, money(item.unit_pence), [button('Edit item', () =>
      fill($('item-form'), {...item, unit_price:(item.unit_pence / 100).toFixed(2)}))])));
  renderInvoices();
}

function fill(target, values) {
  target.reset();
  for (const [key, value] of Object.entries(values)) {
    const field = target.elements.namedItem(key);
    if (field) field.value = value ?? '';
  }
  target.querySelector('input:not([type=hidden])')?.focus();
}

function updateLineMoveButtons() {
  const rows = Array.from($('lines').children);
  rows.forEach((row, idx) => {
    const up = row.querySelector('.move-up');
    const down = row.querySelector('.move-down');
    if (up) up.disabled = idx === 0;
    if (down) down.disabled = idx === rows.length - 1;
  });
}

function addLine(values = {}) {
  if ($('lines').children.length >= 50) throw Error('This invoice already has 50 line items.');
  const row = $('line-template').content.firstElementChild.cloneNode(true);
  row.querySelector('[name=description]').value = values.description ?? '';
  row.querySelector('[name=quantity]').value = values.quantity ?? '1';
  row.querySelector('[name=unit_price]').value = values.unit_pence == null ? '' : (values.unit_pence / 100).toFixed(2);
  row.querySelector('.move-up').onclick = () => {
    if (row.previousElementSibling) {
      $('lines').insertBefore(row, row.previousElementSibling);
      updateLineMoveButtons();
    }
  };
  row.querySelector('.move-down').onclick = () => {
    if (row.nextElementSibling) {
      $('lines').insertBefore(row.nextElementSibling, row);
      updateLineMoveButtons();
    }
  };
  row.querySelector('.remove').onclick = () => {
    row.remove();
    if (!$('lines').children.length) addLine();
    updateLineMoveButtons();
    updateTotal();
  };
  $('lines').append(row);
  updateLineMoveButtons();
  return row;
}

function lines() {
  return Array.from($('lines').children, row => Object.fromEntries(
    Array.from(row.querySelectorAll('textarea, input'), input => [input.name, input.value])
  ));
}

function extractLineDateKey(description) {
  const match = String(description || '').match(/(\d{2})\/(\d{2})\/(\d{4})(?:\s+(\d{2}):(\d{2}))?/);
  if (!match) return null;
  const [, dd, mm, yyyy, hh = '00', mi = '00'] = match;
  return `${yyyy}-${mm}-${dd} ${hh}:${mi}`;
}

function sortLinesByDate() {
  const container = $('lines');
  const rows = Array.from(container.children).map((row, idx) => ({
    row,
    idx,
    key: extractLineDateKey(row.querySelector('[name=description]')?.value)
  }));
  rows.sort((a, b) => {
    if (a.key && b.key) return a.key.localeCompare(b.key) || (a.idx - b.idx);
    if (a.key) return -1;
    if (b.key) return 1;
    return a.idx - b.idx;
  });
  rows.forEach(item => container.append(item.row));
  updateLineMoveButtons();
  notice('Line items sorted by date. Click Save and view PDF to save the new order.');
}

function updateTotal() {
  const vat = $('include-vat').checked;
  $('vat-field').hidden = !vat;
  form.elements.vat_percent.disabled = !vat;
  const subtotal = lines().reduce((sum, row) => sum + Math.round(Number(row.quantity) * Math.round(Number(row.unit_price) * 100)), 0);
  const net = Math.max(0, subtotal - Math.round(Number(form.elements.discount.value) * 100));
  const tax = vat ? Math.round(net * Number(form.elements.vat_percent.value) / 100) : 0;
  $('total').textContent = 'Subtotal ' + money(subtotal) + (vat ? ' · VAT ' + money(tax) : '') + ' · Total ' + money(net + tax);
}

function updateDueDate() {
  const issued = form.elements.issued.value;
  const terms = form.elements.terms_days.value;
  if (issued && terms !== 'custom') {
    const due = new Date(issued + 'T00:00:00Z');
    due.setUTCDate(due.getUTCDate() + Number(terms));
    form.elements.due.value = due.toISOString().slice(0, 10);
  }
  $('invoice-due-label').textContent = form.elements.due.value ? 'Due ' + form.elements.due.value : '';
}

function duplicateInvoice(invoice) {
  if (!invoice) return;
  const copy = {
    ...invoice,
    id: '',
    issued: state.today,
    due: state.today,
    delivery: 'draft',
    paid: 0,
    paid_pence: 0,
    deducted_pence: 0,
    balance_pence: invoice.total_pence
  };
  editInvoice(copy);
  $('editor-title').textContent = 'Duplicate of ' + code(invoice.id) + ' (New draft)';
  $('create-invoice').textContent = 'Create invoice and view PDF';
  notice('Duplicated ' + code(invoice.id) + ' as a new draft. Review and save to create.');
}

function editInvoice(invoice = {}) {
  if (!state.today) return;
  show('editor');
  updateClientOptions(invoice.client_id);
  updatePaymentProfileOptions();
  fill(form, {
    id:invoice.id, client_id:invoice.client_id, issued:invoice.issued || state.today,
    due:invoice.due || state.today, comments:invoice.comments, discount:(invoice.discount_pence || 0) / 100,
    vat_percent:invoice.vat_percent || 20, payment_profile:invoice.payment_profile || 'primary'
  });
  const days = invoice.issued ? (Date.parse(invoice.due) - Date.parse(invoice.issued)) / 86400000 : 0;
  form.elements.terms_days.value = [0,1,7,30].includes(days) ? String(days) : 'custom';
  updateDueDate();
  $('editor-feedback').textContent = '';
  $('create-invoice').textContent = invoice.id ? 'Save and view PDF' : 'Create invoice and view PDF';
  $('editor-title').textContent = invoice.id ? 'Edit ' + code(invoice.id) : 'New invoice';
  $('include-vat').checked = Number(invoice.vat_percent) > 0 || Boolean(invoice.vat_pence);
  $('lines').replaceChildren();
  for (const line of invoice.items ? JSON.parse(invoice.items) : [{}]) addLine(line);
  updateTotal();
}

function submit(target, operation, values, after) {
  target.addEventListener('submit', async event => {
    event.preventDefault();
    event.submitter.disabled = true;
    try {
      const result = await api(operation, values(new FormData(target)));
      await load();
      after(result);
    } catch (error) {
      notice(error.message);
    } finally {
      event.submitter.disabled = false;
    }
  });
}

$('new').onclick = () => editInvoice();
$('search').oninput = renderInvoices;
$('client-search').oninput = renderClients;
$('client-sort').onchange = renderClients;
$('show-deleted-clients').onchange = renderClients;
form.oninput = updateTotal;
$('add-line').onclick = () => {
  try { addLine().querySelector('textarea, input').focus(); updateTotal(); }
  catch (error) { notice(error.message); }
};
$('sort-lines-date').onclick = sortLinesByDate;
$('catalog').onchange = event => {
  const item = state.invoice_items.find(row => String(row.id) === event.target.value);
  try {
    if (item) {
      const only = $('lines').children.length === 1 ? $('lines').firstElementChild : null;
      if (only && !only.querySelector('[name=description]').value && !only.querySelector('[name=unit_price]').value) only.remove();
      addLine(item);
      updateTotal();
    }
  } catch (error) { notice(error.message); }
  event.target.value = '';
};
document.querySelectorAll('[data-view]').forEach(control => {
  control.onclick = () => {
    returnToEditorAfterClientSave = false;
    show(control.dataset.view);
    if (control.dataset.view === 'settings') fill($('payment-settings'), state.payment_details || {});
  };
});
let returnToEditorAfterClientSave = false;
$('edit-selected-client').onclick = () => {
  const clientId = form.elements.client_id.value;
  const client = state.invoice_clients.find(row => String(row.id) === String(clientId));
  returnToEditorAfterClientSave = true;
  show('clients');
  if (client) fill($('client-form'), client);
  else $('client-form').reset();
};
for (const type of ['client','item']) {
  const target = $(type + '-form');
  submit(target, type, data => Object.fromEntries(data), result => {
    target.reset();
    if (type === 'client' && returnToEditorAfterClientSave) {
      returnToEditorAfterClientSave = false;
      updateClientOptions(result && result.id ? result.id : form.elements.client_id.value);
      show('editor');
      notice('Client saved. Review the invoice and save to update the PDF.');
      return;
    }
    notice(type === 'client' ? 'Client saved.' : 'Item saved.');
  });
}
form.elements.terms_days.onchange = updateDueDate;
form.elements.issued.onchange = updateDueDate;
form.oninvalid = () => { $('editor-feedback').textContent = 'Complete the highlighted fields to create your invoice.'; };
form.addEventListener('invalid', form.oninvalid, true);
form.onsubmit = async event => {
  event.preventDefault();
  const submitter = $('create-invoice');
  submitter.disabled = true;
  $('editor-feedback').textContent = '';
  try {
    const data = Object.fromEntries(new FormData(form));
    if (data.terms_days === 'custom') delete data.terms_days;
    const saved = await api('save', {...data, items:lines()});
    form.elements.id.value = saved.id;
    await load();
    previewInvoice(state.invoices.find(row => row.id === saved.id));
  } catch (error) {
    $('editor-feedback').textContent = error.message;
  } finally { submitter.disabled = false; }
};
$('payment-cancel').onclick = () => $('payment-dialog').close();
if ($('send-email-cancel')) $('send-email-cancel').onclick = () => $('send-email-dialog').close();
if ($('send-email-form')) {
  $('send-email-form').addEventListener('submit', async event => {
    event.preventDefault();
    const sform = $('send-email-form');
    const submitBtn = $('send-email-submit');
    submitBtn.disabled = true;
    try {
      const invoiceId = Number(sform.elements.id.value);
      const resend = sform.elements.resend.value === '1';
      const email_subject = sform.elements.email_subject.value.trim();
      const email_body = sform.elements.email_body.value.trim();
      const save_signature = Boolean(sform.elements.save_signature && sform.elements.save_signature.checked);
      const email_signature = save_signature ? extractSignatureFromBody(email_body) : undefined;
      const res = await api('send', {
        id: invoiceId, resend, queue_for_undo: true,
        email_subject, email_body, save_signature, email_signature
      });
      $('send-email-dialog').close();
      await load();
      const updated = state.invoices.find(row => row.id === invoiceId);
      if (!$('invoice-preview').hidden && updated) previewInvoice(updated);
      if (res && res.queued) {
        notice('Invoice queued (60s window) — click Retrieve Email below if sent by mistake.');
        showInvoiceUndoBar(res);
      } else {
        notice('Invoice emailed with its PDF.');
      }
    } catch (error) {
      notice(error.message);
    } finally {
      submitBtn.disabled = false;
    }
  });
}
submit($('payment-form'), 'payment', data => Object.fromEntries(data), () => {
  const id = $('payment-form').elements.id.value;
  $('payment-dialog').close();
  const invoice = state.invoices.find(row => String(row.id) === id);
  if (invoice && !$('invoice-preview').hidden) previewInvoice(invoice);
  notice('Amount recorded.');
});
$('payment-details-file').addEventListener('change', async event => {
  const input = event.currentTarget;
  try {
    const data = JSON.parse(await input.files[0].text());
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw Error();
    const form = $('payment-settings');
    for (const field of ['account_name','sort_code','account_number','bic','iban','vat_number','card_link','secondary_label','secondary_account_name','secondary_sort_code','secondary_account_number','secondary_bic','secondary_iban','secondary_card_link']) {
      if (typeof data[field] === 'string') form.elements[field].value = data[field];
    }
    notice('Payment details loaded. Save to apply them to invoices.');
  } catch (_) {
    notice('Choose a valid payment details JSON file.');
  } finally {
    input.value = '';
  }
});
submit($('payment-settings'), 'preferences', data => Object.fromEntries(data), () => notice('Payment details saved.'));
$('client-import').onsubmit = async event => {
  event.preventDefault();
  event.submitter.disabled = true;
  try {
    const clients = JSON.parse(event.currentTarget.elements.client_export.value);
    const result = await api('import', {clients});
    $('client-import').reset();
    await load();
    notice('Imported ' + result.created + ' clients. ' + result.already_imported + ' already imported.');
  } catch (error) { notice(error.message); }
  finally { event.submitter.disabled = false; }
};
load().then(() => {
  const params = new URLSearchParams(location.search);
  if (params.get('new') === '1') {
    editInvoice();
    history.replaceState(null, '', '/invoices.html');
    return;
  }
  const editId = params.get('edit');
  if (!editId) return;
  const invoice = state.invoices.find(row => String(row.id) === String(editId));
  if (invoice) {
    editInvoice(invoice);
    history.replaceState(null, '', '/invoices.html');
  }
}).catch(error => notice(error.message));

if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/invoices-app-sw.js', {scope:'/invoices.html'}).catch(() => {});
}
window.addEventListener('beforeinstallprompt', event => {
  event.preventDefault();
  const install = $('install-invoicing');
  install.hidden = false;
  install.onclick = async () => {
    await event.prompt();
    install.hidden = true;
  };
});
