// Tabela de conjuntos: filtros, busca, ordenação e paginação, tudo no navegador.
(function () {
  "use strict";
  const cfg = window.OBSERVATORIO;
  const POR_PAGINA = 50;
  const el = (id) => document.getElementById(id);
  const corpo = document.querySelector("#tabela-conjuntos tbody");
  const filtros = {
    busca: el("busca"), portal: el("filtro-portal"), situacao: el("filtro-situacao"),
    resultado: el("filtro-resultado"), ordem: el("ordem"),
  };
  let linhas = [];
  let pagina = 1;

  const numero = new Intl.NumberFormat("pt-BR");
  const semAcento = (texto) => (texto || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  const dataBR = (iso) => (iso ? iso.slice(8, 10) + "/" + iso.slice(5, 7) + "/" + iso.slice(0, 4) : "Não informado");

  function celula(conteudo, classe) {
    const td = document.createElement("td");
    if (classe) td.className = classe;
    if (conteudo instanceof Node) td.appendChild(conteudo); else td.textContent = conteudo;
    return td;
  }
  function link(texto, href) {
    if (!href) return document.createTextNode(texto);
    const a = document.createElement("a");
    a.href = href; a.textContent = texto; a.rel = "noopener";
    return a;
  }
  function selo(chave, rotulo) {
    const s = document.createElement("span");
    s.className = "selo selo-" + chave; s.textContent = rotulo;
    return s;
  }
  function comSub(principal, sub) {
    const frag = document.createDocumentFragment();
    frag.appendChild(principal instanceof Node ? principal : document.createTextNode(principal));
    if (sub) { const s = document.createElement("span"); s.className = "sub"; s.textContent = sub; frag.appendChild(s); }
    return frag;
  }

  function filtrar() {
    const termo = semAcento(filtros.busca.value.trim());
    const res = linhas.filter((l) =>
      (!filtros.portal.value || l.portal === filtros.portal.value) &&
      (!filtros.situacao.value || l.situacao === filtros.situacao.value) &&
      (!filtros.resultado.value || l.resultado === filtros.resultado.value) &&
      (!termo || l._busca.includes(termo)));
    const ordem = filtros.ordem.value;
    if (ordem === "titulo") res.sort((a, b) => a.titulo.localeCompare(b.titulo, "pt-BR"));
    else if (ordem === "recentes") res.sort((a, b) => (a.dias_sem_atualizacao ?? 1e9) - (b.dias_sem_atualizacao ?? 1e9));
    else res.sort((a, b) => (b.dias_sem_atualizacao ?? -1) - (a.dias_sem_atualizacao ?? -1));
    return res;
  }

  function desenhar() {
    const res = filtrar();
    const paginas = Math.max(1, Math.ceil(res.length / POR_PAGINA));
    pagina = Math.min(pagina, paginas);
    corpo.replaceChildren();
    for (const l of res.slice((pagina - 1) * POR_PAGINA, pagina * POR_PAGINA)) {
      const tr = document.createElement("tr");
      // O título leva à página do conjunto no observatório, que tem o histórico e o link para o portal.
      tr.appendChild(celula(comSub(link(l.titulo, l.pagina || l.url_pagina), l.organizacao)));
      tr.appendChild(celula(cfg.portais[l.portal] || l.portal));
      tr.appendChild(celula(l.periodicidade_rotulo));
      const dias = l.dias_sem_atualizacao == null ? "" : "há " + numero.format(l.dias_sem_atualizacao) + " dias";
      tr.appendChild(celula(comSub(dataBR(l.data_atualizacao), [dias, cfg.fontes[l.fonte_data]].filter(Boolean).join(" · "))));
      tr.appendChild(celula(selo(l.situacao, cfg.situacoes[l.situacao])));
      const arquivo = l.url_principal ? link(l.formato_principal || "arquivo", l.url_principal) : "Não informado";
      const res = selo(l.resultado, cfg.resultados[l.resultado]);
      const frag = document.createDocumentFragment();
      frag.appendChild(res); frag.appendChild(document.createTextNode(" "));
      frag.appendChild(arquivo instanceof Node ? arquivo : document.createTextNode(arquivo));
      if (l.detalhe) { const s = document.createElement("span"); s.className = "sub"; s.textContent = l.detalhe; frag.appendChild(s); }
      tr.appendChild(celula(frag));
      tr.appendChild(celula("★".repeat(l.estrelas) + "☆".repeat(3 - l.estrelas), "num"));
      corpo.appendChild(tr);
    }
    el("contagem").textContent = numero.format(res.length) + " de " + numero.format(linhas.length) + " conjuntos";
    el("pagina-atual").textContent = "Página " + pagina + " de " + paginas;
    el("anterior").disabled = pagina <= 1;
    el("proxima").disabled = pagina >= paginas;
    const params = new URLSearchParams();
    for (const chave of ["portal", "situacao", "resultado"]) if (filtros[chave].value) params.set(chave, filtros[chave].value);
    if (filtros.busca.value.trim()) params.set("busca", filtros.busca.value.trim());
    history.replaceState(null, "", params.toString() ? "?" + params : location.pathname);
  }

  const inicial = new URLSearchParams(location.search);
  for (const chave of ["portal", "situacao", "resultado", "busca"]) if (inicial.get(chave)) filtros[chave].value = inicial.get(chave);
  let espera;
  filtros.busca.addEventListener("input", () => { clearTimeout(espera); espera = setTimeout(() => { pagina = 1; desenhar(); }, 150); });
  for (const chave of ["portal", "situacao", "resultado", "ordem"]) filtros[chave].addEventListener("change", () => { pagina = 1; desenhar(); });
  el("anterior").addEventListener("click", () => { pagina -= 1; desenhar(); window.scrollTo({ top: 0 }); });
  el("proxima").addEventListener("click", () => { pagina += 1; desenhar(); window.scrollTo({ top: 0 }); });

  fetch("dados/conjuntos.json")
    .then((r) => r.json())
    .then((dados) => {
      linhas = dados.linhas.map((valores) => {
        const l = {};
        dados.campos.forEach((campo, i) => { l[campo] = valores[i]; });
        l._busca = semAcento(l.titulo + " " + l.organizacao);
        return l;
      });
      desenhar();
    })
    .catch(() => { el("contagem").textContent = "Não foi possível carregar os dados."; });
})();
