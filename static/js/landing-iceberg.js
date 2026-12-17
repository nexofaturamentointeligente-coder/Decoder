/* Consulta comercial local. Não altera o formulário, o catálogo ou a sessão. */
(function () {
  'use strict';
  var root = document.querySelector('[data-iceberg]');
  if (!root) return;
  var choices = Array.from(root.querySelectorAll('[data-ice-select]'));
  var cards = Array.from(root.querySelectorAll('[data-ice-card]'));
  var layers = root.querySelectorAll('[data-ice-layer], [data-ice-mark]');
  var info = root.querySelector('#ice-info');
  var status = root.querySelector('[data-ice-status]');
  var motion = root.querySelector('[data-ice-motion]');
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  var visible = false;
  var paused = false;

  function select(key, announce) {
    var card = cards.find(function (item) { return item.dataset.iceCard === key; });
    if (!card) return;
    var selected = card.dataset.layers.split(' ');
    choices.forEach(function (button) {
      button.setAttribute('aria-pressed', String(button.dataset.iceSelect === key));
      button.classList.toggle('is-included', selected.indexOf(button.dataset.iceSelect) !== -1);
    });
    layers.forEach(function (element) {
      var name = element.dataset.iceLayer || element.dataset.iceMark;
      element.classList.toggle('is-lit', selected.indexOf(name) !== -1);
    });
    cards.forEach(function (item) { item.hidden = item !== card; });
    if (announce) {
      status.textContent = Array.from(card.querySelectorAll('h3,.ice-kicker,dt,dd'))
        .map(function (part) { return part.textContent.trim(); }).join('. ');
      // Em telas baixas, deixe o resultado à vista sem mover o foco do teclado.
      var box = info.getBoundingClientRect();
      if (announce === 'pointer' && box.top > window.innerHeight - 145) {
        info.scrollIntoView({ block: 'start', behavior: reduce.matches ? 'instant' : 'smooth' });
      }
    }
  }

  function animate() {
    motion.hidden = reduce.matches || !window.IntersectionObserver;
    root.classList.toggle('is-moving', !motion.hidden && visible && !paused && !document.hidden);
    motion.textContent = paused ? 'Retomar animação' : 'Pausar animação';
  }

  if (!choices.length || cards.length !== choices.length || !status || !motion || !info) return;
  select(choices[0].dataset.iceSelect);
  root.classList.add('is-ready');
  root.querySelectorAll('.ice-levels,.ice-packages,.ice-help').forEach(function (el) { el.hidden = false; });
  root.addEventListener('click', function (event) {
    var trigger = event.target.closest('[data-ice-layer], [data-ice-select]');
    if (trigger) select(trigger.dataset.iceLayer || trigger.dataset.iceSelect, event.detail ? 'pointer' : 'keyboard');
  });
  root.addEventListener('keydown', function (event) {
    var i = choices.indexOf(event.target);
    if (i < 0 || event.ctrlKey || event.metaKey || event.altKey) return;
    var next = { ArrowDown: i + 1, ArrowRight: i + 1, ArrowUp: i - 1, ArrowLeft: i - 1,
      Home: 0, End: choices.length - 1 }[event.key];
    if (typeof next !== 'number') return;
    event.preventDefault();
    var target = choices[(next + choices.length) % choices.length];
    target.focus();
    select(target.dataset.iceSelect, 'keyboard');
  });
  motion.addEventListener('click', function () { paused = !paused; animate(); });
  document.addEventListener('visibilitychange', animate);
  if (reduce.addEventListener) reduce.addEventListener('change', animate);
  else if (reduce.addListener) reduce.addListener(animate);
  if (window.IntersectionObserver) {
    var observer = new IntersectionObserver(function (entries) {
      visible = entries[entries.length - 1].isIntersecting;
      animate();
    });
    observer.observe(root.querySelector('.ice-scene'));
  }
  animate();
}());
