(() => {
  const LANGS = [
    ['en', 'English'],
    ['ka', 'ქართული'],
    ['ru', 'Русский'],
    ['fr', 'Français'],
    ['it', 'Italiano'],
    ['es', 'Español'],
    ['de', 'Deutsch'],
    ['zh', '中文'],
    ['ja', '日本語']
  ];
  const KEYS = ['home', 'book', 'fleet', 'pricing', 'enquire', 'heroTitle', 'heroBtn', 'bookTitle', 'pickup', 'destination', 'vehicleTitle'];
  const DICT = {
    en: ['Chauffeur Services', 'Booking', 'Our Fleet', 'Pricing', 'Enquire', 'An exceptional journey.<br><em>From the first moment.</em>', 'Book your chauffeur now', 'Book your chauffeur', 'Pickup Location *', 'Drop-off Destination *', '2. Choose Your Vehicle'],
    ka: ['მძღოლის მომსახურება', 'დაჯავშნა', 'ჩვენი ავტოპარკი', 'ფასები', 'მოთხოვნა', 'გამორჩეული მგზავრობა.<br><em>პირველივე წამიდან.</em>', 'დაჯავშნეთ მძღოლი', 'დაჯავშნეთ მძღოლი', 'აყვანის მისამართი *', 'დანიშნულების მისამართი *', '2. აირჩიეთ ავტომობილი'],
    ru: ['Услуги шофёра', 'Бронирование', 'Наш автопарк', 'Тарифы', 'Запрос', 'Исключительная поездка.<br><em>С первой минуты.</em>', 'Заказать шофёра', 'Заказать шофёра', 'Адрес подачи *', 'Адрес назначения *', '2. Выберите автомобиль'],
    fr: ['Service de chauffeur', 'Réservation', 'Notre flotte', 'Tarifs', 'Demande', 'Un voyage d’exception.<br><em>Dès le premier instant.</em>', 'Réservez votre chauffeur', 'Réservez votre chauffeur', 'Adresse de prise en charge *', 'Adresse de destination *', '2. Choisissez votre véhicule'],
    it: ['Servizio chauffeur', 'Prenotazione', 'La nostra flotta', 'Tariffe', 'Contatti', 'Un viaggio straordinario.<br><em>Fin dal primo istante.</em>', 'Prenota il tuo chauffeur', 'Prenota il tuo chauffeur', 'Indirizzo di partenza *', 'Indirizzo di destinazione *', '2. Scegli il tuo veicolo'],
    es: ['Servicio de chófer', 'Reservas', 'Nuestra flota', 'Tarifas', 'Consultar', 'Un viaje excepcional.<br><em>Desde el primer momento.</em>', 'Reserva tu chófer', 'Reserva tu chófer', 'Dirección de recogida *', 'Dirección de destino *', '2. Elige tu vehículo'],
    de: ['Chauffeurservice', 'Buchung', 'Unsere Flotte', 'Preise', 'Anfrage', 'Eine außergewöhnliche Fahrt.<br><em>Vom ersten Moment an.</em>', 'Chauffeur jetzt buchen', 'Chauffeur buchen', 'Abholadresse *', 'Zieladresse *', '2. Fahrzeug wählen'],
    zh: ['专属司机服务', '在线预订', '车队介绍', '价格', '咨询', '非凡旅程，<br><em>始于第一刻。</em>', '立即预订专属司机', '预订专属司机', '上车地址 *', '目的地地址 *', '2. 选择车辆'],
    ja: ['ショーファーサービス', 'ご予約', '車両一覧', '料金', 'お問い合わせ', '最初の瞬間から、<br><em>格別な移動体験を。</em>', '今すぐ予約する', '専属ドライバーを予約', 'お迎え先の住所 *', '目的地の住所 *', '2. 車両を選択']
  };

  function applyLang(lang) {
    const code = DICT[lang] ? lang : 'en';
    document.documentElement.lang = code;
    try { localStorage.setItem('ga_site_lang', code); } catch (_) {}
    const row = DICT[code];
    document.querySelectorAll('[data-i18n]').forEach(el => {
      const idx = KEYS.indexOf(el.getAttribute('data-i18n'));
      if (idx >= 0) el.innerHTML = row[idx];
    });
    const nav = document.querySelector('header .nav');
    if (nav) {
      const map = { '/': 0, '/book/': 1, '/our-fleet/': 2, '/pricing/': 3, '/enquire/': 4 };
      nav.querySelectorAll('a').forEach(a => {
        const idx = map[a.getAttribute('href')];
        if (idx !== undefined) a.textContent = row[idx];
      });
    }
    let banner = document.getElementById('ga-lang-note');
    if (code !== 'en') {
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'ga-lang-note';
        banner.style.cssText = 'padding:8px 5%;background:#e9e2d4;color:#202726;font-size:12px;text-align:center;';
        banner.textContent = 'Language preview active · English is the primary contract language; addresses and booking details remain unchanged.';
        document.querySelector('header')?.after(banner);
      }
      banner.hidden = false;
    } else if (banner) {
      banner.hidden = true;
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    const header = document.querySelector('header.header');
    if (!header || document.getElementById('ga-language-select')) return;
    const select = document.createElement('select');
    select.id = 'ga-language-select';
    select.setAttribute('aria-label', 'Language');
    select.style.cssText = 'border:1px solid #d5d8d0;background:#ffffff;color:#171c1c;padding:6px 10px;border-radius:4px;font-size:12px;cursor:pointer;max-width:125px;';
    for (const [val, label] of LANGS) select.append(new Option(label, val));
    let saved = 'en';
    try { saved = localStorage.getItem('ga_site_lang') || 'en'; } catch (_) {}
    select.value = DICT[saved] ? saved : 'en';
    select.addEventListener('change', () => applyLang(select.value));
    header.append(select);
    if (select.value !== 'en') applyLang(select.value);
  });
})();
