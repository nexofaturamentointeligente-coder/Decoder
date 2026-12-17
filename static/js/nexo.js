/* No desktop, a altura natural do Pareto acompanha o número de produtos
 * e o comprimento dos rótulos. O gráfico vizinho usa a mesma área útil.
 * Em coluna única, cada Plotly volta a usar a sua altura original. */
(function () {
  'use strict';
  if (!window.Plotly || !window.ResizeObserver) return;
  document.querySelectorAll('[data-par-abc]').forEach(function (par) {
    var abc = par.querySelector('[id^="chartAbc"]');
    var vizinho = par.querySelector('.chart-box:not([id^="chartAbc"])');
    if (!abc || !vizinho) return;
    var original = parseFloat(vizinho.style.height);
    if (!original) return;
    var quadro;
    function alinhar() {
      if (!vizinho.data || !abc.data || !abc.clientHeight) return;
      var ladoALado = Math.abs(abc.getBoundingClientRect().top - vizinho.getBoundingClientRect().top) < 2;
      var altura = ladoALado ? abc.clientHeight : original;
      if (Math.abs(altura - vizinho.clientHeight) < 1) return;
      vizinho.style.height = altura + 'px';
      // Deixe o Plotly recalcular também a largura ao mudar de coluna.
      Plotly.Plots.resize(vizinho);
    }
    var observador = new ResizeObserver(function () {
      cancelAnimationFrame(quadro);
      quadro = requestAnimationFrame(alinhar);
    });
    observador.observe(par);
    observador.observe(abc);
  });
}());
