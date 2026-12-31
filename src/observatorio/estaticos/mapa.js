// Mapa dos endereços: um ponto por endereço achado no CNEFE, com filtros por portal, conjunto e precisão.
(function () {
  "use strict";
  const cfg = window.OBSERVATORIO_MAPA;
  const el = (id) => document.getElementById(id);
  const contagem = el("mapa-contagem");
  if (!contagem) return; // a página ainda não tem amostras
  if (!window.L) {
    contagem.textContent = "Não foi possível carregar o mapa.";
    return;
  }

  const numero = new Intl.NumberFormat("pt-BR");
  // A ordem das precisões vem do arquivo de dados: o índice de cada ponto aponta para essa lista.
  // (A ordem das chaves de cfg não serve: o Jinja2 ordena as chaves em ordem alfabética.)
  let chaves = [];
  let cores = [];
  let rotulos = [];
  const filtroPortal = el("mapa-portal");
  const filtroConjunto = el("mapa-conjunto");
  const caixas = Array.from(document.querySelectorAll("#mapa-legenda input[type=checkbox]"));
  let conjuntos = [];
  let pontos = [];

  // A roda do mouse só dá zoom depois de um clique no mapa, para não prender a rolagem da página.
  const mapa = L.map("mapa", { preferCanvas: true, scrollWheelZoom: false }).setView([-15.8, -47.9], 4);
  mapa.on("click focus", () => mapa.scrollWheelZoom.enable());
  mapa.on("blur", () => mapa.scrollWheelZoom.disable());
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">colaboradores do OpenStreetMap</a>',
  }).addTo(mapa);
  const renderizador = L.canvas({ padding: 0.5, tolerance: 5 });
  const camada = L.featureGroup().addTo(mapa);

  function metros(valor) {
    if (valor < 1000) return numero.format(valor) + " m";
    return numero.format(Math.round(valor / 100) / 10) + " km";
  }

  function linha(pai, rotulo, texto) {
    const p = document.createElement("p");
    const forte = document.createElement("strong");
    forte.textContent = rotulo + ": ";
    p.appendChild(forte);
    p.appendChild(document.createTextNode(texto));
    pai.appendChild(p);
  }

  // O conteúdo vem dos portais: o texto entra sempre como texto, nunca como HTML.
  function conteudo(ponto) {
    const conjunto = conjuntos[ponto[3]];
    const caixa = document.createElement("div");
    caixa.className = "popup";
    const titulo = document.createElement("a");
    titulo.className = "popup-titulo";
    titulo.href = conjunto.pagina || conjunto.url_pagina;
    titulo.rel = "noopener";
    titulo.textContent = conjunto.titulo;
    caixa.appendChild(titulo);
    const portal = document.createElement("span");
    portal.className = "sub";
    portal.textContent = conjunto.portal_nome;
    caixa.appendChild(portal);
    linha(caixa, "Publicado", ponto[4] + " · " + ponto[5]);
    linha(caixa, "Achado no CNEFE", ponto[6] || "Não informado");
    let precisao = rotulos[ponto[2]];
    if (ponto[7] != null) precisao += " (desvio estimado de " + metros(ponto[7]) + ")";
    linha(caixa, "Precisão", precisao);
    if (ponto[8] != null) linha(caixa, "Coordenada publicada", "a " + metros(ponto[8]) + " deste ponto");
    return caixa;
  }

  // enquadrar: ajusta o zoom aos pontos visíveis; animar: com a animação de zoom do Leaflet.
  function desenhar(enquadrar, animar) {
    camada.clearLayers();
    const ativos = new Set(caixas.filter((c) => c.checked).map((c) => Number(c.value)));
    const portal = filtroPortal.value;
    const conjunto = filtroConjunto.value === "" ? null : Number(filtroConjunto.value);
    const porPrecisao = chaves.map(() => 0);
    let visiveis = 0;
    let selecionados = 0;
    for (const ponto of pontos) {
      if (conjunto !== null && ponto[3] !== conjunto) continue;
      if (portal && conjuntos[ponto[3]].portal !== portal) continue;
      porPrecisao[ponto[2]] += 1;
      selecionados += 1;
      if (!ativos.has(ponto[2])) continue;
      const marcador = L.circleMarker([ponto[0], ponto[1]], {
        renderer: renderizador, radius: 5, weight: 1, color: "#ffffff", opacity: 0.9,
        fillColor: cores[ponto[2]], fillOpacity: 0.85,
      });
      marcador.ponto = ponto;
      camada.addLayer(marcador);
      visiveis += 1;
    }
    // A legenda conta os pontos do portal e do conjunto escolhidos.
    document.querySelectorAll(".legenda-total").forEach((total) => {
      total.textContent = numero.format(porPrecisao[Number(total.dataset.precisao)]);
    });
    contagem.textContent = visiveis
      ? numero.format(visiveis) + " de " + numero.format(selecionados) + " pontos no mapa"
      : "Nenhum ponto com esses filtros";
    if (enquadrar && visiveis) {
      mapa.fitBounds(camada.getBounds(), { padding: [24, 24], maxZoom: 15, animate: animar });
    }
    lembrarFiltros();
  }

  function preencherConjuntos() {
    const portal = filtroPortal.value;
    const anterior = filtroConjunto.value;
    filtroConjunto.replaceChildren(new Option("Todos", ""));
    conjuntos
      .map((c, i) => [c, i])
      .filter(([c]) => !portal || c.portal === portal)
      .sort((a, b) => a[0].titulo.localeCompare(b[0].titulo, "pt-BR"))
      .forEach(([c, i]) => filtroConjunto.appendChild(new Option(c.titulo, String(i))));
    if (Array.from(filtroConjunto.options).some((o) => o.value === anterior)) filtroConjunto.value = anterior;
  }

  function lembrarFiltros() {
    const params = new URLSearchParams();
    if (filtroPortal.value) params.set("portal", filtroPortal.value);
    if (filtroConjunto.value !== "") {
      const c = conjuntos[Number(filtroConjunto.value)];
      params.set("conjunto", c.portal + ":" + c.conjunto_id);
    }
    history.replaceState(null, "", (params.toString() ? "?" + params : location.pathname) + location.hash);
  }

  camada.on("click", (evento) => {
    L.popup({ maxWidth: 320 }).setLatLng(evento.latlng).setContent(conteudo(evento.layer.ponto)).openOn(mapa);
  });
  filtroPortal.addEventListener("change", () => { preencherConjuntos(); desenhar(true, true); });
  filtroConjunto.addEventListener("change", () => desenhar(true, true));
  caixas.forEach((caixa) => caixa.addEventListener("change", () => desenhar(false, false)));

  fetch("dados/enderecos.json")
    .then((resposta) => resposta.json())
    .then((dados) => {
      conjuntos = dados.conjuntos.map((valores) => {
        const c = {};
        dados.campos_conjunto.forEach((campo, i) => { c[campo] = valores[i]; });
        return c;
      });
      pontos = dados.pontos;
      chaves = dados.precisoes;
      cores = chaves.map((chave) => cfg.cores[chave]);
      rotulos = chaves.map((chave) => cfg.precisoes[chave]);
      const pedido = new URLSearchParams(location.search);
      const escolhido = conjuntos.findIndex((c) => c.portal + ":" + c.conjunto_id === pedido.get("conjunto"));
      if (escolhido >= 0) filtroPortal.value = conjuntos[escolhido].portal;
      else if (pedido.get("portal")) filtroPortal.value = pedido.get("portal");
      preencherConjuntos();
      if (escolhido >= 0) filtroConjunto.value = String(escolhido);
      desenhar(true, false);
    })
    .catch(() => { contagem.textContent = "Não foi possível carregar os pontos do mapa."; });
})();
