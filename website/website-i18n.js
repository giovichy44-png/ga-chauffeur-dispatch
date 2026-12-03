(() => {
  const LANGS = [
    ['en', 'English'],
    ['ja', '日本語'],
    ['ru', 'Русский'],
    ['ka', 'ქართული'],
    ['fr', 'Français'],
    ['it', 'Italiano'],
    ['es', 'Español'],
    ['de', 'Deutsch'],
    ['zh', '中文']
  ];
  const VALID_CODES = new Set(LANGS.map(([code]) => code));
  const CACHE = { en: {} };
  const TEXT_ORIGINALS = new WeakMap();
  const ATTR_ORIGINALS = new WeakMap();
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'CODE', 'PRE', 'TEXTAREA']);
  let currentLang = 'en';
  let currentDict = null;
  let observer = null;
  let applying = false;
  let origTitle = '';

  const norm = str => String(str || '').replace(/\s+/g, ' ').trim();

  function lookup(dict, text) {
    if (!dict || !text) return null;
    const key = norm(text);
    if (!key) return null;
    if (Object.prototype.hasOwnProperty.call(dict, key)) return dict[key];
    // Try without trailing/leading arrows or punctuation variants
    const stripped = key.replace(/\s*↗\s*$/, '').trim();
    if (stripped && stripped !== key && Object.prototype.hasOwnProperty.call(dict, stripped)) {
      return dict[stripped] + ' ↗';
    }
    return null;
  }

  function preserveWhitespace(original, translated) {
    if (!translated) return original;
    const lead = original.match(/^\s*/)?.[0] || '';
    const trail = original.match(/\s*$/)?.[0] || '';
    return lead + translated + trail;
  }

  function translateTextNode(node, dict) {
    if (!node || !node.parentElement) return;
    const parent = node.parentElement;
    if (SKIP_TAGS.has(parent.tagName)) return;
    if (parent.closest('#ga-language-select, [data-no-i18n="true"], .pac-container')) return;

    let original = TEXT_ORIGINALS.get(node);
    if (original === undefined) {
      original = node.nodeValue || '';
      if (!/[A-Za-z]/.test(original)) return;
      TEXT_ORIGINALS.set(node, original);
    }

    if (currentLang === 'en' || !dict) {
      if (node.nodeValue !== original) node.nodeValue = original;
      return;
    }

    const translated = lookup(dict, original);
    if (translated) {
      const next = preserveWhitespace(original, translated);
      if (node.nodeValue !== next) node.nodeValue = next;
    }
  }

  function translateAttributes(el, dict) {
    if (!el || SKIP_TAGS.has(el.tagName)) return;
    if (el.id === 'ga-language-select' || el.closest?.('#ga-language-select')) return;
    let saved = ATTR_ORIGINALS.get(el);
    for (const attr of ['placeholder', 'title']) {
      if (!el.hasAttribute(attr)) continue;
      if (!saved) {
        saved = {};
        ATTR_ORIGINALS.set(el, saved);
      }
      if (saved[attr] === undefined) {
        saved[attr] = el.getAttribute(attr) || '';
      }
      const orig = saved[attr];
      if (currentLang === 'en' || !dict) {
        if (el.getAttribute(attr) !== orig) el.setAttribute(attr, orig);
      } else {
        const translated = lookup(dict, orig);
        if (translated && el.getAttribute(attr) !== translated) {
          el.setAttribute(attr, translated);
        }
      }
    }
  }

  function translateTree(root, dict) {
    if (!root) return;
    applying = true;
    try {
      if (root === document.body) {
        if (!origTitle) origTitle = document.title;
        if (currentLang === 'en' || !dict) {
          if (origTitle && document.title !== origTitle) document.title = origTitle;
        } else {
          const tTitle = lookup(dict, origTitle);
          if (tTitle) document.title = tTitle;
        }
      }
      if (root.nodeType === Node.TEXT_NODE) {
        translateTextNode(root, dict);
        return;
      }
      if (root.nodeType === Node.ELEMENT_NODE) {
        translateAttributes(root, dict);
      }
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
      let node;
      while ((node = walker.nextNode())) {
        if (node.nodeType === Node.TEXT_NODE) {
          translateTextNode(node, dict);
        } else if (node.nodeType === Node.ELEMENT_NODE) {
          translateAttributes(node, dict);
        }
      }
    } finally {
      applying = false;
    }
  }

  async function loadDict(lang) {
    if (lang === 'en') return {};
    if (CACHE[lang]) return CACHE[lang];
    const res = await fetch(`/i18n/${encodeURIComponent(lang)}.json?v=20261203`, { cache: 'force-cache' });
    if (!res.ok) throw Error(`Missing translation file for ${lang}`);
    const data = await res.json();
    CACHE[lang] = data;
    return data;
  }

  function updateBanner(code, dict) {
    let banner = document.getElementById('ga-lang-note');
    const enNote = 'Language preview active · English is the primary contract language; addresses and booking details remain unchanged.';
    if (code !== 'en') {
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'ga-lang-note';
        banner.setAttribute('data-no-i18n', 'true');
        banner.style.cssText = 'padding:8px 5%;background:#e9e2d4;color:#202726;font-size:12px;text-align:center;';
        document.querySelector('header')?.after(banner);
      }
      banner.textContent = lookup(dict, enNote) || enNote;
      banner.hidden = false;
    } else if (banner) {
      banner.hidden = true;
    }
  }

  function ensureObserver() {
    if (observer || !document.body) return;
    observer = new MutationObserver(mutations => {
      if (applying || currentLang === 'en' || !currentDict) return;
      for (const m of mutations) {
        if (m.type === 'childList') {
          m.addedNodes.forEach(n => translateTree(n, currentDict));
        } else if (m.type === 'characterData' && m.target) {
          const cur = m.target.nodeValue || '';
          const t = lookup(currentDict, cur);
          if (t) {
            TEXT_ORIGINALS.set(m.target, cur);
            translateTextNode(m.target, currentDict);
          }
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  }

  async function applyLang(lang) {
    const code = VALID_CODES.has(lang) ? lang : 'en';
    currentLang = code;
    document.documentElement.lang = code;
    try { localStorage.setItem('ga_site_lang', code); } catch (_) {}
    try {
      const dict = await loadDict(code);
      if (currentLang !== code) return;
      currentDict = dict;
      translateTree(document.body, dict);
      updateBanner(code, dict);
      ensureObserver();
    } catch (err) {
      console.warn('Translation load issue:', err);
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    const header = document.querySelector('header.header');
    if (!header || document.getElementById('ga-language-select')) return;
    const select = document.createElement('select');
    select.id = 'ga-language-select';
    select.setAttribute('aria-label', 'Language');
    select.style.cssText = 'border:1px solid #d5d8d0;background:#ffffff;color:#171c1c;padding:6px 10px;border-radius:4px;font-size:12px;cursor:pointer;max-width:130px;';
    for (const [val, label] of LANGS) select.append(new Option(label, val));
    let saved = 'en';
    try { saved = localStorage.getItem('ga_site_lang') || 'en'; } catch (_) {}
    select.value = VALID_CODES.has(saved) ? saved : 'en';
    select.addEventListener('change', () => applyLang(select.value));
    header.append(select);
    if (select.value !== 'en') applyLang(select.value);
  });
})();
