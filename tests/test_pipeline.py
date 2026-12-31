import datetime as dt

import requests

from observatorio import pipeline
from observatorio.config import Portal
from observatorio.lakehouse import Lakehouse

PORTAIS = [Portal("a", "Portal A", "Órgão A", "Federal", "https://a.gov.br"),
           Portal("b", "Portal B", "Órgão B", "Federal", "https://b.gov.br")]


def _pacote(identificador: str) -> dict:
    recurso = {"id": f"{identificador}-r", "url": f"https://x.gov.br/{identificador}.csv", "format": "CSV"}
    return {"id": identificador, "name": identificador, "title": f"Conjunto {identificador}", "license_id": "cc-by",
            "resources": [recurso]}


def _executar(tmp_path, monkeypatch, falhas: dict[str, int]) -> tuple[dict, list[str]]:
    """Roda o observatório sem rede: o portal "b" falha nas primeiras `falhas["b"]` tentativas."""
    chamadas: list[str] = []

    def coletar(portal, sessao):
        chamadas.append(portal.id)
        if chamadas.count(portal.id) <= falhas.get(portal.id, 0):
            raise requests.ConnectTimeout("o servidor não respondeu")
        return [_pacote(f"{portal.id}1"), _pacote(f"{portal.id}2")]

    monkeypatch.setattr(pipeline, "carregar_portais", lambda: PORTAIS)
    monkeypatch.setattr(pipeline.ckan, "coletar_pacotes", coletar)
    resumo = pipeline.executar(pipeline.Opcoes(lakehouse=tmp_path / "lakehouse", verificar=False,
                                               amostrar_enderecos=False, espera_nova_tentativa=0))
    return resumo, chamadas


def test_portal_que_falhou_e_coletado_de_novo(tmp_path, monkeypatch):
    resumo, chamadas = _executar(tmp_path, monkeypatch, {"b": 1})
    assert chamadas == ["a", "b", "b"]  # só o portal que falhou é tentado de novo
    assert resumo["portais"]["a"]["tentativas"] == 1
    assert resumo["portais"]["b"]["conjuntos"] == 2 and resumo["portais"]["b"]["tentativas"] == 2
    assert "erro" not in resumo["portais"]["b"]


def test_portal_que_falha_duas_vezes_fica_com_o_erro(tmp_path, monkeypatch):
    resumo, chamadas = _executar(tmp_path, monkeypatch, {"b": 2})
    assert chamadas == ["a", "b", "b"]
    assert resumo["portais"]["b"]["tentativas"] == 2 and "não respondeu" in resumo["portais"]["b"]["erro"]


def test_painel_com_uma_pagina_por_conjunto(tmp_path, monkeypatch):
    _executar(tmp_path, monkeypatch, {})
    historicos = pipeline._historicos(Lakehouse(tmp_path / "lakehouse"), PORTAIS, dt.datetime.now(dt.UTC))
    assert set(historicos) == {("a", "a1"), ("a", "a2"), ("b", "b1"), ("b", "b2")}
    assert [v["titulo"] for v in historicos[("a", "a1")]["versoes"]] == ["Conjunto a1"]
    assert [r["recurso_id"] for r in historicos[("a", "a1")]["recursos"]] == ["a1-r"]

    pipeline.regerar_painel(tmp_path / "lakehouse", tmp_path / "site")
    pagina = (tmp_path / "site" / "conjunto" / "a" / "a1.html").read_text(encoding="utf-8")
    assert "Conjunto a1" in pagina and "Primeira versão registrada pelo observatório" in pagina
    assert (tmp_path / "site" / "feed.xml").exists() and (tmp_path / "site" / "feed-b.xml").exists()
