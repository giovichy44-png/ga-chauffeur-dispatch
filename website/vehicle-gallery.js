(() => {
  const dataEl = document.getElementById('vehicle-gallery-data');
  const main = document.getElementById('rr-main');
  const thumbs = document.getElementById('rr-thumbs');
  if (!dataEl || !main || !thumbs) return;
  const galleries = JSON.parse(dataEl.textContent || '{}');
  let activeColour = Object.keys(galleries)[0] || 'black';

  function render(colour) {
    const items = galleries[colour] || [];
    if (!items.length) return;
    activeColour = colour;
    document.querySelectorAll('[data-colour]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.colour === colour));
    });
    main.src = items[0].src;
    main.alt = items[0].alt;
    thumbs.replaceChildren(...items.map((item, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('aria-label', 'Show ' + item.alt);
      btn.setAttribute('aria-pressed', String(idx === 0));
      const img = document.createElement('img');
      img.src = item.src;
      img.alt = item.alt;
      img.loading = 'lazy';
      btn.append(img);
      btn.addEventListener('click', () => {
        main.src = item.src;
        main.alt = item.alt;
        thumbs.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
      });
      return btn;
    }));
  }

  document.querySelectorAll('[data-colour]').forEach(btn => {
    btn.addEventListener('click', () => render(btn.dataset.colour));
  });
  render(activeColour);
})();
