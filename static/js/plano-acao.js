/* Plano de Ação (12 meses) do Raio-X do PDV e da Auditoria de custos (Etapa 2, 14/11/2026).
   O servidor manda tudo pronto (plano_acao.py e templates/_plano_acao.html); aqui não se calcula
   nenhum valor. Este script cuida só de:
   - o checklist das 3 etapas: marcado neste navegador, por empresa e por Raio-X (localStorage, com a
     chave "nexo.planoAcao.<empresa>.<data do Raio-X>"); um Raio-X novo começa um checklist novo e o
     antigo é apagado. Cada aba grava apenas sua etapa em uma chave própria (o Raio-X e a Auditoria
     abertos em duas abas não apagam a marcação um do outro), e a outra aba acompanha pelo evento
     'storage'. Sem localStorage (navegação privada, bloqueio), o checklist funciona e só não fica salvo.
     A etapa já regularizada vem marcada e travada do servidor;
   - a barra de progresso e o selo "Concluída"/"Pendente" de cada etapa;
   - a impressão: o modal sai do layout (filho direto do <body>) e, aberto, a folha de impressão
     esconde o resto da página (body.plano-acao-aberto em static/css/nexo.css);
   - os links para as listas completas: na mesma página, fecha o modal e rola até a lista. */
(function () {
  'use strict';

  var modal = document.querySelector('[data-plano-acao]');
  if (!modal) return;
  if (modal.parentNode !== document.body) document.body.appendChild(modal);

  var base = modal.getAttribute('data-plano-chave') || 'nexo.planoAcao';
  var diagnostico = modal.getAttribute('data-plano-diagnostico') || '';
  var chave = base + '.' + diagnostico;
  var baseEtapa = base.replace(/^nexo\.planoAcao\b/, 'nexo.planoEtapa');
  var prefixoEtapa = baseEtapa + '.' + diagnostico + '.';
  var caixas = Array.prototype.slice.call(modal.querySelectorAll('input[data-plano-etapa]'));
  var barra = modal.querySelector('[data-plano-barra]');
  var cheia = barra ? barra.querySelector('.plano-acao-barra-cheia') : null;
  var textoProgresso = modal.querySelector('[data-plano-progresso-texto]');

  function armazenamento() {
    try { return window.localStorage; } catch (erro) { return null; }
  }

  // Cada etapa tem uma chave atômica, inclusive quando a aba fecha logo após
  // o clique. O JSON original mantém as marcações antigas e serve de resumo.
  // Uma aba atrasada pode sobrescrever esse resumo, nunca uma etapa diferente.
  function ler() {
    var local = armazenamento();
    if (!local) return {};
    var dados;
    try { dados = JSON.parse(local.getItem(chave) || '{}'); } catch (erro) { dados = {}; }
    if (!dados || typeof dados !== 'object' || Array.isArray(dados)) dados = {};
    var corrigiu = false;
    try {
      caixas.forEach(function (caixa) {
        var numero = caixa.getAttribute('data-plano-etapa');
        var valor = local.getItem(prefixoEtapa + numero);
        if ((valor === 'true' || valor === 'false') && dados[numero] !== (valor === 'true')) {
          dados[numero] = valor === 'true';
          corrigiu = true;
        }
      });
      if (corrigiu) local.setItem(chave, JSON.stringify(dados));
    } catch (erro) { /* armazenamento bloqueado ou sem cota para o resumo */ }
    return dados;
  }

  function salvarEtapa(numero, marcada) {
    var local = armazenamento();
    if (!local) return;
    try { local.setItem(prefixoEtapa + numero, String(marcada)); }
    catch (erro) { return; } // Sem cota, manter o clique na tela.
    aplicar(ler());
  }

  // O checklist de um Raio-X anterior da mesma empresa não serve mais: o plano novo tem outros produtos.
  function apagarAntigos() {
    var local = armazenamento();
    if (!local) return;
    try {
      for (var i = local.length - 1; i >= 0; i -= 1) {
        var nome = local.key(i);
        if (!nome) continue;
        var resumoAnterior = nome.indexOf(base + '.') === 0 && nome !== chave;
        var etapaAnterior = nome.indexOf(baseEtapa + '.') === 0 && nome.indexOf(prefixoEtapa) !== 0;
        if (resumoAnterior || etapaAnterior) local.removeItem(nome);
      }
    } catch (erro) { /* sem acesso: nada a apagar */ }
  }

  function atualizar() {
    var feitas = 0;
    caixas.forEach(function (caixa) {
      var numero = caixa.getAttribute('data-plano-etapa');
      if (caixa.checked) feitas += 1;
      var selo = modal.querySelector('[data-plano-status="' + numero + '"]');
      if (selo) {
        selo.textContent = caixa.checked ? 'Concluída' : 'Pendente';
        selo.classList.toggle('b-green', caixa.checked);
        selo.classList.toggle('b-amber', !caixa.checked);
      }
      var cartao = modal.querySelector('[data-plano-etapa-cartao="' + numero + '"]');
      if (cartao) cartao.classList.toggle('is-concluida', caixa.checked);
      var marcar = modal.querySelector('[data-plano-marcar="' + numero + '"]');
      if (marcar) marcar.textContent = caixa.checked ? 'Desmarcar' : 'Marcar como concluída';
    });
    var total = caixas.length;
    if (barra) barra.setAttribute('aria-valuenow', String(feitas));
    if (cheia) cheia.style.width = (total ? Math.round(100 * feitas / total) : 0) + '%';
    if (textoProgresso) {
      textoProgresso.textContent = feitas + ' de ' + total + (total === 1 ? ' etapa concluída' : ' etapas concluídas');
    }
  }

  function aplicar(estado) {
    caixas.forEach(function (caixa) {
      var numero = caixa.getAttribute('data-plano-etapa');
      if (!caixa.disabled) caixa.checked = estado[numero] === true;
    });
    atualizar();
  }

  caixas.forEach(function (caixa) {
    var numero = caixa.getAttribute('data-plano-etapa');
    caixa.addEventListener('change', function () {
      if (caixa.disabled) return;
      atualizar();
      salvarEtapa(numero, caixa.checked);
    });
  });
  // O botão do cartão marca ou desmarca a caixa do checklist: a mesma conta, o mesmo salvamento.
  Array.prototype.slice.call(modal.querySelectorAll('[data-plano-marcar]')).forEach(function (botao) {
    botao.addEventListener('click', function () {
      var caixa = modal.querySelector('input[data-plano-etapa="' + botao.getAttribute('data-plano-marcar') + '"]');
      if (!caixa || caixa.disabled) return;
      caixa.checked = !caixa.checked;
      caixa.dispatchEvent(new Event('change'));
    });
  });
  // Outra aba (o Raio-X e a Auditoria usam a mesma chave) marcou ou desmarcou uma etapa.
  window.addEventListener('storage', function (evento) {
    if (evento.key === null || evento.key === chave || evento.key.indexOf(prefixoEtapa) === 0) aplicar(ler());
  });
  apagarAntigos();
  aplicar(ler());

  // Impressão: só o plano (a folha de impressão olha a classe no <body> enquanto o modal está aberto).
  modal.addEventListener('show.bs.modal', function () { document.body.classList.add('plano-acao-aberto'); });
  modal.addEventListener('hidden.bs.modal', function () {
    document.body.classList.remove('plano-acao-aberto');
    // Aberto pelo atalho (#planoAcao): ao fechar, a âncora sai do endereço sem criar entrada no histórico, para
    // recarregar a página ou voltar a ela não abrir o plano de novo.
    if (window.location.hash === '#planoAcao' && window.history && history.replaceState) {
      history.replaceState(history.state, '', window.location.pathname + window.location.search);
    }
  });
  var imprimir = modal.querySelector('[data-plano-imprimir]');
  if (imprimir) {
    imprimir.addEventListener('click', function () {
      document.body.classList.add('plano-acao-aberto');
      window.print();
    });
  }

  // A lista completa na mesma página: fecha o modal e rola até ela (o <details> dos alertas abre).
  Array.prototype.slice.call(modal.querySelectorAll('a[data-plano-ir]')).forEach(function (link) {
    link.addEventListener('click', function (evento) {
      var href = link.getAttribute('href') || '';
      if (href.charAt(0) !== '#') return;
      var alvo = document.getElementById(href.slice(1));
      if (!alvo || !window.bootstrap || !bootstrap.Modal) return;
      evento.preventDefault();
      var instancia = bootstrap.Modal.getInstance(modal);
      function irAteALista() {
        // O card recolhido dos alertas de cadastro (o alvo é o <summary> dele, ou o próprio <details>) abre, e o
        // foco vai ao <summary>; num título, ao próprio título.
        var foco = alvo;
        var detalhes = alvo.tagName === 'DETAILS' ? alvo : (alvo.closest ? alvo.closest('details') : null);
        if (detalhes) {
          detalhes.open = true;
          if (alvo === detalhes) foco = detalhes.querySelector('summary') || detalhes;
        }
        if (foco === alvo && !alvo.hasAttribute('tabindex') && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(alvo.tagName)) {
          alvo.setAttribute('tabindex', '-1');
        }
        alvo.scrollIntoView({ block: 'start', behavior: window.NEXO && NEXO.reduzMovimento ? 'auto' : 'smooth' });
        try { foco.focus({ preventScroll: true }); } catch (erro) { foco.focus(); }
      }
      if (!instancia) { irAteALista(); return; }
      modal.addEventListener('hidden.bs.modal', irAteALista, { once: true });
      instancia.hide();
    });
  });

  // Quem chega pelo atalho da Visão Geral (/onboarding/diagnostico#planoAcao) já encontra o plano aberto. Depois
  // dos ouvintes acima: o show() dispara na hora o show.bs.modal, que põe a classe da impressão no <body>.
  if (window.location.hash === '#planoAcao' && window.bootstrap && bootstrap.Modal) {
    bootstrap.Modal.getOrCreateInstance(modal).show();
  }
})();
