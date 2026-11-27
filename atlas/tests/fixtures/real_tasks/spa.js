(() => {
  const root = document.getElementById('spa-root');
  const target = document.getElementById('async-content');
  if (!root || !target) return;

  const render = (data) => {
    root.dataset.state = 'ready';
    target.innerHTML = `
      <p id="spa-ready">${data.overview}</p>
      <div role="tablist" aria-label="Product sections">
        <button type="button" role="tab" id="tab-overview" aria-selected="true" data-panel="panel-overview">Overview</button>
        <button type="button" role="tab" id="tab-details" aria-selected="false" data-panel="panel-details">Details</button>
        <button type="button" role="tab" id="tab-reviews" aria-selected="false" data-panel="panel-reviews">Reviews</button>
      </div>
      <section id="panel-overview" role="tabpanel">
        <h2>${data.name}</h2>
        <p>${data.overview}</p>
      </section>
      <section id="panel-details" role="tabpanel" hidden>
        <button type="button" id="spec-toggle" aria-expanded="false">Specifications</button>
        <div id="spec-panel" hidden>
          <p>Weight <strong class="spec-weight">${data.weight}</strong></p>
          <p>Battery <strong>${data.battery}</strong></p>
        </div>
      </section>
      <section id="panel-reviews" role="tabpanel" hidden>
        <blockquote>${data.review}</blockquote>
      </section>`;

    for (const tab of target.querySelectorAll('[role="tab"]')) {
      tab.addEventListener('click', () => {
        for (const other of target.querySelectorAll('[role="tab"]')) {
          other.setAttribute('aria-selected', other === tab ? 'true' : 'false');
        }
        for (const panel of target.querySelectorAll('[role="tabpanel"]')) {
          panel.hidden = panel.id !== tab.dataset.panel;
        }
      });
    }

    const toggle = target.querySelector('#spec-toggle');
    const panel = target.querySelector('#spec-panel');
    toggle.addEventListener('click', () => {
      panel.hidden = !panel.hidden;
      toggle.setAttribute('aria-expanded', panel.hidden ? 'false' : 'true');
    });
  };

  window.setTimeout(() => {
    fetch('/api/spa')
      .then((response) => response.json())
      .then(render)
      .catch(() => {
        target.innerHTML = '<p id="spa-error">Product application failed to load</p>';
      });
  }, 120);
})();
