import pytest
"""Testes do pipeline com fixtures no layout exato dos arquivos em lote da Câmara
(CSV UTF-8 com BOM, separador ';', aspas em todos os campos). Os dados são fictícios.

Rodar:  python -m pytest -q tests   (ou: python tests/test_pipeline.py)
"""
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", f"sqlite:///{_tmp}/teste.db")
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASSWORD"] = "senha-de-teste-123"
os.environ["SECRET_KEY"] = "teste"
os.environ["GEMINI_INTERVALO"] = "0"        # sem espera entre chamadas da IA nos testes
os.environ["AGENDA_AO_ACESSAR"] = "0"
os.environ["VOTACOES_AO_VIVO"] = "0"       # a tela de Votações não consulta a API ao vivo nos testes (salvo no teste próprio)
os.environ["VOTACOES_API"] = "0"           # a coleta de votações não completa pela API nos testes (salvo no teste próprio)
os.environ["SIMBOLICAS_REQUERIMENTOS"] = "0"  # as provisórias não listam requerimentos na API nos testes
os.environ["VOTACOES_PORTAL"] = "0"          # a atualização ao vivo não lê o portal da Câmara nos testes (salvo no teste próprio)
os.environ["CLIPPING_TRAMITACAO"] = "0"     # a coleta não lê tramitações na API da Câmara nos testes     # a tela da agenda não chama a API da Câmara nos testes
os.environ.pop("RAILWAY_ENVIRONMENT", None)
os.environ.pop("CEAP_REAJUSTES", None)
sys.path.insert(0, str(RAIZ))

import collector  # noqa: E402
import metrics  # noqa: E402
from db import engine, init_db  # noqa: E402
from sqlalchemy import text  # noqa: E402

V1, V2, V3, V_CCJ, V_SIMB, V6, V7 = ("2500001-10", "2500001-12", "2500002-3", "2500003-1", "2480001-50",
                                    "2500005-7", "2500006-2")


def _zip(nome_csv):
    caminho = os.path.join(_tmp, nome_csv + ".zip")
    with zipfile.ZipFile(caminho, "w") as z:
        z.write(FIX / nome_csv, nome_csv)
    return caminho


def _carregar():
    init_db()
    docs = (json.loads((FIX / "deputados_legislatura.json").read_text())["dados"],
            json.loads((FIX / "deputados_atual.json").read_text())["dados"])
    ler = lambda n: collector.ler_csv(str(FIX / n))  # noqa: E731
    with engine.begin() as c:
        collector.coletar_deputados(conn=c, docs=docs)
        collector.gravar_votacoes_ano(c, 2025, ler("votacoes-2025.csv"), ler("votacoesVotos-2025.csv"),
                                      ler("votacoesOrientacoes-2025.csv"), ler("votacoesProposicoes-2025.csv"),
                                      ler("votacoesObjetos-2025.csv"))
        for ano in (2023, 2025):
            collector.gravar_ceaps(c, ano, collector.parse_ceap_csv(collector.ler_csv(_zip(f"Ano-{ano}.csv"))))
        cad = {r[0] for r in c.execute(text("SELECT codigo FROM deputados"))}
        collector.gravar_processos_ano(c, 2025, ler("proposicoes-2025.csv"), ler("proposicoesAutores-2025.csv"), cad)
        collector.gravar_perfil(c, 101, json.loads((FIX / "deputado_101.json").read_text()),
                                json.loads((FIX / "deputado_101_orgaos.json").read_text()),
                                json.loads((FIX / "deputado_101_frentes.json").read_text())["dados"])
        collector.limpar_deputados_sem_atividade(c)
        collector.marcar_coleta(c)


_carregar()


def _anonimo():
    import app as painel
    return painel.app.test_client()


def _cliente():
    cli = _anonimo()
    html = cli.get("/login").get_data(as_text=True)
    tok = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    r = cli.post("/login", data={"_csrf": tok, "login": "admin", "senha": "senha-de-teste-123"})
    assert r.status_code == 302, "login falhou"
    return cli


def _q(sql, **p):
    with engine.connect() as c:
        return c.execute(text(sql), p).all()


# ---------------- coleta ----------------

def test_cadastro_de_deputados():
    deps = {r[0]: r for r in _q("SELECT codigo, nome, partido, uf, em_exercicio, foto FROM deputados")}
    assert 109 not in deps                       # fora de exercício e sem voto/despesa: removido
    assert deps[108][4] in (0, False)            # suplente que votou: fica, marcado como fora
    assert deps[101][4] in (1, True) and deps[103][2] == "PCdoB"
    assert deps[101][5].endswith("/bandep/101.jpg")
    assert _q("SELECT nome_completo FROM deputados WHERE codigo=101")[0][0] == "ANA MARIA DE TESTE OPOSIÇÃO"


def test_so_votacoes_nominais_do_plenario():
    ids = {r[0] for r in _q("SELECT id FROM votacoes")}
    assert ids == {V1, V2, V3, V6, V7}           # sem a da CCJC e sem a simbólica
    sim, nao, n = _q("SELECT SUM(CASE WHEN voto='SIM' THEN 1 ELSE 0 END), "
                     "SUM(CASE WHEN voto='NÃO' THEN 1 ELSE 0 END), COUNT(*) FROM votos WHERE votacao_id=:v", v=V1)[0]
    assert (sim, nao, n) == (3, 3, 8)            # linha repetida no arquivo não duplica o voto
    v = dict(_q("SELECT id, presidente FROM votacoes")).get(V1)
    assert v == "Elisa Presidente"               # "Artigo 17" = presidente da sessão


def test_proposicao_principal_da_votacao():
    sig, num, ano, disp = _q("SELECT sigla_materia, numero_materia, ano_materia, dispositivo FROM votacoes "
                             "WHERE id=:v", v=V2)[0]
    assert (sig, num, ano) == ("PL", 1087, 2025)  # a votação é de um REQ, mas a matéria é o PL
    assert disp == "REQ 456/2025"
    assert _q("SELECT sigla_materia FROM votacoes WHERE id=:v", v=V7)[0][0] == "MPV"


def test_etapa_da_votacao():
    et = dict(_q("SELECT id, etapa FROM votacoes"))
    assert et[V2] == "REQ 456/2025 — Requer a retirada de pauta do PL 1087/2025."   # objeto da votação
    assert et[V3].startswith("EMA 1 — Emenda Aglutinativa")
    assert et[V1] is None                                    # votou-se a própria matéria
    t = metrics.tipo_etapa
    assert t({"descricao_votacao": "Mantido o texto. Sim: 335"}) == "Destaque"
    assert t({"descricao_votacao": "Suprimido o texto. Sim: 307; não: 166"}) == "Destaque"
    assert t({"descricao_votacao": "Aprovada, em segundo turno, a Proposta de Emenda à Constituição"}) == "2º turno"
    assert t({"descricao_votacao": "Aprovada, em primeiro turno, a PEC, na forma da Emenda Aglutinativa"}) == "1º turno"
    assert t({"descricao_votacao": "Aprovada a preferência."}) == "Preferência"
    assert t({"descricao_votacao": "Rejeitado o Requerimento.", "etapa": et[V2]}) == "Retirada de pauta"
    assert t({"descricao_votacao": "Rejeitado o Requerimento."}) == "Requerimento"
    assert t({"descricao_votacao": "Altera o sistema tributário"}) == "Votação"   # 'sistema' não é 'EMA'
    assert t({"descricao_votacao": "Aprovado o Projeto de Lei nº 1.087"}) == "Texto principal"


def test_votacoes_agrupadas_por_proposicao():
    lista = metrics.lista_votacoes(metrics.Filtros())
    grupos = metrics.agrupar_votacoes(lista)
    pl = next(g for g in grupos if V1 in g["ids"])
    assert pl["ids"] == {V1, V2} and [v["id"] for v in pl["votacoes"]] == [V2, V1]   # cronológica
    assert len(grupos) == len(lista) - 1
    irmas = metrics.votacoes_da_proposicao(metrics.detalhe_votacao(V2)["votacao"])
    assert [x["id"] for x in irmas] == [V2, V1, V_SIMB]          # + a simbólica da mesma matéria
    assert [x["tipo_etapa"] for x in irmas] == ["Retirada de pauta", "Texto principal", "Urgência"]
    cli = _cliente()
    html = cli.get(f"/votacoes?id={V2}").get_data(as_text=True)
    assert "3 votações" in html and "Votações desta proposição" in html and "1 de 3" in html   # 2 nominais + 1 simbólica
    assert "Em votação</b>: REQ 456/2025" in html and "Retirada de pauta" in html
    html = cli.get(f"/votacoes?id={V7}").get_data(as_text=True)
    assert "Votações desta proposição" not in html                 # proposição com uma votação só


def test_orientacoes_normalizadas():
    oris = dict(_q("SELECT lideranca, voto FROM orientacoes WHERE votacao_id=:v", v=V2))
    assert oris["Governo"] == "NÃO" and oris["Oposição"] == "SIM"     # arquivo manda "GOVERNO"
    assert oris["Fdr PSOL-REDE"] == "LIVRE"                          # "Liberado"


def test_orientacao_que_vale_para_cada_partido():
    op = {p: (v, f) for p, v, f in _q("SELECT partido, voto, fonte FROM orientacoes_partido WHERE votacao_id=:v", v=V1)}
    assert op["PT"] == ("SIM", "PT")                                  # própria vence a federação
    assert op["PCdoB"] == ("SIM", "Fdr PT-PCdoB-PV")                  # sem orientação própria: federação
    assert op["MDB"] == ("SIM", "Bl MdbPsdRepPode")                   # bloco
    assert op["REPUBLICANOS"] == ("NÃO", "Republican")                # rótulo truncado, mais específico que o bloco
    assert op["PSOL"][1] == "Fdr PSOL-REDE"
    assert "AVANTE" not in op                                         # ninguém orientou pelo Avante aqui
    # bloco de nome truncado ("Bl PdtPsb...") ganha o Avante por dedução
    assert dict(_q("SELECT partido, fonte FROM orientacoes_partido WHERE votacao_id=:v", v=V6))["AVANTE"] == "Bl PdtPsb..."


def test_membros_bancada():
    p = {"PT", "PCdoB", "PV", "REPUBLICANOS", "SOLIDARIEDADE", "PODE", "UNIÃO"}
    assert collector.membros_bancada("Fdr PT-PCdoB-PV", p)[0] == {"PT", "PCdoB", "PV"}
    assert collector.membros_bancada("Solidaried", p)[0] == {"SOLIDARIEDADE"}
    assert collector.membros_bancada("Podemos", p)[0] == {"PODE"}
    assert collector.membros_bancada("Bl UniPpPsd...", p)[0] >= {"UNIÃO", "PP", "PSD"}
    assert collector.membros_bancada("Governo", p)[0] is None


# ---------------- cálculos ----------------

def test_governismo_oposicionismo():
    f = metrics.Filtros(opostas=True)                                 # só V1 e V2
    opo = {r["codigo"]: r for r in metrics.alinhamento("Oposição", f)}
    gov = {r["codigo"]: r for r in metrics.alinhamento("Governo", f)}
    assert (opo[101]["seguiu"], opo[101]["total"], opo[101]["pct"]) == (2, 2, 100.0)
    assert gov[101]["pct"] == 0.0 and gov[102]["pct"] == 100.0
    assert opo[107]["total"] == 1                                     # obstrução fica fora
    assert 105 not in opo                                             # Art. 17 fica fora
    assert gov[106]["total"] == 1                                     # abstenção fica fora
    todos = {r["codigo"]: r for r in metrics.alinhamento("Oposição", metrics.Filtros(opostas=False))}
    assert todos[101]["total"] == 5                                   # V3/V6/V7 entram sem o filtro
    r = metrics.resumo(metrics.Filtros())
    assert (r["votacoes"], r["com_ambas"], r["opostas"], r["nao_opostas"]) == (5, 5, 2, 1)


def test_filtros_partido_uf_e_agrupados():
    f = metrics.Filtros(partido="PL", opostas=False)
    assert {r["codigo"] for r in metrics.alinhamento("Oposição", f)} == {101, 108}
    assert {r["codigo"] for r in metrics.alinhamento("Governo", metrics.Filtros(uf="BA", opostas=False))} == {102}
    por_p = {d["chave"]: d for d in metrics.alinhamento_agrupado("partido", metrics.Filtros())}
    assert por_p["PL"]["opo"] == 100.0 and por_p["PT"]["gov"] == 100.0


def test_fidelidade_e_participacao():
    fid = {r["codigo"]: r for r in metrics.fidelidade(metrics.Filtros(opostas=False))}
    assert (fid[104]["seguiu"], fid[104]["total"]) == (2, 3)          # MDB: contra o bloco na V1
    assert (fid[107]["seguiu"], fid[107]["total"]) == (1, 2)          # Avante pelo bloco deduzido
    assert fid[103]["pct"] == 100.0                                   # PCdoB pela federação
    part = {r["codigo"]: r for r in metrics.participacao(metrics.Filtros())}
    assert part[105]["votou"] == 2                                    # Art. 17 conta presença
    assert part[108]["realizadas"] == 1                               # só votou na V1: denominador 1
    assert part[101]["pct"] == 100.0


def test_aba_votacoes():
    d = metrics.detalhe_votacao(V1)
    assert d["contagem"]["SIM"] == 3 and d["contagem"]["NÃO"] == 3 and d["contagem"]["OBSTRUÇÃO"] == 1
    assert d["gov"] == "SIM" and d["opo"] == "NÃO"
    assert [o["lideranca"] for o in d["orientacoes"][:3]] == ["Governo", "Oposição", "Minoria"]
    mdb = next(p for p in d["placar"] if p["partido"] == "MDB")
    assert mdb["orientacao"] == "SIM" and mdb["NÃO"] == 1
    assert {r["codigo"] for r in d["traidores"]} == {104}
    assert {v["id"] for v in metrics.lista_votacoes(metrics.Filtros(), "PL 1087")} == {V1, V2}
    assert {v["id"] for v in metrics.lista_votacoes(metrics.Filtros(), "retirada")} == {V2}
    assert metrics.lista_votacoes(metrics.Filtros(), "inexistentexyz") == []
    cli = _cliente()
    html = cli.get("/votacoes").get_data(as_text=True)
    assert "MPV 1300/2025" in html and "Votos nominais" in html       # padrão = mais recente
    html = cli.get(f"/votacoes?id={V2}").get_data(as_text=True)
    assert "PL 1087/2025" in html and "REQ 456/2025" in html and "rejeitada" in html
    assert cli.get("/votacoes?busca=1087/2025").status_code == 200
    assert cli.get("/votacoes?id=999-1").status_code == 200


def test_relatorio_pdf_da_proposicao():
    import proposicao_pdf
    d = proposicao_pdf.dados(vid=V2)                     # pela votação: acha a proposição
    assert d["ident"] == "PL 1087/2025" and d["pid"] == 2480001
    assert {x["votacao"]["id"] for x in d["votacoes"]} == {V1, V2, V_SIMB}       # + a simbólica
    assert [x["votacao"]["id"] for x in d["votacoes"]] == [V2, V1, V_SIMB]      # ordem cronológica
    pdf = proposicao_pdf.gerar(d)
    assert pdf[:4] == b"%PDF" and len(pdf) > 3000
    cli = _cliente()
    r = cli.get("/proposicao/relatorio.pdf?id=2480001")
    assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data[:4] == b"%PDF"
    assert "relatorio-pl-1087-2025-" in r.headers["Content-Disposition"]          # + hora: arquivo sempre novo
    assert "no-store" in r.headers["Cache-Control"]
    assert cli.get(f"/proposicao/relatorio.pdf?vid={V1}").status_code == 200
    assert cli.get("/proposicao/relatorio.pdf?id=1").status_code == 404
    assert cli.get("/proposicao/relatorio.pdf").status_code == 404
    assert "/proposicao/relatorio.pdf?vid=" in cli.get(f"/votacoes?id={V1}").get_data(as_text=True)



_XML_OBJ = """<?xml version="1.0" encoding="utf-8"?>
<proposicao><Sigla>PL</Sigla><Numero>1087</Numero><Ano>2025</Ano><Votacoes>
<Votacao Resumo="Rejeitado o Requerimento de retirada de pauta. Sim: 2; Não: 3." Data="11/3/2025" Hora="18:01"
  ObjVotacao="REQUERIMENTO DE RETIRADA DE PAUTA" codSessao="1"><votos/></Votacao>
<Votacao Resumo="Mantido o texto. Sim: 3; Não: 3." Data="11/3/2025" Hora="19:38"
  ObjVotacao="DTQ 7 - FDR PSOL-REDE - EMENDA DE PLENÁRIO Nº 38" codSessao="1"><votos/></Votacao>
</Votacoes></proposicao>"""


def test_objeto_da_votacao_no_relatorio(monkeypatch):
    import objeto_votacao as ov
    import proposicao_pdf
    from db import engine, votacoes_objeto, meta
    with engine.begin() as c:
        c.execute(votacoes_objeto.delete())
        c.execute(meta.delete().where(meta.c.chave.like("objvot:%")))
    chamadas = []
    monkeypatch.setattr(ov, "_baixar", lambda *a: chamadas.append(a) or _XML_OBJ.encode())
    d = proposicao_pdf.dados(vid=V2)
    vs = {x["votacao"]["id"]: x["votacao"] for x in d["votacoes"]}
    assert chamadas == [("PL", 1087, 2025)]
    assert vs[V2]["rotulo"] == "Requerimento de retirada de pauta"           # casado pelo resumo
    assert vs[V1]["rotulo"] == "Destaque nº 7"                               # casado pelo placar (3 × 3)
    assert vs[V1]["dtq_autoria"] == "Federação PSOL-REDE" and vs[V1]["dtq_objeto"] == "Emenda de Plenário nº 38"
    assert proposicao_pdf.gerar(d)[:4] == b"%PDF"
    proposicao_pdf.dados(vid=V2)                                             # já guardado: não busca de novo
    assert len(chamadas) == 1


def test_relatorio_sintetico():
    import sintese_pdf as sp
    from datetime import datetime as D
    assert sp.datas_extenso([D(2026, 11, 23, 20), D(2026, 11, 24, 0, 12)]) == "23 E 24 DE NOVEMBRO DE 2026"
    v = {"tipo_etapa": "Destaque", "dtq_numero": "4", "dtq_autoria": "AVANTE", "dtq_objeto": "Art. 6º-f do projeto",
         "descricao_votacao": "Mantido o texto. Sim: 333", "aprovacao": True}
    assert sp.rotulo_curto(v) == "Destaque 4 · Avante · Art. 6º-F" and sp.resultado_curto(v) == "Texto mantido"
    v = {"tipo_etapa": "Destaque", "dtq_numero": "9", "dtq_autoria": "PL", "dtq_objeto": "Emenda de Plenário nº 23",
         "descricao_votacao": "Rejeitada a Emenda de Plenário nº 23.", "aprovacao": False}
    assert sp.rotulo_curto(v) == "Destaque 9 · PL · Emenda 23" and sp.resultado_curto(v) == "Emenda rejeitada"
    assert sp.rotulo_curto({"tipo_etapa": "Requerimento", "rotulo": "Requerimento de adiamento da discussão"}) \
        == "Adiamento da discussão"
    assert sp.resultado_curto({"tipo_etapa": "Urgência", "aprovacao": True}) == "Aprovada"
    cli = _cliente()
    r = cli.get(f"/proposicao/relatorio.pdf?vid={V1}&modo=sintetico")
    assert r.status_code == 200 and r.data[:4] == b"%PDF" and "resumo-pl-1087-2025-" in r.headers["Content-Disposition"]
    html = cli.get(f"/votacoes?id={V1}").get_data(as_text=True)
    assert "modo=sintetico" in html and "Completo" in html

def test_simbolicas_e_pdf_em_lote():
    import lote_pdf
    import metrics
    import proposicao_pdf
    assert {r[0] for r in _q("SELECT id FROM votacoes_simbolicas")} == {V_SIMB}
    import collector
    from db import engine
    simb = {"2480001-40": {"id": "2480001-40", "proposicao_id": 2490456, "sigla_materia": "REQ"},   # ligada ao REQ
            "2999999-3": {"id": "2999999-3", "proposicao_id": None, "sigla_materia": None}}
    orig = collector.get_json
    collector.get_json = lambda c: {"dados": {"siglaTipo": "MPV", "numero": 1383, "ano": 2026, "ementa": "Crédito"}} \
        if c == "/proposicoes/2999999" else None
    try:
        with engine.connect() as c:
            collector._materia_da_simbolica(c, simb)
    finally:
        collector.get_json = orig
    assert (simb["2480001-40"]["proposicao_id"], simb["2480001-40"]["sigla_materia"]) == (2480001, "PL")
    assert (simb["2999999-3"]["sigla_materia"], simb["2999999-3"]["numero_materia"]) == ("MPV", 1383)
    assert V_SIMB not in {r[0] for r in _q("SELECT id FROM votacoes")}
    d = proposicao_pdf.dados(pid=2480001, buscar=False)
    vs = [x["votacao"]["id"] for x in d["votacoes"]]
    assert V_SIMB in vs and vs[-1] == V_SIMB                       # em ordem cronológica, junto das nominais
    simb = next(x for x in d["votacoes"] if x["votacao"]["id"] == V_SIMB)
    assert simb["simbolica"] and simb["votacao"]["tipo_etapa"] == "Urgência"
    assert proposicao_pdf.gerar(d)[:4] == b"%PDF"
    import sintese_pdf
    assert sintese_pdf.titulo_quadro(d["votacoes"]) == "2 votações nominais e 1 simbólica"
    assert sintese_pdf.gerar(d)[:4] == b"%PDF"
    from datetime import date
    d = proposicao_pdf.dados(pid=2480001, inicio=date(2025, 5, 1), fim=date(2025, 5, 31), buscar=False)
    assert [x["votacao"]["id"] for x in d["votacoes"]] == [V_SIMB]   # só as do período
    f = metrics.Filtros(opostas=False)
    mats = lote_pdf.materias(f, "1087")
    assert len(mats) == 1 and mats[0][0] == 2480001
    cli = _cliente()
    for modo in ("completo", "sintetico"):
        r = cli.get(f"/votacoes/relatorio.pdf?busca=&inicio=&fim=&sigla=&modo={modo}")
        assert r.status_code == 200 and r.data[:4] == b"%PDF"
    r = cli.get("/votacoes/relatorio.pdf?inicio=2025-05-01&fim=2025-05-31&modo=sintetico")
    assert r.status_code == 200 and "2025-05-01-2025-05-31" in r.headers["Content-Disposition"]
    assert cli.get("/votacoes/relatorio.pdf?busca=inexistentexyz").status_code == 404
    from pypdf import PdfReader
    import io as _io
    r = cli.get("/votacoes/relatorio.pdf?modo=sintetico")
    pdf = PdfReader(_io.BytesIO(r.data))
    assert len(pdf.pages) < len(lote_pdf.materias(metrics.Filtros(opostas=False)))   # uma abaixo da outra
    assert len(pdf.outline) == len(lote_pdf.materias(metrics.Filtros(opostas=False)))
    assert "votacoes/relatorio.pdf" in cli.get("/votacoes").get_data(as_text=True)

def test_simbolicas_na_aba_votacoes():
    import metrics
    lista = metrics.lista_votacoes(metrics.Filtros(opostas=False), "1087", simbolicas=True)
    assert {v["id"] for v in lista} == {V1, V2, V_SIMB}
    g = metrics.agrupar_votacoes(lista)[0]
    assert len(g["votacoes"]) == 3 and not g["padrao"].get("simbolica")      # abre numa nominal
    cli = _cliente()
    html = cli.get("/votacoes?busca=1087").get_data(as_text=True)
    assert "3 votações" in html and "simbólica" in html
    html = cli.get(f"/votacoes?busca=1087&id={V_SIMB}").get_data(as_text=True)
    assert "Votação simbólica" in html and "Votos nominais" not in html and "Urgência" in html
    html = cli.get(f"/votacoes?id={V1}").get_data(as_text=True)
    assert "(simbólica)" in html                                              # no seletor de etapas

def test_resumo_de_plenario_titulo_e_balanco():
    import sintese_pdf as sp
    from datetime import date
    assert sp.intervalo_extenso(date(2026, 11, 17), date(2026, 11, 21)) == "17 A 21 DE NOVEMBRO DE 2026"
    assert sp.intervalo_extenso(date(2026, 11, 17), date(2026, 11, 17)) == "17 DE NOVEMBRO DE 2026"
    assert sp.intervalo_extenso(date(2026, 10, 30), date(2026, 11, 4)) == "30 DE OUTUBRO A 4 DE NOVEMBRO DE 2026"
    def vt(tipo, aprov, simb):
        return {"votacao": {"tipo_etapa": tipo, "aprovacao": aprov}, "simbolica": simb}
    lista = [{"votacoes": [vt("Requerimento", True, True), vt("Texto principal", True, False)]},
             {"votacoes": [vt("Texto principal", True, True), vt("Redação final", True, True)]},
             {"votacoes": [vt("Redação final", True, True)]},
             {"votacoes": [vt("Texto principal", False, False)]},
             {"votacoes": [vt("Urgência", True, True)]}]
    b = sp.balanco(lista)
    assert (b["materias"], b["apr_nominal"], b["apr_simbolica"], b["rejeitadas"], b["urgencias"], b["outras"]) == \
        (5, 1, 2, 1, 1, 0)                                  # a só com urgência aprovada tem casa própria
    assert (b["vot_nominais"], b["vot_simbolicas"]) == (2, 5)

def test_complemento_sem_o_servico():
    import objeto_votacao as ov
    r = ov.descrever({"tipo_etapa": "Requerimento", "descricao_votacao":
                      "Aprovado o requerimento nº 4504/2026, Do Sr. Paulo Pimenta e outros, que solicita urgência "
                      "(art. 155) para o PLP 299/2026. Sim: 318; Não: 135."})
    assert r["rotulo"] == "Requerimento nº 4504/2026 (Dep. Paulo Pimenta e outros)"
    assert r["complemento"] == "Pede urgência (art. 155) para o PLP 299/2026"
    r = ov.descrever({"tipo_etapa": "Requerimento", "objeto": "REQUERIMENTO DE ADIAMENTO DA DISCUSSÃO"})
    assert r["rotulo"] == "Requerimento de adiamento da discussão"
    r = ov.descrever({"tipo_etapa": "Destaque", "objeto": "DTQ 8 - PL - ART. 2º DO PROJETO DE LEI COMPLEMENTAR Nº 299/2026"})
    assert (r["dtq_numero"], r["dtq_autoria"]) == ("8", "PL") and r["dtq_objeto"].startswith("Art. 2º do projeto")
    r = ov.descrever({"tipo_etapa": "Destaque", "etapa": "DTQ 3 — Destaque para votação em separado"})
    assert r["rotulo"] == "Destaque nº 3"

# ---------------- cota ----------------

def test_tetos_ceap():
    import cota
    assert cota.teto_mensal("DF", 2023, 6) == 36582.46
    assert cota.teto_mensal("RR", 2025, 12) == 51406.33
    assert cota.teto_mensal("RR", 2023, 1) == round(51406.33 - 5793.80, 2)       # antes de fev/2023
    assert cota.teto_mensal("RR", 2026, 3) == round(51406.33 * 1.1375, 2)        # ~R$ 58,4 mil
    assert cota.teto_mensal("RR", 2026, 2) == 51406.33


def test_ceap_e_cota():
    import paineis
    linhas = _q("SELECT codigo_deputado, ano, mes, valor FROM despesas ORDER BY ano, mes")
    assert all(cod in (101, 102) for cod, *_ in linhas)                # sem a liderança
    assert (101, 2023, 1, 300.0) not in linhas                         # jan/2023 = legislatura anterior
    d = paineis.cota_deputado(101)
    assert d["total"]["gasto"] == round(200 + 15000 + 1234.56 + 2765.94 - 500, 2)
    r23 = next(r for r in d["resumo"] if r["ano"] == 2023)
    assert r23["meses"] == 11                                          # fev a dez/2023
    r25 = next(r for r in d["resumo"] if r["ano"] == 2025)
    assert r25["meses"] == 12 and r25["disponivel"] == round(12 * 42837.33, 2)
    assert d["categorias"][0]["tipo"] == "DIVULGAÇÃO DA ATIVIDADE PARLAMENTAR"
    rk = {x["codigo"]: x for x in paineis.ranking_economia()}
    assert rk[101]["gasto"] == d["total"]["gasto"] and rk[101]["disponivel"] == d["total"]["disponivel"]
    # plano B: API por deputado
    api = collector.parse_ceap_api(101, "Ana", [{"ano": 2025, "mes": 7, "tipoDespesa": "COMBUSTÍVEIS.",
                                                 "valorLiquido": 99.9, "dataDocumento": "2025-07-01T00:00:00",
                                                 "nomeFornecedor": "POSTO"}])
    assert api[0]["valor"] == 99.9 and api[0]["tipo"] == "COMBUSTÍVEIS"


# ---------------- proposições e perfil ----------------

def test_proposicoes():
    import paineis
    p = paineis.proposicoes(101)
    assert p["total"] == 4 and p["principal"] == 3       # PEC 45 é do Bruno; EMC fica fora; apoio não conta
    assert p["normas"] == 1 and p["tramitando"] == 2
    assert p["projetos"] == 3                            # PL, PEC, PDL (REQ não conta)
    assert paineis.proposicoes(101, papel="coautor")["total"] == 1
    assert paineis.proposicoes(101, situacao="norma")["itens"][0]["identificacao"] == "PL 1087/2025"
    assert paineis.proposicoes(101, busca="decreto")["total"] == 1
    assert paineis.proposicoes(106)["total"] == 1
    assert not _q("SELECT id FROM processos WHERE id IN (2440099, 2440200)")   # emenda e PL do Senado
    rk = paineis.ranking_proposicoes()
    assert rk[0]["codigo"] == 101 and rk[0]["n"] == 2    # PL + PDL como 1º autor
    # o cartão do perfil usa o mesmo critério do ranking
    pr = paineis.proposicoes(101)
    assert pr["projetos_autor"] == rk[0]["n"] and pr["normas_autor"] == (rk[0]["normas"] or 0)
    todas = {r["codigo"]: r["n"] for r in paineis.ranking_proposicoes(so_projetos=False)}
    assert todas[101] == pr["principal"]                 # inclui o REQ


def test_proposicoes_regime_orgao_relatoria():
    import paineis
    # regime, órgão e relator atual vêm do arquivo de proposições
    r = _q("SELECT regime, orgao, relator_id FROM processos WHERE id = 2440210")[0]
    assert tuple(r) == ("Urgência (Art. 155, RICD)", "CESPO", 101)
    # relator atual: a Ana relata o PL do Fábio (ela só apoiou, não é autora)
    rel = paineis.proposicoes(101, papel="relator")
    assert rel["total"] == 1 and rel["itens"][0]["identificacao"] == "PL 2100/2025"
    assert rel["itens"][0]["papel"] == "relator" and rel["urgentes"] == 1
    # Bruno: 1º autor da PEC e relator dela
    tudo = paineis.proposicoes(102, papel="todos")
    pec = next(i for i in tudo["itens"] if i["identificacao"] == "PEC 45/2025")
    assert pec["papel"] == "1º autor e relator" and pec["grupo_regime"] == "especial"
    assert paineis.proposicoes(101, papel="todos")["total"] == 5            # 4 de autoria + 1 relatoria
    # autoria continua igual (relatoria não entra) e o relator aparece no item
    assert paineis.proposicoes(101)["total"] == 4
    assert paineis.proposicoes(106)["itens"][0]["relator_nome"] == "Ana Oposição"
    # filtros novos
    assert paineis.proposicoes(106, regime="urgencia")["total"] == 1
    assert paineis.proposicoes(101, regime="urgencia")["total"] == 0
    assert paineis.proposicoes(106, orgao="CESPO")["total"] == 1
    sit = "Aguardando Parecer do Relator na Comissão de Esporte (CESPO)"
    assert paineis.proposicoes(106, sit=sit)["total"] == 1
    assert paineis.proposicoes(106, busca="fábio")["total"] == 1             # busca também na autoria
    assert paineis.proposicoes(101, ordem="urgencia", papel="todos")["itens"][0]["identificacao"] == "PL 2100/2025"
    assert paineis.proposicoes(101, limite=None)["total"] == len(paineis.proposicoes(101, limite=None)["itens"])
    opc = paineis.opcoes_proposicoes(101)
    assert opc["n_relator"] == 1 and "CESPO" in opc["orgaos"] and sit in opc["situacoes"]


def test_proposicoes_tela_e_exportacao():
    import io
    from openpyxl import load_workbook
    cli = _cliente()
    html = cli.get("/proposicoes?deputado=101&papel=relator").get_data(as_text=True)
    assert "PL 2100/2025" in html and "Urgência" in html and "Relatoria" in html and "Exportar" in html
    html = cli.get("/proposicoes?deputado=106").get_data(as_text=True)
    assert "Relator: Ana Oposição" in html and "CESPO" in html
    assert cli.get("/proposicoes?deputado=101&regime=urgencia&sit=x&orgao=PLEN&ordem=urgencia").status_code == 200
    r = cli.get("/proposicoes/exportar?deputado=101&papel=todos")
    assert r.status_code == 200 and "attachment" in r.headers["Content-Disposition"]
    assert r.headers["Content-Disposition"].endswith('.xlsx"')
    ws = load_workbook(io.BytesIO(r.data)).active
    assert ws["A4"].value == "Proposição" and ws.max_row == 4 + 5
    assert "Ana Oposição" in ws["A1"].value and "Autor, coautor ou relator" in ws["A1"].value
    linhas = {ws.cell(row=i, column=1).value: i for i in range(5, ws.max_row + 1)}
    assert ws.cell(row=linhas["PL 2100/2025"], column=6).value == "relator"
    r = cli.get("/proposicoes/exportar?deputado=101&formato=csv&regime=urgencia&papel=relator")
    txt = r.data.decode("utf-8-sig")
    assert r.mimetype == "text/csv" and txt.startswith("Proposição;") and "PL 2100/2025" in txt
    assert len(txt.strip().splitlines()) == 2


def test_perfil():
    import paineis
    pf = paineis.perfil(101)
    b = pf["basicos"]
    assert b["naturalidade"] == "Campinas" and b["idade"] and b["endereco"] == "Gabinete 512, Anexo 4, 5º andar"
    assert pf["telefones"] == ["(61) 3215-5512"]
    siglas = {c["sigla"] for c in pf["comissoes"]}
    assert "CCJC" in siglas and "CFT" not in siglas                         # encerradas ficam fora
    assert {c["cargo"] for c in pf["cargos"]} == {"Presidente", "1º Vice-Presidente"}
    assert pf["frentes"] == 2                                               # só da 57ª
    ind = paineis.indicadores_deputado(101)
    assert ind["opo"] == 100.0 and ind["participacao"] == 100.0


# ---------------- páginas e segurança ----------------

def test_paginas_renderizam():
    cli = _cliente()
    for url in ["/orientacoes", "/orientacoes?opostas=0", "/orientacoes?partido=PL&opostas=0&opostas=1",
                "/rankings", "/rankings?uf=SP", "/rankings?tipo_prop=todas&uf=SP", "/perfil", "/perfil?deputado=101", "/perfil?deputado=108",
                "/perfil?deputado=999999", "/proposicoes?deputado=101",
                "/proposicoes?deputado=101&papel=autor&situacao=norma", "/cota?deputado=101",
                "/cota?deputado=101&ano=2025", "/cota?deputado=108", "/conta", "/usuarios", "/saude"]:
        r = cli.get(url)
        assert r.status_code == 200, url
    html = cli.get("/orientacoes").get_data(as_text=True)
    assert "Ana Oposição" in html and "Painel da Câmara" in html and "deputados" in html
    html = cli.get("/cota?deputado=101").get_data(as_text=True)
    assert "GRAFICA EXEMPLO LTDA" in html and "R$ 15.000,00" in html
    html = cli.get("/proposicoes?deputado=101").get_data(as_text=True)
    assert "PL 1087/2025" in html and "Transformado em Norma" in html
    html = cli.get("/perfil?deputado=101").get_data(as_text=True)
    assert "Campinas" in html and "camara.leg.br" in html and "Presidente" in html
    html = cli.get("/rankings").get_data(as_text=True)
    assert "Deputado(a)" in html and "Senador" not in html and "Apresentação de projetos" in html
    html = cli.get("/rankings?tipo_prop=todas").get_data(as_text=True)
    assert "Proposições apresentadas" in html and 'name="tipo_prop" value="todas"' in html
    html = cli.get("/perfil?deputado=101").get_data(as_text=True)
    assert "Projetos como 1º autor" in html and "proposições no total" in html
    assert cli.get("/inexistente").status_code == 404
    assert _anonimo().post("/api/coletar").status_code == 403


def test_login_obrigatorio_e_seguranca():
    anon = _anonimo()
    for url in ["/", "/orientacoes", "/perfil", "/cota", "/usuarios"]:
        r = anon.get(url)
        assert r.status_code == 302 and "/login" in r.headers["Location"], url
    assert anon.get("/saude").status_code == 200
    for est in ("style.css", "favicon.svg", "plenario.svg"):
        assert anon.get(f"/static/{est}").status_code == 200
    assert anon.get("/static/app.py").status_code == 404
    r = anon.post("/login", data={"login": "admin", "senha": "senha-de-teste-123"})
    assert r.status_code == 200 and "novamente" in r.get_data(as_text=True)   # sem CSRF não entra
    html = anon.get("/login").get_data(as_text=True)
    assert "plenario.svg" in html and "Painel da Câmara" in html
    tok = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    r = anon.post("/login", data={"_csrf": tok, "login": "admin", "senha": "errada"})
    assert "inválidos" in r.get_data(as_text=True)
    r = anon.post("/login", data={"_csrf": tok, "login": "admin", "senha": "senha-de-teste-123",
                                  "proximo": "https://site-malicioso.com"})
    assert r.headers["Location"].endswith("/") or "orientacoes" in r.headers["Location"]


def test_gestao_de_usuarios():
    cli = _cliente()
    html = cli.get("/usuarios").get_data(as_text=True)
    tok = re.search(r'name="_csrf" value="([^"]+)"', html).group(1)
    cli.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "Assessor",
                                "nome": "Assessor", "senha": "outra-senha-1"})
    assert "assessor" in cli.get("/usuarios").get_data(as_text=True)
    c2 = _anonimo()
    t2 = re.search(r'name="_csrf" value="([^"]+)"', c2.get("/login").get_data(as_text=True)).group(1)
    assert c2.post("/login", data={"_csrf": t2, "login": "assessor", "senha": "outra-senha-1"}).status_code == 302
    assert c2.get("/orientacoes").status_code == 200
    assert c2.get("/usuarios").status_code == 403
    uid = _q("SELECT id FROM usuarios WHERE login='assessor'")[0][0]
    cli.post("/usuarios", data={"_csrf": tok, "acao": "alternar", "id": uid})
    assert c2.get("/orientacoes").status_code == 302            # desativado perde a sessão na hora


# ---------------- robustez da coleta ----------------

def test_coleta_recupera_anos_que_falharam():
    """Se o servidor da Câmara cair num ano, os demais seguem e o ano fica pendente para a próxima coleta."""
    falhar = {2024}
    original = collector.baixar

    def fake(url):
        ano = int(re.search(r"-(\d{4})\.csv", url).group(1))
        if ano in falhar:
            raise RuntimeError("HTTP 503")
        if ano == 2026:
            return None                                          # arquivo ainda não publicado
        nome = url.rsplit("/", 1)[1]
        destino = os.path.join(_tmp, "baixado-" + nome)
        Path(destino).write_bytes((FIX / nome).read_bytes())
        return destino
    collector.baixar = fake
    try:
        collector.coletar_votacoes([2024, 2025, 2026])
        assert collector._anos_pendentes("votacoes_anos_pendentes") == {2024}
        assert len(_q("SELECT id FROM votacoes")) == 5           # 2025 recarregado sem duplicar
        falhar.clear()
        orig_fix = FIX / "votacoes-2024.csv"
        try:   # na coleta seguinte 2024 volta (aqui: arquivo vazio de cabeçalho)
            orig_fix.write_text((FIX / "votacoes-2025.csv").read_text(encoding="utf-8-sig").splitlines()[0] + "\n",
                                encoding="utf-8-sig")
            for n in ("votacoesVotos", "votacoesOrientacoes", "votacoesProposicoes"):
                (FIX / f"{n}-2024.csv").write_text((FIX / f"{n}-2025.csv").read_text(encoding="utf-8-sig")
                                                   .splitlines()[0] + "\n", encoding="utf-8-sig")
            collector.coletar_votacoes([2025])
            assert collector._anos_pendentes("votacoes_anos_pendentes") == set()
        finally:
            for n in ("votacoes", "votacoesVotos", "votacoesOrientacoes", "votacoesProposicoes", "votacoesObjetos"):
                (FIX / f"{n}-2024.csv").unlink(missing_ok=True)
    finally:
        collector.baixar = original
    assert len(_q("SELECT id FROM votacoes")) == 5


def test_votacoes_completadas_pela_api_e_orientacoes_preservadas():
    """Arquivo anual atrasado: as votações do Plenário depois da última data dele vêm da API.
    Arquivo de orientações vazio: as orientações já gravadas não são apagadas."""
    from datetime import date as _date
    original, orig_pag, orig_get = collector.baixar, collector.paginado, collector.get_json
    pedidos = []

    def fake_baixar(url):
        nome = url.rsplit("/", 1)[1]
        destino = os.path.join(_tmp, "api-" + nome)
        if "votacoesOrientacoes" in nome:   # arquivo de orientações veio só com o cabeçalho
            Path(destino).write_text((FIX / nome).read_text(encoding="utf-8-sig").splitlines()[0] + "\n",
                                     encoding="utf-8-sig")
        else:
            Path(destino).write_bytes((FIX / nome).read_bytes())
        return destino

    nova = "2655570-39"
    def fake_pag(caminho, limite_paginas=200):
        pedidos.append(caminho)
        if caminho.startswith("/votacoes?"):
            return [{"id": nova, "siglaOrgao": "PLEN", "data": "2025-11-23"},
                    {"id": "2655570-26", "siglaOrgao": "CCP", "data": "2025-11-23"},
                    {"id": "2655570-34", "siglaOrgao": "PLEN", "data": "2025-11-23"}]   # simbólica
        if caminho == f"/votacoes/{nova}/votos":
            return [{"tipoVoto": "Sim", "deputado_": {"id": 101, "nome": "Ana Oposição", "siglaPartido": "PL", "siglaUf": "SP"}},
                    {"tipoVoto": "Não", "deputado_": {"id": 102, "nome": "Bruno", "siglaPartido": "PT", "siglaUf": "BA"}},
                    {"tipoVoto": "Abstenção", "deputado_": {"id": 103, "nome": "Carla", "siglaPartido": "PSD", "siglaUf": "MG"}}]
        return []

    def fake_get(caminho):
        if caminho == f"/votacoes/{nova}":
            return {"dados": {"id": nova, "siglaOrgao": "PLEN", "data": "2025-11-23",
                              "dataHoraRegistro": "2025-11-23T21:10:00", "aprovacao": 1,
                              "descricao": "Aprovado o Projeto de Lei Complementar nº 299, de 2026, ressalvados os destaques.",
                              "proposicoesAfetadas": [{"id": 2655570, "siglaTipo": "PLP", "numero": 299, "ano": 2026,
                                                       "ementa": "Dispõe sobre ..."}],
                              "objetosPossiveis": [{"id": 2655570, "siglaTipo": "PLP", "numero": 299, "ano": 2026,
                                                    "ementa": "Dispõe sobre ..."}],
                              "ultimaAberturaVotacao": {"descricao": "Votação do texto-base"},
                              "ultimaApresentacaoProposicao": {}}}
        if caminho == f"/votacoes/{nova}/orientacoes":
            return {"dados": [{"siglaPartidoBloco": "Governo", "orientacaoVoto": "Não", "codTipoLideranca": "G"},
                              {"siglaPartidoBloco": "PL", "orientacaoVoto": "Sim", "codTipoLideranca": "P"}]}
        return None

    collector.baixar, collector.paginado, collector.get_json = fake_baixar, fake_pag, fake_get
    collector.VOTACOES_API = True
    antes = len(_q("SELECT * FROM orientacoes"))
    try:
        collector.coletar_votacoes([2025])
    finally:
        collector.baixar, collector.paginado, collector.get_json = original, orig_pag, orig_get
        collector.VOTACOES_API = False
    assert antes > 0
    ids = {r[0] for r in _q("SELECT id FROM votacoes")}
    assert nova in ids and "2655570-26" not in ids and "2655570-34" not in ids
    v = _q(f"SELECT sigla_materia, numero_materia, qtd_sim, qtd_nao, qtd_abstencao, aprovacao FROM votacoes WHERE id='{nova}'")[0]
    assert tuple(v[:5]) == ("PLP", 299, 1, 1, 1) and v[5] in (1, True)
    assert len(_q(f"SELECT * FROM votos WHERE votacao_id='{nova}'")) == 3
    assert {(r[0], r[1]) for r in _q(f"SELECT lideranca, voto FROM orientacoes WHERE votacao_id='{nova}'")} == \
        {("Governo", "NÃO"), ("PL", "SIM")}
    # as orientações das votações do arquivo continuam lá, mesmo com o arquivo de orientações vazio
    assert len(_q("SELECT * FROM orientacoes")) == antes + 2
    # a API foi consultada a partir da última data do arquivo, não do começo do ano
    assert any(p.startswith("/votacoes?dataInicio=2025-06-10") for p in pedidos)
    with engine.begin() as c:   # volta ao estado das fixtures para os próximos testes
        _recarregar_votacoes_fixture(c)


def _recarregar_votacoes_fixture(c):
    ler = lambda n: collector.ler_csv(str(FIX / n))  # noqa: E731
    collector.gravar_votacoes_ano(c, 2025, ler("votacoes-2025.csv"), ler("votacoesVotos-2025.csv"),
                                  ler("votacoesOrientacoes-2025.csv"), ler("votacoesProposicoes-2025.csv"),
                                  ler("votacoesObjetos-2025.csv"))


def test_anos_da_rotina():
    from datetime import date as d
    assert collector.anos_rotina(d(2026, 10, 20)) == [2026]
    assert collector.anos_rotina(d(2026, 1, 10)) == [2025, 2026]
    assert collector.anos_ceap_rotina(d(2026, 3, 5)) == [2025, 2026]
    assert collector.anos_ceap_rotina(d(2026, 4, 1)) == [2026]


def test_agendador_diario():
    from datetime import datetime, timedelta, timezone
    import app as painel
    brt = timezone(timedelta(hours=-3))
    manha = datetime(2026, 10, 21, 7, 0, tzinfo=brt)
    assert painel.precisa_atualizar(manha, "2026-10-20T09:00:00")
    assert not painel.precisa_atualizar(manha, "2026-10-21T09:30:00")
    assert not painel.precisa_atualizar(datetime(2026, 10, 21, 4, 0, tzinfo=brt), "2026-10-19T09:00:00")
    # coleta de ontem à tarde: hoje roda de manhã, e não de novo à tarde (no meio da sessão)
    assert painel.precisa_atualizar(datetime(2026, 12, 3, 6, 10, tzinfo=brt), "2026-12-02T18:04:00")
    assert not painel.precisa_atualizar(datetime(2026, 12, 3, 15, 0, tzinfo=brt), "2026-12-03T09:15:00")



# ======================= monitor de situação =======================

def _reler_proposicoes(notificar, hoje=None, trocar=None, extra=None):
    """Relê o arquivo de 2025 das fixtures, com situações trocadas e/ou proposição extra."""
    def props():
        for r in collector.ler_csv(str(FIX / "proposicoes-2025.csv")):
            if trocar and r["id"] in trocar:
                r = {**r, "ultimoStatus_descricaoSituacao": trocar[r["id"]][0],
                     "ultimoStatus_dataHora": trocar[r["id"]][1]}
            yield r
        if extra:
            yield extra[0]

    def autores():
        yield from collector.ler_csv(str(FIX / "proposicoesAutores-2025.csv"))
        if extra:
            yield from extra[1]
    with engine.begin() as c:
        cad = {r[0] for r in c.execute(text("SELECT codigo FROM deputados"))}
        collector.gravar_processos_ano(c, 2025, props(), autores(), cad, notificar, hoje)


def test_monitor_de_situacao_gera_notificacoes():
    from datetime import date, timedelta
    import paineis
    hoje = date.today()
    _reler_proposicoes(True)                                     # nada mudou: nada a notificar
    assert _q("SELECT COUNT(*) FROM notificacoes")[0][0] == 0
    base = dict(next(collector.ler_csv(str(FIX / "proposicoes-2025.csv"))))
    nova = {**base, "id": "2499999", "siglaTipo": "PL", "numero": "4321", "ementa": "Proposição recém-apresentada.",
            "dataApresentacao": f"{hoje - timedelta(days=2)}T10:00", "ultimoStatus_descricaoSituacao": "Aguardando Despacho do Presidente da Câmara dos Deputados",
            "ultimoStatus_dataHora": f"{hoje - timedelta(days=2)}T10:00"}
    autor = {"idProposicao": "2499999", "idDeputadoAutor": "101", "nomeAutor": "Ana Oposição",
             "ordemAssinatura": "1", "proponente": "1", "codTipoAutor": "10000", "tipoAutor": "Deputado(a)"}
    _reler_proposicoes(True, trocar={"2440030": ("Aguardando Parecer do Relator na Comissão de Constituição e Justiça e de Cidadania (CCJC)", f"{hoje}T09:00"),
                                     "2470045": ("Pronta para Pauta no Plenário", f"{hoje}T09:00")},
                       extra=(nova, [autor]))
    n101 = paineis.notificacoes(101)
    tipos = {(i["identificacao"], i["tipo"]) for i in n101["itens"]}
    assert tipos == {("PDL 30/2025", "situacao"), ("PEC 45/2025", "situacao"), ("PL 4321/2025", "nova")}
    pdl = next(i for i in n101["itens"] if i["identificacao"] == "PDL 30/2025")
    assert pdl["situacao_anterior"] == "Aguardando Designação de Relator" and "CCJC" in pdl["situacao_nova"]
    assert pdl["url"].endswith("/2440030") and n101["recentes"] == 3
    # a PEC 45 é do Bruno (1º autor) com a Ana como coautora: os dois são avisados
    assert {i["identificacao"] for i in paineis.notificacoes(102)["itens"]} == {"PEC 45/2025"}
    # proposição antiga que só agora apareceu no arquivo não vira "nova"
    velha = {**nova, "id": "2499998", "numero": "4320", "dataApresentacao": "2025-03-01T10:00"}
    _reler_proposicoes(True, trocar={"2440030": ("Aguardando Parecer do Relator na Comissão de Constituição e Justiça e de Cidadania (CCJC)", f"{hoje}T09:00"),
                                     "2470045": ("Pronta para Pauta no Plenário", f"{hoje}T09:00")},
                       extra=(velha, [{**autor, "idProposicao": "2499998"}]))
    assert len(paineis.notificacoes(101)["itens"]) == 3
    with engine.begin() as c:
        collector.limpar_notificacoes(c, hoje=hoje + timedelta(days=collector.DIAS_NOTIFICACOES + 1))
    assert paineis.notificacoes(101)["itens"] == []
    _reler_proposicoes(False)                                    # volta às fixtures originais
    assert paineis.proposicoes(101)["total"] == 4
    assert collector.anos_legislatura(date(2026, 10, 27)) == [2023, 2024, 2025, 2026]


def test_dias_parado_e_votos_oposicao():
    from datetime import date
    import paineis
    assert paineis.dias_parado({"tramitando": True, "data_situacao": "2025-09-01"}, date(2025, 9, 11)) == 10
    assert paineis.dias_parado({"tramitando": False, "data_situacao": "2025-09-01"}) is None
    itens = paineis.proposicoes(101, situacao="tramitando")["itens"]
    assert itens and all(i["dias_parado"] is not None for i in itens)
    vo = paineis.votos_oposicao(101, metrics.Filtros(opostas=False))
    assert vo["total"] == len(vo["seguiu"]) + len(vo["contra"]) and vo["total"] >= 1
    assert all(v["voto"] in ("SIM", "NÃO") for v in vo["seguiu"])


# ======================= Meu Parlamentar =======================

def _cliente_usuario(login, senha):
    cli = _anonimo()
    tok = re.search(r'name="_csrf" value="([^"]+)"', cli.get("/login").get_data(as_text=True)).group(1)
    r = cli.post("/login", data={"_csrf": tok, "login": login, "senha": senha})
    assert r.status_code == 302, "login falhou"
    return cli


def _tok(cli, url):
    return re.search(r'name="_csrf" value="([^"]+)"', cli.get(url).get_data(as_text=True)).group(1)


def test_meu_parlamentar_acesso_por_vinculo():
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "assessora",
                                "nome": "Assessora", "senha": "senha-segura-1"})
    uid = _q("SELECT id FROM usuarios WHERE login='assessora'")[0][0]
    u = _cliente_usuario("assessora", "senha-segura-1")
    assert "Meu parlamentar" not in u.get("/orientacoes").get_data(as_text=True)
    assert u.get("/meu/").status_code == 403 and u.get("/meu/101").status_code == 403
    r = adm.post("/usuarios", data={"_csrf": tok, "acao": "vincular", "id": uid, "deputados": ["101"]})
    assert r.status_code == 302
    assert "1 deputado(s)" in adm.get("/usuarios").get_data(as_text=True)
    assert "Meu parlamentar" in u.get("/orientacoes").get_data(as_text=True)
    r = u.get("/meu/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/meu/101")
    html = u.get("/meu/101").get_data(as_text=True)
    assert "Ana Oposição" in html and "Trocar deputado" not in html
    assert u.get("/meu/102").status_code == 403           # não vinculado
    assert adm.get("/meu/102").status_code == 200          # admin vê todos
    assert adm.get("/meu/999999").status_code == 404
    html = adm.get("/meu/").get_data(as_text=True)
    assert "escolha o deputado" in html and "Bruno Governo" in html
    # excluir o usuário apaga os vínculos
    adm.post("/usuarios", data={"_csrf": tok, "acao": "excluir", "id": uid})
    assert not _q("SELECT * FROM usuario_deputados WHERE usuario_id = :u", u=uid)


def _evento(eid, dia, hora, sigla, tipo, apelido=None, situacao="Convocada"):
    return {"id": eid, "uri": f"https://dadosabertos.camara.leg.br/api/v2/eventos/{eid}",
            "dataHoraInicio": f"{dia}T{hora}", "dataHoraFim": None, "situacao": situacao,
            "descricaoTipo": tipo, "descricao": f"{tipo} da {sigla}", "localExterno": None,
            "orgaos": [{"id": 1, "sigla": sigla, "nome": apelido or sigla, "apelido": apelido or sigla,
                        "codTipoOrgao": 2, "tipoOrgao": "Comissão Permanente", "nomePublicacao": apelido or sigla}],
            "localCamara": {"nome": "Anexo II, Plenário 01", "predio": None, "sala": None, "andar": None},
            "urlRegistro": None}


def _item_pauta(ordem, pid, sigla, num, ano, relator=None, situacao=None, ementa="Dispõe sobre X."):
    return {"ordem": ordem, "topico": "Proposições Sujeitas à Apreciação Conclusiva", "regime": "Ordinário",
            "titulo": f"{sigla} {num}/{ano}",
            "proposicao_": {"id": pid, "siglaTipo": sigla, "codTipo": 139, "numero": num, "ano": ano, "ementa": ementa},
            "relator": ({"id": relator[0], "nome": relator[1], "siglaPartido": relator[2], "siglaUf": relator[3]}
                        if relator else None),
            "textoParecer": None, "proposicaoRelacionada_": None, "uriVotacao": None, "situacaoItem": situacao}


def test_agenda_pautas_e_relatorias():
    from datetime import date, timedelta
    import coleta_meu
    import meu
    hoje = date.today()
    ontem, d1, d2 = (hoje - timedelta(days=1)).isoformat(), (hoje + timedelta(days=1)).isoformat(), (hoje + timedelta(days=2)).isoformat()
    evs = [_evento(9001, ontem, "10:00", "CCJC", "Reunião Deliberativa Ordinária", "Constituição e Justiça", "Encerrada"),
           _evento(9002, d1, "14:30", "CFT", "Reunião Deliberativa Ordinária", "Finanças e Tributação"),
           _evento(9003, d2, "13:55", "PLEN", "Sessão Deliberativa Extraordinária", "Plenário"),
           _evento(9004, d1, "09:00", "CSPCCO", "Audiência Pública", "Segurança Pública")]
    pautas = {9001: [_item_pauta(1, 3001, "PL", 500, 2025, (101, "Ana Oposição", "PL", "SP"), "Aprovado o Parecer"),
                     _item_pauta(2, 3002, "PL", 501, 2025, (102, "Bruno Governo", "PT", "BA"), "Retirado de pauta"),
                     _item_pauta(3, 3003, "REQ", 10, 2025, None, "Aprovado")],
              9003: [_item_pauta(1, 3004, "PEC", 45, 2025, None)]}
    chamadas = []
    orig_pag, orig_get = collector.paginado, collector.get_json

    def fake_paginado(caminho, limite_paginas=200):
        chamadas.append(caminho)
        m = re.search(r"dataInicio=([\d-]+)&dataFim=([\d-]+)", caminho)
        return [e for e in evs if m[1] <= e["dataHoraInicio"][:10] <= m[2]]

    def fake_get(caminho):
        chamadas.append(caminho)
        eid = int(re.search(r"/eventos/(\d+)/pauta", caminho).group(1))
        return {"dados": pautas.get(eid, [])}
    collector.paginado, collector.get_json = fake_paginado, fake_get
    try:
        assert coleta_meu.coletar_agenda(hoje) == 4
        assert coleta_meu.coletar_agenda(hoje) == 4                      # sem duplicar
        assert not any("/eventos/9004/pauta" in c for c in chamadas)       # audiência pública: sem pauta
        assert any("/eventos/9001/pauta" in c for c in chamadas)
        n = len(chamadas)
        coleta_meu.coletar_historico_pautas(hoje, dias=30)
        assert coleta_meu._meta(coleta_meu.CHAVE_HISTORICO)
        n2 = len(chamadas)
        assert n2 > n
        coleta_meu.coletar_historico_pautas(hoje, dias=30)                 # só uma vez
        assert len(chamadas) == n2
    finally:
        collector.paginado, collector.get_json = orig_pag, orig_get

    # Ana (101) é da CCJC e da CSPCCO; a CFT dela já terminou; Plenário vale para todos
    ag = meu.agenda_deputado(101, hoje - timedelta(days=7), hoje + timedelta(days=10))
    itens = [e for d in ag for e in d["itens"]]
    assert {e["colegiado"] for e in itens} == {"CCJC", "PLEN", "CSPCCO"}
    ccjc = next(e for e in itens if e["colegiado"] == "CCJC")
    assert ccjc["citado"] and "PL 500/2025 (relator: Ana Oposição, PL-SP) — Aprovado o Parecer" in ccjc["descricao"]
    assert ccjc["hora"] == "10:00" and ccjc["url"].endswith("/evento-legislativo/9001")
    assert next(e for e in itens if e["colegiado"] == "PLEN")["titulo"] == "Plenário · Sessão Deliberativa Extraordinária"
    todos = [e for d in meu.agenda_deputado(101, hoje - timedelta(days=7), hoje + timedelta(days=10), so_dele=False)
             for e in d["itens"]]
    assert len(todos) == 4
    # relatorias montadas pela pauta: a da Ana aprovada entra no clipping
    rels = {r["identificacao"]: r for r in meu.lista_relatorias(101)}
    assert set(rels) == {"PL 500/2025"} and rels["PL 500/2025"]["colegiado"] == "CCJC"
    assert rels["PL 500/2025"]["situacao"] == "Aprovado o Parecer" and rels["PL 500/2025"]["data_situacao"] == ontem
    assert {r["identificacao"] for r in meu.lista_relatorias(102)} == {"PL 501/2025"}
    clip = meu.clipping(101, hoje - timedelta(days=30), hoje)
    assert ("relatoria", "PL 500/2025") in {(e["tipo"], e["identificacao"]) for d in clip["dias"] for e in d["itens"]}
    assert meu.clipping(102, hoje - timedelta(days=30), hoje)["relatoria"] == 0      # retirado de pauta
    # resultado mais antigo não sobrescreve o mais recente
    with engine.begin() as c:
        ev_velho = _evento(8001, (hoje - timedelta(days=60)).isoformat(), "10:00", "CCJC", "Reunião Deliberativa")
        coleta_meu.gravar_relatorias_pauta(c, ev_velho, [_item_pauta(1, 3001, "PL", 500, 2025,
                                                                   (101, "Ana Oposição", "PL", "SP"), "Adiado")])
    r = meu.lista_relatorias(101)[0]
    assert r["situacao"] == "Aprovado o Parecer" and r["data_designacao"] == (hoje - timedelta(days=60)).isoformat()

    # compromisso da equipe pela tela
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=agenda")
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "novo", "data": d1, "hora": "18:30",
                                           "titulo": "Reunião com prefeitos de SP", "local": "Gabinete"})
    html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)
    assert "Reunião com prefeitos de SP" in html and "deputado na pauta" in html and "Finanças e Tributação" not in html
    assert "Reunião com prefeitos de SP" not in adm.get("/meu/102?secao=agenda").get_data(as_text=True)
    # compromisso que já passou vai para o histórico
    ontem = (meu.agora_brt().date() - timedelta(days=1)).isoformat()
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "novo", "data": ontem, "hora": "09:00",
                                           "titulo": "Café com a bancada"})
    html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)
    hist = html[html.index('class="ag-hist"'):]
    assert "Café com a bancada" in hist and "Reunião com prefeitos de SP" not in hist
    assert "Café com a bancada" not in \
        adm.get("/meu/101?secao=visao").get_data(as_text=True)
    for (aid,) in _q("SELECT id FROM agenda WHERE origem='equipe'"):
        adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "remover", "id": aid})
    assert not _q("SELECT id FROM agenda WHERE origem='equipe'")


def test_solicitacoes_com_anexos():
    import io
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=solicitacoes")
    r = adm.post("/meu/101?secao=solicitacoes", content_type="multipart/form-data", data={
        "_csrf": tok, "acao": "nova", "titulo": "Nota técnica sobre a PEC 45/2025",
        "descricao": "Pedido da deputada na reunião de segunda.", "solicitante": "a deputada", "prazo": "2020-01-01",
        "arquivos": [(io.BytesIO(b"%PDF-1.4 conteudo"), "minuta.pdf"), (io.BytesIO(b"a;b\n1;2"), "dados.csv")]})
    assert r.status_code == 302
    html = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert "Nota técnica sobre a PEC 45/2025" in html and "minuta.pdf" in html and "atrasada" in html
    aid = int(re.search(r"/meu/101/anexo/(\d+)", html).group(1))
    sid = int(re.search(r'name="id" value="(\d+)"', html.split("Nota técnica")[1]).group(1))
    baixado = adm.get(f"/meu/101/anexo/{aid}")
    assert baixado.status_code == 200 and baixado.data.startswith(b"%PDF")
    assert "attachment" in baixado.headers["Content-Disposition"]
    assert adm.get(f"/meu/102/anexo/{aid}").status_code == 404          # anexo de outro deputado
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "status", "id": sid, "status": "concluida"})
    assert "Concluída (1)" in adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    adm.post("/meu/101?secao=solicitacoes", content_type="multipart/form-data", data={
        "_csrf": tok, "acao": "nova", "titulo": "Arquivo perigoso", "arquivos": [(io.BytesIO(b"MZ"), "virus.exe")]})
    html = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert "Tipo de arquivo não aceito" in html and "Arquivo perigoso" not in html
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "excluir", "id": sid})
    assert not _q("SELECT id FROM anexos WHERE solicitacao_id = :s", s=sid)


def _png(cor=(200, 30, 30)):
    import io as _io
    from PIL import Image
    b = _io.BytesIO()
    Image.new("RGB", (600, 400), cor).save(b, "PNG")
    return b.getvalue()


def test_solicitacao_com_datas_responsavel_e_aviso_na_tela_inicial():
    import base64
    import io
    import sqlite3
    from datetime import date, timedelta
    import fotos
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    for login, nome in (("joana.lima", "Joana Lima"), ("pedro", "Pedro Alves")):
        adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": login, "nome": nome, "senha": "senha-segura-1"})
    joana = _q("SELECT id FROM usuarios WHERE login='joana.lima'")[0][0]
    pedro = _q("SELECT id FROM usuarios WHERE login='pedro'")[0][0]

    # fotos do Minha Pauta: casa pelo login (joana.lima) e pelo nome exibido (Pedro Alves)
    caminho = os.path.join(_tmp, "minha_pauta_fotos.db")
    db = sqlite3.connect(caminho)
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, nome_display TEXT, foto TEXT)")
    uri = "data:image/png;base64," + base64.b64encode(_png()).decode()
    db.execute("INSERT INTO users (username, nome_display, foto) VALUES ('Joana.Lima', 'Joana', ?)", (uri,))
    db.execute("INSERT INTO users (username, nome_display, foto) VALUES ('pedroa', 'Pedro Alves', ?)", (uri,))
    db.execute("INSERT INTO users (username, nome_display, foto) VALUES ('outro', 'Sem Conta', 'data:image/png;base64,!!')")
    db.commit()
    from sqlalchemy import create_engine
    with create_engine(f"sqlite:///{caminho}").connect() as cf:
        assert fotos.sincronizar(cf) == 2
        assert fotos.sincronizar(cf) == 0                                  # nada mudou
    img = adm.get(f"/foto/{joana}")
    assert img.status_code == 200 and img.headers["Content-Type"] == "image/jpeg" and img.data[:2] == b"\xff\xd8"
    from PIL import Image
    assert max(Image.open(io.BytesIO(img.data)).size) <= 256                # reduzida
    assert adm.get("/foto/999999").status_code == 404
    assert _anonimo().get(f"/foto/{joana}").status_code == 302              # exige login
    html = adm.get("/usuarios").get_data(as_text=True)
    assert f'src="/foto/{joana}?v=' in html and f'src="/foto/{pedro}?v=' in html

    # nova solicitação com datas e responsável
    hoje = date.today()
    tok = _tok(adm, "/meu/101?secao=solicitacoes")
    form = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert 'name="data_solicitacao"' in form and 'name="responsavel"' in form and "Joana Lima (joana.lima)" in form
    r = adm.post("/meu/101?secao=solicitacoes", data={
        "_csrf": tok, "acao": "nova", "titulo": "Minuta de PDL sobre a portaria", "solicitante": "o deputado",
        "data_solicitacao": (hoje - timedelta(days=1)).isoformat(), "prazo": (hoje + timedelta(days=3)).isoformat(),
        "responsavel": "joana.lima"})
    assert r.status_code == 302
    sid, ds, resp, por = _q("SELECT id, data_solicitacao, responsavel, atribuido_por FROM solicitacoes "
                            "WHERE titulo = 'Minuta de PDL sobre a portaria'")[0]
    assert ds == (hoje - timedelta(days=1)).isoformat() and resp == "joana.lima" and por == "admin"
    r = adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "nova", "titulo": "X", "responsavel": "ninguem"})
    assert "usuário ativo" in adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "nova", "titulo": "Datas trocadas",
                                                  "data_solicitacao": "2026-05-10", "prazo": "2026-05-01"})
    assert "não pode ser anterior" in adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert not _q("SELECT id FROM solicitacoes WHERE titulo IN ('X', 'Datas trocadas')")

    # Joana não tem vínculo com o deputado, mas recebeu a tarefa
    u = _cliente_usuario("joana.lima", "senha-segura-1")
    r = u.get("/")
    inicio = u.get(r.headers["Location"]).get_data(as_text=True)
    assert 'id="tarefas"' in inicio and "Nova tarefa atribuída a você" in inicio
    assert "Minuta de PDL sobre a portaria" in inicio and "faltam 3 dias" in inicio
    assert (hoje + timedelta(days=3)).strftime("%d/%m/%Y") in inicio and "atribuída por" in inicio
    assert f'src="/foto/{joana}?v=' in inicio                                # foto do usuário
    assert f"/meu/101?secao=solicitacoes&amp;abrir={sid}" in inicio
    assert 'class="sino"' in u.get("/rankings").get_data(as_text=True)       # aviso no topo em toda página
    assert 'id="tarefas"' not in u.get("/rankings").get_data(as_text=True)   # o quadro só na tela inicial
    assert 'id="tarefas"' not in adm.get("/orientacoes").get_data(as_text=True)  # admin não tem tarefa
    # acesso limitado às próprias tarefas
    assert u.get("/meu/101").headers["Location"].endswith("/meu/101?secao=solicitacoes")
    assert u.get("/meu/101?secao=agenda").status_code == 302
    assert u.get("/meu/102?secao=solicitacoes").status_code == 403
    html = u.get(f"/meu/101?secao=solicitacoes&abrir={sid}").get_data(as_text=True)
    assert "Minuta de PDL sobre a portaria" in html and "Nota técnica sobre" not in html and "Nova solicitação" not in html
    assert f'id="s{sid}" open' in html and "Suas tarefas" in html
    assert _q("SELECT visto_em FROM solicitacoes WHERE id = :s", s=sid)[0][0] is not None     # deixou de ser nova
    assert "Nova tarefa" not in u.get("/orientacoes").get_data(as_text=True)
    tj = _tok(u, "/meu/101?secao=solicitacoes")
    assert u.post("/meu/101?secao=solicitacoes", data={"_csrf": tj, "acao": "excluir", "id": sid}).status_code == 403
    assert u.post("/meu/101?secao=solicitacoes", data={"_csrf": tj, "acao": "nova", "titulo": "y"}).status_code == 403
    # tenta reatribuir: ignorado; conclui pela troca de status -> data da solução = hoje
    u.post("/meu/101?secao=solicitacoes", data={"_csrf": tj, "acao": "editar", "id": sid, "responsavel": "pedro",
                                                "data_solicitacao": ds, "prazo": (hoje + timedelta(days=3)).isoformat()})
    assert _q("SELECT responsavel FROM solicitacoes WHERE id = :s", s=sid)[0][0] == "joana.lima"
    r = u.post("/meu/101?secao=solicitacoes", data={"_csrf": tj, "acao": "status", "id": sid, "status": "concluida"})
    assert r.status_code == 302
    st, sol = _q("SELECT status, data_solucao FROM solicitacoes WHERE id = :s", s=sid)[0]
    assert st == "concluida" and sol == hoje.isoformat()
    assert 'id="tarefas"' not in u.get("/orientacoes").get_data(as_text=True)     # sem pendências
    html = adm.get(f"/meu/101?secao=solicitacoes&abrir={sid}").get_data(as_text=True)
    assert "solucionada " + hoje.strftime("%d/%m/%Y") in html and "Joana Lima" in html

    # admin reabre (limpa a solução) e reatribui a Pedro; informar a solução conclui
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "status", "id": sid, "status": "andamento"})
    assert _q("SELECT data_solucao FROM solicitacoes WHERE id = :s", s=sid)[0][0] is None
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "editar", "id": sid, "responsavel": "pedro",
                                                  "data_solicitacao": (hoje - timedelta(days=10)).isoformat(),
                                                  "prazo": (hoje - timedelta(days=2)).isoformat()})
    resp, visto = _q("SELECT responsavel, visto_em FROM solicitacoes WHERE id = :s", s=sid)[0]
    assert resp == "pedro" and visto is None
    p = _cliente_usuario("pedro", "senha-segura-1")
    inicio = p.get("/orientacoes").get_data(as_text=True)
    assert "atrasada há 2 dias" in inicio and f'src="/foto/{pedro}?v=' in inicio
    assert u.get("/meu/101?secao=solicitacoes").status_code == 403           # Joana perdeu a tarefa
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "editar", "id": sid, "responsavel": "pedro",
                                                  "data_solicitacao": ds, "prazo": (hoje + timedelta(days=1)).isoformat(),
                                                  "data_solucao": hoje.isoformat()})
    assert _q("SELECT status FROM solicitacoes WHERE id = :s", s=sid)[0][0] == "concluida"

    # foto enviada pelo admin prevalece e pode ser removida
    tu = _tok(adm, "/usuarios")
    r = adm.post("/usuarios", content_type="multipart/form-data", data={
        "_csrf": tu, "acao": "foto", "id": pedro, "foto": (io.BytesIO(_png((0, 90, 200))), "eu.png")})
    assert r.status_code == 302
    assert _q("SELECT origem FROM fotos_usuarios WHERE usuario_id = :u", u=pedro)[0][0] == "painel"
    with create_engine(f"sqlite:///{caminho}").connect() as cf:
        fotos.sincronizar(cf)
    assert _q("SELECT origem FROM fotos_usuarios WHERE usuario_id = :u", u=pedro)[0][0] == "painel"
    adm.post("/usuarios", content_type="multipart/form-data", data={
        "_csrf": tu, "acao": "foto", "id": pedro, "foto": (io.BytesIO(b"MZ"), "x.exe")})
    assert "JPG, PNG" in adm.get("/usuarios").get_data(as_text=True)
    adm.post("/usuarios", data={"_csrf": tu, "acao": "foto_remover", "id": pedro})
    assert not _q("SELECT 1 FROM fotos_usuarios WHERE usuario_id = :u", u=pedro)
    assert 'class="av av-ini' in adm.get("/usuarios").get_data(as_text=True)      # iniciais sem foto


def test_agenda_oculta_solenes_e_notificacoes_agrupadas():
    from datetime import date, datetime, timedelta
    import meu
    from db import agenda, notificacoes, processos
    from sqlalchemy import insert as ins, delete as dele
    hoje = date.today()
    with engine.begin() as c:
        c.execute(ins(agenda).values(origem="camara", chave="SOL1", data=(hoje + timedelta(days=1)).isoformat(), hora="10:00",
                                     titulo="Plenário · Sessão Não Deliberativa Solene", colegiado="PLEN",
                                     descricao="Homenagem aos 50 anos de X"))
        c.execute(ins(agenda).values(origem="camara", chave="DEL1", data=(hoje + timedelta(days=1)).isoformat(), hora="14:00",
                                     titulo="Plenário · Sessão Deliberativa Extraordinária", colegiado="PLEN"))
        c.execute(ins(agenda).values(origem="equipe", codigo_deputado=101, data=(hoje + timedelta(days=2)).isoformat(),
                                     titulo="Reunião sobre a sessão solene", criado_por="admin"))
        c.execute(dele(notificacoes))
        for pid, ident, sigla, tipo in ((9001, "REQ 10/2026", "REQ", "Requerimento de Urgência (Art. 155 do RICD)"),
                                        (9002, "REQ 11/2026", "REQ", "Requerimento de Urgência (Art. 155 do RICD)"),
                                        (9003, "RIC 5/2026", "RIC", "Requerimento de Informação"),
                                        (9004, "PL 77/2026", "PL", None)):
            c.execute(ins(processos).values(id=pid, identificacao=ident, sigla=sigla, tipo_documento=tipo,
                                            ementa=f"Ementa de {ident}", url=f"https://camara.leg.br/{pid}"))
        agora = datetime.now()
        for pid, ident, ant, nova, dias in ((9001, "REQ 10/2026", "Aguardando Despacho", "Aguardando Deliberação", 1),
                                            (9001, "REQ 10/2026", "Aguardando Deliberação", "Aprovado", 0),
                                            (9002, "REQ 11/2026", "Aguardando Despacho", "Arquivado", 40),
                                            (9003, "RIC 5/2026", "Aguardando Despacho", "Encaminhado ao Ministério", 3),
                                            (9004, "PL 77/2026", None, "Aguardando Designação de Relator", 2)):
            c.execute(ins(notificacoes).values(codigo_deputado=101, processo_id=pid, identificacao=ident,
                                               tipo="situacao" if ant else "nova", situacao_anterior=ant, situacao_nova=nova,
                                               data_situacao=(hoje - timedelta(days=dias)).isoformat(),
                                               detectado_em=agora - timedelta(days=dias)))
    adm = _cliente()
    html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)
    assert "Sessão Não Deliberativa Solene" in html and "Ocultar sessões solenes" in html and "seu padrão" in html
    html = adm.get("/meu/101?secao=agenda&solenes=ocultar").get_data(as_text=True)
    assert "Sessão Não Deliberativa Solene" not in html and "Sessão Deliberativa Extraordinária" in html
    assert "Reunião sobre a sessão solene" in html                      # compromisso da equipe fica
    assert "1 sessão solene oculta" in html and "Salvar como padrão" in html
    tok = _tok(adm, "/meu/101?secao=agenda")
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "pref_solenes", "valor": "ocultar"})
    html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)          # padrão salvo vale sem parâmetro
    assert "Padrão salvo" in html and "Sessão Não Deliberativa Solene" not in html and "seu padrão" in html
    assert "Sessão Não Deliberativa Solene" not in adm.get("/meu/101?secao=agenda&todos=1").get_data(as_text=True)
    assert "Sessão Não Deliberativa Solene" in adm.get("/meu/101?secao=agenda&solenes=mostrar").get_data(as_text=True)
    assert meu.eh_solene({"titulo": "Sessão Solene"}) and not meu.eh_solene({"titulo": "Solenidade de posse"})
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "pref_solenes", "valor": "mostrar"})
    assert "Sessão Não Deliberativa Solene" in adm.get("/meu/101?secao=agenda").get_data(as_text=True)

    g = meu.notificacoes_agrupadas(101)
    nomes = [t["nome"] for t in g["tipos"]]
    urg = next(t for t in g["tipos"] if t["nome"].startswith("Requerimento de Urgência"))
    assert urg["n_props"] == 2 and urg["mudancas"] == 3 and urg["sigla"] == "REQ"
    req10 = urg["props"][0]
    assert req10["identificacao"] == "REQ 10/2026" and req10["atual"] == "Aprovado" and len(req10["eventos"]) == 2
    assert "Requerimento de Informação" in nomes and "Projeto de Lei" in nomes      # sem descrição: nome pela sigla
    assert meu.notificacoes_agrupadas(101, 7)["total"] == 4                          # sem a de 40 dias
    assert [d["data"] for d in g["datas"]][0] == hoje.isoformat()
    html = adm.get("/meu/101?secao=notificacoes").get_data(as_text=True)
    assert "Por tipo e proposição" in html and 'class="nt-tipo"' in html
    assert "Requerimento de Urgência (Art. 155 do RICD)" in html and "2 proposições · 3 mudanças" in html
    assert "REQ 10/2026" in html and "2 mudanças" in html
    html = adm.get("/meu/101?secao=notificacoes&modo=data&periodo=7").get_data(as_text=True)
    assert "Salvar como padrão" in html and "REQ 11/2026" not in html and "RIC 5/2026" in html
    tok = _tok(adm, "/meu/101?secao=notificacoes")
    adm.post("/meu/101?secao=notificacoes", data={"_csrf": tok, "acao": "pref_notif", "valor": "data"})
    html = adm.get("/meu/101?secao=notificacoes").get_data(as_text=True)
    assert 'class="sel" href="/meu/101?secao=notificacoes&amp;modo=data"' in html


def test_solicitacao_concluida_vai_para_clipping_e_relatorio():
    import io
    from datetime import date, timedelta
    from pypdf import PdfReader
    import meu
    adm = _cliente()
    hoje = date.today()
    tok = _tok(adm, "/meu/101?secao=solicitacoes")
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "nova", "titulo": "PDL para sustar a portaria 2272",
                                                  "solicitante": "o líder", "data_solicitacao": (hoje - timedelta(days=2)).isoformat()})
    sid = _q("SELECT id FROM solicitacoes WHERE titulo = 'PDL para sustar a portaria 2272'")[0][0]
    html = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert f'id="conc-{sid}" hidden' in html and "O que foi feito" in html
    r = adm.post("/meu/101?secao=solicitacoes", content_type="multipart/form-data", data={
        "_csrf": tok, "acao": "concluir", "id": sid, "no_clipping": "1",
        "resumo": "Minuta do PDL elaborada e protocolada; nota enviada à imprensa.",
        "arquivos": [(io.BytesIO(b"PK conteudo"), "04_PDL_Susta_Portaria_2272.docx")]})
    assert r.status_code == 302
    st, sol, resumo, clip = _q("SELECT status, data_solucao, resumo_realizado, no_clipping FROM solicitacoes WHERE id = :s", s=sid)[0]
    assert st == "concluida" and sol == hoje.isoformat() and resumo.startswith("Minuta do PDL") and clip
    html = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert "registrada no clipping" in html and "No clipping do parlamentar" in html

    html = adm.get("/meu/101?secao=clipping").get_data(as_text=True)
    assert "Solicitação atendida" in html and "PDL para sustar a portaria 2272" in html
    assert "Minuta do PDL elaborada e protocolada" in html and "04_PDL_Susta_Portaria_2272.docx" in html
    assert "Relatório de realizações" in html and re.search(r"\d+ solicitação\(ões\) atendida\(s\)", html)
    assert meu.clipping(101, hoje - timedelta(days=1), hoje)["realizacao"] >= 1

    pdf = adm.get(f"/meu/101/realizacoes.pdf?ano={hoje.year}")
    assert pdf.status_code == 200 and pdf.mimetype == "application/pdf"
    texto = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
    assert "PDL para sustar a portaria 2272" in texto and "Minuta do PDL elaborada" in texto
    assert "04_PDL_Susta_Portaria_2272.docx" in texto and f"Ano de {hoje.year}" in texto
    pdf0 = adm.get(f"/meu/101/realizacoes.pdf?ano={hoje.year}&aprovacoes=0")
    texto0 = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf0.data)).pages)
    assert "PDL para sustar" in texto0 and "Proposição aprovada".upper() not in texto0.upper()
    vazio = adm.get("/meu/101/realizacoes.pdf?ano=2023")
    assert "Nenhuma realização" in " ".join(p.extract_text() for p in PdfReader(io.BytesIO(vazio.data)).pages)
    de, ate = hoje - timedelta(days=3), hoje                              # datas escolhidas pelo usuário
    assert "Escolher datas" in html and 'name="de"' in html and 'name="ate"' in html
    per = adm.get(f"/meu/101/realizacoes.pdf?ano=&de={de.isoformat()}&ate={ate.isoformat()}&aprovacoes=1")
    tper = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(per.data)).pages)
    assert f"Período de {de:%d/%m/%Y} a {ate:%d/%m/%Y}" in tper and "PDL para sustar" in tper
    fora = adm.get(f"/meu/101/realizacoes.pdf?ano=&de={(hoje - timedelta(days=30)).isoformat()}"
                   f"&ate={(hoje - timedelta(days=20)).isoformat()}")
    assert "PDL para sustar" not in " ".join(p.extract_text() for p in PdfReader(io.BytesIO(fora.data)).pages)

    # tirar do clipping pela edição
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "editar", "id": sid,
                                                  "data_solicitacao": (hoje - timedelta(days=2)).isoformat(),
                                                  "data_solucao": hoje.isoformat(), "resumo_realizado": "Novo resumo"})
    assert _q("SELECT resumo_realizado, no_clipping FROM solicitacoes WHERE id = :s", s=sid)[0] == ("Novo resumo", False)
    assert "PDL para sustar a portaria 2272" not in adm.get("/meu/101?secao=clipping").get_data(as_text=True)
    assert _anonimo().get(f"/meu/101/realizacoes.pdf").status_code == 302


def test_agenda_avisa_deputado_na_pauta_e_termos_sensiveis():
    import io
    from datetime import date, timedelta
    from pypdf import PdfReader
    import alertas
    import coleta_meu
    from db import agenda, autorias, processos
    from sqlalchemy import insert as ins, delete as dele
    dia = (date.today() + timedelta(days=3)).isoformat()
    with engine.begin() as c:
        c.execute(ins(processos).values(id=7700001, identificacao="PL 900/2026", sigla="PL"))
        c.execute(ins(autorias).values(processo_id=7700001, codigo_deputado=101, principal=True))
        c.execute(ins(processos).values(id=7700006, identificacao="PL 901/2026", sigla="PL"))
        c.execute(ins(autorias).values(processo_id=7700006, codigo_deputado=101, principal=False))
    ev = coleta_meu.parse_evento(_evento(880001, dia, "10:00", "PLEN", "Sessão Deliberativa Extraordinária"), [
        _item_pauta(1, 7700002, "PL", 321, 2026, relator=(101, "Ana Oposição", "PL", "SP"),
                    ementa="Altera o Código de Trânsito."),
        _item_pauta(2, 7700001, "PL", 900, 2026, ementa="Institui o programa de hortas comunitárias."),
        _item_pauta(3, 7700003, "PL", 55, 2026, ementa="Dispõe sobre a igualdade de GÊNEROS nas escolas e combate à misoginia."),
        _item_pauta(5, 7700006, "PL", 901, 2026, ementa="Cria o selo empresa amiga da escola."),
    ])
    # REQ de urgência para projeto do deputado (ementa vem do projeto) e item sem ementa na pauta
    with engine.begin() as c:
        c.execute(ins(processos).values(id=7700007, identificacao="PL 902/2026", sigla="PL",
                                        ementa="Cria o cadastro nacional de cuidadores de idosos."))
        c.execute(ins(autorias).values(processo_id=7700007, codigo_deputado=101, principal=False))
        c.execute(ins(processos).values(id=7700008, identificacao="PL 903/2026", sigla="PL",
                                        ementa="Isenta de IPI as cadeiras de rodas motorizadas."))
        c.execute(ins(autorias).values(processo_id=7700008, codigo_deputado=101, principal=True))
    urg = _item_pauta(6, 7700009, "REQ", 13, 2026, ementa="Requer urgência para o PL 902/2026.")
    urg["proposicaoRelacionada_"] = {"id": 7700007, "siglaTipo": "PL", "numero": 902, "ano": 2026,
                                     "ementa": "Cria o cadastro nacional de cuidadores de idosos."}
    sem = _item_pauta(7, 7700008, "PL", 903, 2026, ementa="")
    ev3 = coleta_meu.parse_evento(_evento(880003, dia, "16:00", "PLEN", "Sessão Deliberativa Extraordinária"), [urg, sem])
    with engine.begin() as c:
        c.execute(dele(agenda).where(agenda.c.chave == "E880003"))
        c.execute(ins(agenda).values(**ev3, codigo_deputado=None))
    req = _item_pauta(4, 7700004, "REQ", 12, 2026, ementa="Requer urgência para o PL 77/2026.")
    req["proposicaoRelacionada_"] = {"id": 7700005, "siglaTipo": "PL", "numero": 77, "ano": 2026,
                                     "ementa": "Descriminaliza o porte de maconha para uso pessoal."}
    ev2 = coleta_meu.parse_evento(_evento(880002, dia, "14:00", "CCJC", "Reunião Deliberativa"), [req])
    with engine.begin() as c:
        c.execute(dele(agenda).where(agenda.c.chave.in_(["E880001", "E880002"])))
        for e in (ev, ev2):
            c.execute(ins(agenda).values(**e, codigo_deputado=None))
    assert len(json.loads(ev["itens_pauta"])) == 4

    adm = _cliente()
    html = adm.get("/meu/101?secao=agenda&todos=1&solenes=mostrar").get_data(as_text=True)
    assert "Deputado é relator: PL 321/2026" in html and "Deputado é autor: PL 900/2026" in html
    assert "Deputado é coautor: PL 901/2026" in html
    assert 'class="ag-tag autor"' in html and 'class="ag-tag coautor"' in html
    assert "Institui o programa de hortas comunitárias." in html
    assert "Cria o selo empresa amiga da escola." in html                      # coautor: ementa também
    assert "Deputado é coautor da PL 902/2026: REQ 13/2026" in html
    assert "<em>Ementa do PL 902/2026:</em> Cria o cadastro nacional de cuidadores de idosos." in html
    assert "Deputado é autor: PL 903/2026" in html and "Isenta de IPI as cadeiras de rodas motorizadas." in html
    # visão geral (agenda compacta) também mostra a ementa quando ele é autor/coautor
    geral = adm.get("/meu/101").get_data(as_text=True)
    if "Deputado é autor: PL 900/2026" in geral:
        assert "Institui o programa de hortas comunitárias." in geral
    assert "⚠ gênero, misoginia</b> — PL 55/2026" in html
    assert "⚠ maconha</b> — REQ 12/2026 (sobre o PL 77/2026)" in html and "Descriminaliza o porte" in html
    assert "Deputado na pauta em <b>" in html and "Temas sensíveis em <b>" in html
    import meu as _meu
    from app import app as _app
    with _app.test_request_context("/"):
        from flask import g as _g
        _g.usuario = {"id": 1, "login": "admin", "admin": True}
        evs = {e["chave"]: e for d in _meu.agenda_deputado(101, date.today(), date.today() + timedelta(days=5), False)
               for e in d["itens"]}
    assert evs["E880002"]["sem_proposicao"] and not evs["E880001"]["sem_proposicao"]   # CCJC: nada dele
    assert "SEM PROPOSIÇÃO DO DEPUTADO" in html
    # lista de termos editável
    tok = _tok(adm, "/meu/101?secao=agenda")
    assert "Termos sensíveis" in html and "ideologia de gênero" in html
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "termo_add", "termo": "Código de Trânsito"})
    assert "Código de Trânsito" in alertas.termos()
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "termo_add", "termo": "codigo de transito"})
    assert "já está na lista" in adm.get("/meu/101?secao=agenda").get_data(as_text=True)
    html = adm.get("/meu/101?secao=agenda&todos=1").get_data(as_text=True)
    assert "⚠ Código de Trânsito</b> — PL 321/2026" in html
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "termo_del", "termo": "Código de Trânsito"})
    adm.post("/meu/101?secao=agenda", data={"_csrf": tok, "acao": "termo_del", "termo": "maconha"})
    assert "maconha" not in alertas.termos()
    regras = alertas.compilar(["misogin", "drogas"])
    assert alertas.achar("Combate ao discurso misógino", regras) == ["misogin"]
    assert alertas.achar("Fiscalização de drogarias", alertas.compilar(["drogas"])) == []
    r8 = alertas.compilar(["8 de janeiro"])
    assert alertas.achar("Anistia aos condenados pelos atos de 8 de janeiro de 2023", r8) == ["8 de janeiro"]
    assert alertas.achar("Homenagem ao Rio de Janeiro", r8) == []
    assert alertas.achar("Sessão de 18 de janeiro", r8) == [] and alertas.achar("Prazo até janeiro", r8) == []
    # PDF traz os avisos
    pdf = adm.get(f"/meu/101/agenda.pdf?periodo=data&de={dia}&todos=1")
    texto = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
    assert "Deputado é relator" in texto and "PL 321/2026" in texto and "Tema sensível" in texto
    assert "Deputado é coautor: PL 901/2026" in texto and "COAUTOR" in texto


def _regimento_falso():
    linhas = []
    for n in range(1, 283):
        if n == 95:
            corpo = "Considera-se questão de ordem toda dúvida sobre a interpretação deste Regimento."
        elif n == 96:
            corpo = "Em qualquer fase da sessão, poderá ser usada a palavra para reclamação."
        elif n == 120:
            corpo = "As emendas de Plenário serão apresentadas durante a discussão em turno único, e o prazo de emendas na comissão é de cinco sessões."
        else:
            corpo = f"Disposição genérica número {n} sobre funcionamento das sessões."
        linhas.append(f"Art. {n}{'º' if n < 10 else '.'} {corpo}")
    return "\n".join(linhas)


def test_questao_de_ordem_por_ia():
    import io
    import questoes
    texto = _regimento_falso()
    arts = questoes.artigos(texto)
    assert len(arts) == 282 and arts[94][0] == 95
    sel = [n for n, _ in questoes.selecionar_trechos(texto, "prazo de emendas na comissão foi encerrado antes das cinco sessões")]
    assert {95, 96} <= set(sel) and 120 in sel and len(sel) < 60
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=questoes")
    os.environ.pop("GEMINI_API_KEY", None)
    assert "GEMINI_API_KEY" in adm.get("/meu/101?secao=questoes").get_data(as_text=True)
    adm.post("/meu/101?secao=questoes", content_type="multipart/form-data", data={
        "_csrf": tok, "acao": "regimento", "arquivo": (io.BytesIO(texto.encode()), "RICD.txt")})
    assert "282 artigos" in adm.get("/meu/101?secao=questoes").get_data(as_text=True)

    enviado = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "## Cabimento\nCabe, no Plenário.\n## Questão de ordem (texto para leitura)\n"
                                 "Senhor Presidente, com fundamento no art. 95 do Regimento Interno, formulo a seguinte questão de ordem: **<script>x</script>**\n"
                                 "## Pedido\n- Que seja reaberto o prazo de emendas."}]}}]}

    class _Sessao:
        def post(self, url, json=None, timeout=None, headers=None):
            enviado.update(url=url, corpo=json, headers=headers)
            return _Resp()

    orig = questoes.processar_em_segundo_plano
    os.environ["GEMINI_API_KEY"] = "sk-teste"
    questoes.processar_em_segundo_plano = lambda qid, nome=None: questoes.processar(qid, nome, sessao=_Sessao())
    try:
        adm.post("/meu/101?secao=questoes", data={"_csrf": tok, "acao": "gerar",
                 "situacao": "A comissão encerrou o prazo de emendas antes das cinco sessões e já vai votar o parecer hoje."})
    finally:
        questoes.processar_em_segundo_plano = orig
    assert enviado["url"] == f"{questoes.API_BASE}/{questoes.modelo()}:generateContent"
    assert enviado["headers"]["x-goog-api-key"] == "sk-teste"
    assert "RICD" in enviado["corpo"]["systemInstruction"]["parts"][0]["text"]
    msg = enviado["corpo"]["contents"][0]["parts"][0]["text"]
    assert "<regimento>" in msg and "Art. 95" in msg and "Art. 120" in msg and "Deputado(a): Ana Oposição" in msg
    assert "Câmara dos Deputados" in msg
    html = adm.get("/meu/101?secao=questoes").get_data(as_text=True)
    assert "<h3>Cabimento</h3>" in html and "Que seja reaberto o prazo de emendas" in html
    assert "<script>x</script>" not in html and "&lt;script&gt;" in html   # HTML da IA é escapado
    assert "Artigos do Regimento enviados à IA" in html

    class _Erro(_Resp):
        status_code = 401
        text = "invalid x-api-key"

        def json(self):
            return {"error": {"message": "invalid x-api-key"}}
    qid = questoes.criar_pedido(101, "admin", "Outra situação qualquer com detalhes suficientes para o teste.")
    questoes.processar(qid, sessao=type("S", (), {"post": lambda self, *a, **k: _Erro()})())
    assert questoes.historico(101)[0]["resposta"].startswith("[ERRO] A API do Gemini respondeu 401")
    os.environ.pop("GEMINI_API_KEY", None)


def test_radar_clipping_rankings_e_paginas():
    from datetime import date
    import coleta_meu
    import meu
    rss = """<?xml version="1.0"?><rss><channel>
      <item><title>Deputada apresenta PEC sobre segurança - Agência Câmara</title><link>https://exemplo/a</link>
        <pubDate>Thu, 22 Oct 2026 10:00:00 GMT</pubDate><source url="https://www.camara.leg.br">Agência Câmara</source></item>
      <item><title>Outra notícia</title><link>https://exemplo/b</link><pubDate>xx</pubDate></item>
    </channel></rss>"""
    itens = coleta_meu.parse_rss(rss)
    assert itens[0]["titulo"] == "Deputada apresenta PEC sobre segurança" and itens[0]["fonte"] == "Agência Câmara"
    assert itens[1]["publicado"] is None
    with engine.begin() as c:
        assert coleta_meu.gravar_noticias(c, 101, "Ana Oposição", itens) == 2
        assert coleta_meu.gravar_noticias(c, 101, "Ana Oposição", itens) == 0      # sem duplicar
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=radar")
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "add", "termo": "segurança pública"})
    assert ("segurança pública", "segurança pública") in coleta_meu.consultas_radar(101)
    assert coleta_meu.consultas_radar(101)[0] == ("Ana Oposição", '"Ana Oposição" deputado')
    assert "news.google.com/rss/search" in coleta_meu.url_noticias("x")
    html = adm.get("/meu/101?secao=radar").get_data(as_text=True)
    assert "Deputada apresenta PEC sobre segurança" in html and "segurança pública" in html
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "del", "termo": "segurança pública"})
    assert len(coleta_meu.consultas_radar(101)) == 1

    clip = meu.clipping(101, date(2023, 1, 1), date.today())
    tipos = {(e["tipo"], e["identificacao"]) for d in clip["dias"] for e in d["itens"]}
    assert ("autoria", "PL 1087/2025") in tipos                            # virou norma
    assert ("autoria", "PDL 30/2025") not in tipos                         # só tramitando
    assert meu.eh_aprovacao("Aprovado o Parecer") and meu.eh_aprovacao("Transformado em Norma Jurídica")
    assert meu.eh_aprovacao("Remetida ao Senado Federal") and meu.eh_aprovacao("Aguardando Sanção")
    assert not meu.eh_aprovacao("Rejeitado o Parecer") and not meu.eh_aprovacao("Aguardando Designação de Relator")
    assert not meu.eh_aprovacao("Parecer não aprovado")

    rk = {r["slug"]: r for r in meu.rankings(101)}
    assert rk["projetos"]["posicao"]["pos"] == 1 and rk["projetos"]["sugestoes"]
    assert "Lidera" in rk["projetos"]["sugestoes"][0] and "deputados" in rk["projetos"]["sugestoes"][0]
    assert "1 aguardando designação de relator" in rk["projetos"]["sugestoes"][1]       # PDL 30 parado
    eco = rk["economia"]
    assert eco["posicao"]["pos"] == 2 and eco["sugestoes"][0].startswith("Gastando R$ ")
    assert "no período, passa Bruno Governo e sobe para 1º." in eco["sugestoes"][0]
    assert meu._passos_para(5, 10, 60) == 3 and meu._passos_para(9, 10, 60) == 0
    for secao in ("visao", "agenda", "notificacoes", "solicitacoes", "questoes", "radar", "rankings", "clipping"):
        r = adm.get(f"/meu/101?secao={secao}")
        assert r.status_code == 200, secao
        assert "Senado" not in r.get_data(as_text=True).replace("ao Senado", ""), secao
    html = adm.get("/meu/101?secao=visao").get_data(as_text=True)
    assert "Meu parlamentar" in html and "Ana Oposição" in html and "Aprovações em 30 dias" in html
    assert "PL 1087/2025" in adm.get(f"/meu/101?secao=clipping&inicio=2025-01-01").get_data(as_text=True)
    assert adm.get("/meu/101?secao=inexistente").status_code == 200
    html = adm.get("/orientacoes").get_data(as_text=True)
    assert "meu-link" in html and "style.css?v=" in html



RSS_PORTAL = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>G1</title>
<item><title>Ana Oposição cobra explicações do ministério sobre obras paradas</title><link>https://g1.exemplo/1</link>
  <description>&lt;p&gt;A deputada quer saber por que 40 obras estão paralisadas.&lt;/p&gt;</description><pubDate>Mon, 26 Oct 2026 12:00:00 GMT</pubDate></item>
<item><title>Governo anuncia novo plano</title><link>https://g1.exemplo/2</link>
  <description>Plano prevê ações de segurança pública nas fronteiras.</description><pubDate>Mon, 26 Oct 2026 10:00:00 GMT</pubDate></item>
<item><title>Campeonato de futebol começa</title><link>https://g1.exemplo/3</link><description>Esporte.</description></item>
<item><title>Ana Oposiçãozinha é personagem de novela</title><link>https://g1.exemplo/4</link><description>Ficção.</description></item>
</channel></rss>"""
ATOM_PORTAL = """<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Poder360</title>
<entry><title>Oposição: Ana Oposição apresenta PDL contra decreto</title><link href="https://poder.exemplo/9"/>
  <summary>O projeto susta o decreto.</summary><updated>2026-10-25T09:00:00Z</updated></entry></feed>"""
RSS_GOOGLE = """<?xml version="1.0"?><rss><channel>
<item><title>Deputada Ana Oposição visita hospital em SP - Folha de S.Paulo</title><link>https://news.google/a</link>
  <description>&lt;a href="x"&gt;Deputada Ana Oposição visita hospital em SP&lt;/a&gt;&amp;nbsp;&amp;nbsp;&lt;font&gt;Folha de S.Paulo&lt;/font&gt;</description>
  <pubDate>Tue, 27 Oct 2026 08:00:00 GMT</pubDate><source url="https://folha.uol.com.br">Folha de S.Paulo</source></item>
<item><title>Ana Oposição cobra explicações do ministério sobre obras paradas - G1</title><link>https://g1.exemplo/1</link>
  <pubDate>Mon, 26 Oct 2026 12:00:00 GMT</pubDate><source url="https://g1.globo.com">G1</source></item>
</channel></rss>"""


def _buscar_fake(url):
    if url == "https://g1.globo.com/rss/g1/politica/":
        return RSS_PORTAL.encode()
    if url == "https://www.poder360.com.br/feed/":
        return ATOM_PORTAL.encode()
    if "news.google.com" in url:
        return RSS_GOOGLE.encode() if "Ana" in url else b"<rss><channel></channel></rss>"
    return None


class _IAFake:
    """Responde como a IA do Monitor: relevante para cobranças, irrelevante para o resto."""
    def __init__(self):
        self.pedidos = []

    def post(self, url, json=None, timeout=None, headers=None):
        self.pedidos.append(dict(json, _url=url))
        msg = json["contents"][0]["parts"][0]["text"]
        if "obras paradas" in msg:
            txt = ('```json\n{"relevante": true, "categoria": "Infraestrutura e serviços públicos", "tipo_acao": '
                   '"Requerimento de informações", "acao_sugerida": "Apresentar RIC ao Ministério sobre as 40 obras.", '
                   '"justificativa": "Omissão do Executivo."}\n```')
        elif "hospital" in msg:
            txt = "resposta quebrada sem json"
        else:
            txt = '{"relevante": false, "categoria": null, "tipo_acao": null, "acao_sugerida": null, "justificativa": "Sem relação com fiscalização."}'

        class R:
            status_code = 200

            def json(self_):
                return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": txt}]}}]}
        return R()


def test_radar_no_modelo_do_monitor():
    from datetime import date, datetime, timedelta
    import app as painel
    import radar
    with engine.begin() as c:
        c.execute(text("DELETE FROM noticias"))
        c.execute(text("DELETE FROM temas_radar"))
    radar.garantir_fontes()
    fontes = radar.lista_fontes()
    assert len(fontes) == len(radar.FONTES_PADRAO) == 18
    assert {f["nome"] for f in fontes} >= {"G1 Política", "Poder360", "Folha Poder"}
    veja = next(f for f in fontes if f["nome"] == "Veja Brasil")
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=radar")
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "fonte_del", "fonte": veja["id"]})
    radar.garantir_fontes()                                    # exclusão do admin é respeitada
    assert len(radar.lista_fontes()) == 17
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "add", "termo": "segurança pública"})
    assert radar.casa_termo("Ana Oposiçãozinha na novela", radar._termos_norm(101)) is None      # palavra inteira
    assert radar.casa_termo("A deputada ANA OPOSICAO falou", radar._termos_norm(101)) == "Ana Oposição"

    ia = _IAFake()
    os.environ["GEMINI_API_KEY"] = "sk-teste"
    try:
        res = radar.ciclo([101], buscar=_buscar_fake, sessao=ia, ia=True)        # "Atualizar agora"
        assert res == {"portais": 3, "google": 1, "analisadas": 4}
        assert radar.ciclo([101], buscar=_buscar_fake, sessao=ia)["portais"] == 0      # já vistas
    finally:
        os.environ.pop("GEMINI_API_KEY", None)
    itens = {n["link"]: n for n in radar.lista(101)}
    assert set(itens) == {"https://g1.exemplo/1", "https://g1.exemplo/2", "https://poder.exemplo/9", "https://news.google/a"}
    g1 = itens["https://g1.exemplo/1"]
    assert g1["origem"] == "portal" and g1["fonte"] == "G1 Política" and g1["termo"] == "Ana Oposição"
    assert g1["resumo"] == "A deputada quer saber por que 40 obras estão paralisadas."
    assert g1["relevante"] is True and g1["tipo_acao"] == "Requerimento de informações" and g1["status"] == "Pendente"
    assert itens["https://g1.exemplo/2"]["termo"] == "segurança pública" and itens["https://g1.exemplo/2"]["relevante"] is False
    assert itens["https://poder.exemplo/9"]["fonte"] == "Poder360"
    gg = itens["https://news.google/a"]
    assert gg["origem"] == "google" and gg["fonte"] == "Folha de S.Paulo" and gg["titulo"] == "Deputada Ana Oposição visita hospital em SP"
    assert gg["relevante"] is None and "não pôde ser lida" in gg["justificativa"]
    pedido = ia.pedidos[0]
    assert pedido["_url"].endswith(f"/{radar.modelo()}:generateContent")
    assert "Liderança da Oposição" in pedido["systemInstruction"]["parts"][0]["text"]
    assert "deputado Ana Oposição (PL-SP)" in pedido["contents"][0]["parts"][0]["text"]
    assert [n["link"] for n in radar.lista(101, filtro="relevantes")] == ["https://g1.exemplo/1"]
    assert len(radar.lista(101, filtro="portal")) == 3 and len(radar.lista(101, termo="segurança pública")) == 1

    # tela: filtro, análise e acompanhamento pela equipe
    html = adm.get("/meu/101?secao=radar&filtro=relevantes").get_data(as_text=True)
    assert "Apresentar RIC ao Ministério sobre as 40 obras." in html and "Omissão do Executivo." in html
    assert "Campeonato" not in html and "Portais acompanhados" in html and "G1 Política" in html
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": g1["id"], "status": "Ação efetuada",
                                          "assessor": "Marcelo", "acao_efetuada": "RIC 1234/2026 protocolado"})
    html = adm.get("/meu/101?secao=radar&filtro=Ação efetuada").get_data(as_text=True)
    assert "RIC 1234/2026 protocolado" in html and "Marcelo" in html
    assert radar.lista(102) == []
    adm.post("/meu/102?secao=radar", data={"_csrf": tok, "acao": "item", "id": g1["id"], "status": "Pendente"})
    assert radar.lista(101, filtro="Ação efetuada")[0]["id"] == g1["id"]          # item de outro deputado: intocado
    html = adm.get("/meu/101?secao=visao").get_data(as_text=True)
    assert "Requerimento de informações" in html                               # selo da IA na visão geral

    # portais: admin acrescenta; quem não é admin não mexe
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "fonte_add", "nome": "Agência Câmara",
                                          "url": "https://www.camara.leg.br/noticias/rss"})
    assert "Agência Câmara" in {f["nome"] for f in radar.lista_fontes()}
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "fonte_add", "nome": "Ruim", "url": "ftp://x"})
    assert "endereço do feed RSS" in adm.get("/meu/101?secao=radar").get_data(as_text=True)
    tok_u = _tok(adm, "/usuarios")
    adm.post("/usuarios", data={"_csrf": tok_u, "acao": "criar", "login": "radar.leitor", "nome": "Leitor", "senha": "senha-segura-2"})
    uid = _q("SELECT id FROM usuarios WHERE login='radar.leitor'")[0][0]
    adm.post("/usuarios", data={"_csrf": tok_u, "acao": "vincular", "id": uid, "deputados": ["101"]})
    u = _cliente_usuario("radar.leitor", "senha-segura-2")
    tu = _tok(u, "/meu/101?secao=radar")
    assert u.post("/meu/101?secao=radar", data={"_csrf": tu, "acao": "fonte_del", "fonte": veja["id"]}).status_code == 403
    assert "Adicionar portal" not in u.get("/meu/101?secao=radar").get_data(as_text=True)

    # limpeza: notícia antiga sem acompanhamento sai; a trabalhada fica
    with engine.begin() as c:
        c.execute(text("UPDATE noticias SET coletado_em = :d"), {"d": datetime.now() - timedelta(days=radar.DIAS_NOTICIAS + 5)})
        radar.gravar_noticias(c, 101, "x", [])
    assert [n["link"] for n in radar.lista(101)] == ["https://g1.exemplo/1"]

    # agendamento a cada 2 horas
    radar.ciclo(None, buscar=lambda u: None)
    assert not radar.precisa_ciclo() and radar.precisa_ciclo(datetime.now() + timedelta(hours=radar.HORAS_CICLO, minutes=1))
    os.environ["AUTO_RADAR"] = "0"
    try:
        assert painel.radar_se_preciso() is False
    finally:
        os.environ.pop("AUTO_RADAR")
    assert radar.extrair_json('lixo {"relevante": false} lixo') == {"relevante": False}


def test_banco_antigo_ganha_colunas_novas():
    """Quem já tinha a tabela de notícias antes do radar novo recebe as colunas no boot."""
    from sqlalchemy import inspect
    with engine.begin() as c:
        c.execute(text("ALTER TABLE noticias DROP COLUMN acao_efetuada"))
        c.execute(text("ALTER TABLE noticias DROP COLUMN relevante"))
    assert "relevante" not in {x["name"] for x in inspect(engine).get_columns("noticias")}
    init_db()
    cols = {x["name"] for x in inspect(engine).get_columns("noticias")}
    assert {"relevante", "acao_efetuada", "origem", "resumo"} <= cols



def _minha_pauta_falsa(caminho):
    """Banco no formato do Minha Pauta (plenario-assessoria), com duas sessões."""
    import sqlite3
    db = sqlite3.connect(caminho)
    db.executescript("""
    CREATE TABLE notas (item_key TEXT PRIMARY KEY, evento_id INTEGER, ordem TEXT, resumo_materia TEXT, orientacao TEXT,
                        resumo_parecer TEXT, saved_by TEXT, saved_at TEXT, responsavel_username TEXT);
    CREATE TABLE pauta_cache_db (evento_id INTEGER PRIMARY KEY, json_pauta TEXT, last_updated TEXT, last_saved_by TEXT,
                                 fetched_at TEXT, reordered_at TEXT, reordered_by TEXT);
    CREATE TABLE extra_pauta (id INTEGER PRIMARY KEY AUTOINCREMENT, evento_id INTEGER NOT NULL, id_proposicao TEXT NOT NULL,
                              projeto TEXT, ementa TEXT, autor TEXT, relator TEXT, created_by TEXT, created_at TEXT);
    CREATE TABLE orientacoes_grupo (id INTEGER PRIMARY KEY AUTOINCREMENT, evento_id INTEGER, id_principal TEXT, grupo TEXT,
                                    orientacao TEXT, comentario TEXT, saved_by TEXT, saved_at TEXT);
    """)
    itens_novos = [
        {"ordem": "1", "id_principal": "2480001", "projeto": "PL 1087/2025", "projeto_original": "PL 1087/2025",
         "ementa": "Altera a Lei X.", "autor": "Ana Oposição", "relator": "Dep. Fulano", "situacao": "Aguardando",
         "secao": "Matéria sobre a mesa", "resumo_materia": "", "orientacao": "", "resumo_parecer": ""},
        {"ordem": "2", "id_principal": "2470045", "projeto": "REQ 10/2025 ao PEC 45/2025", "projeto_original": "REQ 10/2025 ao PEC 45/2025",
         "ementa": "Requer urgência.", "autor": "Bruno Governo", "relator": "Não atribuído", "situacao": "N/D", "secao": "N/D",
         "resumo_materia": "<p>cópia antiga no cache</p>", "orientacao": "SIM"},
        {"ordem": "3", "id_principal": "2440030", "projeto": "PDL 30/2025", "ementa": "Susta decreto.",
         "autor": "Ana Oposição", "relator": "Não atribuído", "situacao": "N/D", "secao": "N/D"},
    ]
    db.execute("INSERT INTO pauta_cache_db VALUES (?,?,?,?,?,?,?)", (9100, json.dumps(itens_novos), "2026-10-27 09:10:00",
                                                                    "Marcelo", "2026-10-27 08:00:00", None, None))
    db.execute("INSERT INTO pauta_cache_db VALUES (?,?,?,?,?,?,?)", (9050, json.dumps(itens_novos[:1]), "2026-10-20 10:00:00",
                                                                    "Luisa", None, None, None))
    db.execute("INSERT INTO notas VALUES (?,?,?,?,?,?,?,?,?)", ("PROP_2480001", 9050, "1",
        '<p><strong>Nota técnica.</strong> Vota SIM.</p><script>alert(1)</script><ul><li>ponto 1</li></ul>'
        '<a href="javascript:x()">ruim</a><a href="https://www.camara.leg.br/x">texto</a><img src=x onerror=alert(2)>',
        "NÃO", "Parecer favorável com substitutivo.", "Luisa", "2026-10-20 18:00:00", "luisa"))
    db.execute("INSERT INTO notas VALUES (?,?,?,?,?,?,?,?,?)", ("PROP_2470045", 9100, "2", "<p>nota nova</p>", "OBSTRUÇÃO",
                                                                "", "Marcelo", "2026-10-27 09:00:00", None))
    db.execute("INSERT INTO extra_pauta (evento_id, id_proposicao, projeto, ementa, autor, relator, created_by, created_at) "
               "VALUES (9100, '2490456', 'REQ 456/2025', 'Requer retirada.', 'Ana Oposição', '', 'Marcelo', '2026-10-27 09:05')")
    for g, o in (("PL", "NÃO"), ("NOVO", "NÃO"), ("oposicao", "OBSTRUÇÃO"), ("minoria", "")):
        db.execute("INSERT INTO orientacoes_grupo (evento_id, id_principal, grupo, orientacao, comentario) VALUES (9100,'2480001',?,?,?)",
                   (g, o, "acordo" if g == "PL" else ""))
    db.commit()
    db.close()


def test_plenario_com_pauta_e_notas_do_minha_pauta():
    from datetime import datetime, timedelta
    import app as painel
    import plenario
    adm = _cliente()
    os.environ.pop("MINHA_PAUTA_DATABASE_URL", None)
    html = adm.get("/plenario").get_data(as_text=True)
    assert "MINHA_PAUTA_DATABASE_URL" in html and 'class="ativa">Plenário' in html.replace("\n", "")
    assert plenario.sincronizar() is None and not plenario.precisa_sincronizar()
    caminho = os.path.join(_tmp, "minha_pauta.db")
    _minha_pauta_falsa(caminho)
    os.environ["MINHA_PAUTA_DATABASE_URL"] = f"sqlite:///{caminho}"
    orig = collector.get_json
    collector.get_json = lambda c: {"dados": {"dataHoraInicio": "2026-10-28T13:55", "descricaoTipo": "Sessão Deliberativa",
                                              "situacao": "Convocada", "localCamara": {"nome": "Plenário Principal - CD"}}}
    try:
        assert plenario.precisa_sincronizar()
        assert plenario.sincronizar() == 2
        assert not plenario.precisa_sincronizar()
        assert plenario.precisa_sincronizar(datetime.now() + timedelta(minutes=plenario.MINUTOS + 1))
        p = plenario.pauta()
        assert p["evento_id"] == 9100 and p["data"] == "2026-10-28" and p["hora"] == "13:55"
        assert p["total"] == 4 and p["com_nota"] == 2 and p["atualizado_por"] == "Marcelo"
        itens = {i["id_principal"]: i for i in p["itens"]}
        pl = itens["2480001"]
        assert pl["nota"]["orientacao"] == "NÃO" and pl["nota"]["saved_by"] == "Luisa"      # nota de sessão anterior vale
        assert pl["orientacoes_grupo"]["oposicao"]["orientacao"] == "OBSTRUÇÃO" and pl["url"].endswith("/2480001")
        assert itens["2470045"]["nota"]["resumo_materia"] == "<p>nota nova</p>"          # nota prevalece sobre o cache
        assert itens["2470045"]["projeto_original"] == "REQ 10/2025"
        assert not itens["2440030"]["tem_nota"]
        assert itens["2490456"]["eh_extra_pauta"] and itens["2490456"]["incluido_por"] == "Marcelo"
        assert [x["evento_id"] for x in plenario.pautas_recentes()] == [9100, 9050]
        assert [i["id_principal"] for i in plenario.pauta(filtro="com_nota")["itens"]] == ["2480001", "2470045"]

        html = adm.get("/plenario").get_data(as_text=True)
        assert "PL 1087/2025" in html and "Nota técnica." in html and "Parecer favorável com substitutivo." in html
        assert "<li>ponto 1</li>" in html and "<script>alert" not in html and "alert(" not in html and "javascript:" not in html
        assert 'href="https://www.camara.leg.br/x"' in html and "onerror" not in html
        assert "Oposição:" in html and "OBSTRUÇÃO" in html and "extrapauta" in html and "Sem nota da equipe" in html
        assert "28/10/2026" in html and "Salva no Minha Pauta por Marcelo" in html
        html = adm.get("/plenario?evento=9050").get_data(as_text=True)
        assert "Altera a Lei X." in html and "Susta decreto." not in html
        assert "Susta decreto." in adm.get("/plenario?filtro=sem_nota").get_data(as_text=True)
        tok = _tok(adm, "/plenario")
        r = adm.post("/plenario/atualizar", data={"_csrf": tok})
        assert r.status_code == 302 and "Pauta atualizada" in adm.get("/plenario").get_data(as_text=True)
        assert painel.plenario_se_preciso() is False                                   # acabou de copiar
        assert _anonimo().get("/plenario").status_code == 302                           # exige login
        html = adm.get("/orientacoes?opostas=0").get_data(as_text=True)
        assert 'href="/plenario"' in html                                               # aba sem os filtros de votação
        assert plenario.html_seguro("linha 1\nlinha <2>") == "linha 1<br>linha &lt;2&gt;"
        erro = Exception('connection to server at "10.0.0.1", port 5432 failed: FATAL:  password authentication failed for user "postgres"')
        assert "DATABASE_PUBLIC_URL" in plenario.explicar_erro(erro)
    finally:
        collector.get_json = orig
        os.environ.pop("MINHA_PAUTA_DATABASE_URL", None)


def test_atualizar_agora_e_etapa_diaria():
    import coleta_meu
    import meu
    feitos = []
    orig = coleta_meu.executar
    coleta_meu.executar = lambda codigos=None, agenda_tambem=True, ia=None: feitos.append((codigos, ia))
    try:
        adm = _cliente()
        tok = _tok(adm, "/meu/101?secao=radar")
        adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "atualizar"})
        import time
        for _ in range(50):
            if feitos:
                break
            time.sleep(0.05)
        assert feitos == [([101], True)]                  # o botão aciona a triagem por IA
        assert "Atualização iniciada" in adm.get("/meu/101?secao=radar").get_data(as_text=True)
    finally:
        coleta_meu.executar = orig
    for _ in range(50):
        if meu._lock.acquire(blocking=False):
            meu._lock.release()
            break
        time.sleep(0.05)




def test_agenda_historico():
    """Compromissos que já passaram saem dos próximos e vão para o histórico (mais recente primeiro)."""
    from datetime import datetime
    import meu
    agora = datetime(2026, 11, 3, 15, 0)
    dias = [
        {"data": "2026-11-01", "itens": [{"id": 1, "data": "2026-11-01", "hora": "10:00", "origem": "equipe"}]},
        {"data": "2026-11-03", "itens": [
            {"id": 2, "data": "2026-11-03", "hora": "09:00", "origem": "equipe"},           # passou
            {"id": 3, "data": "2026-11-03", "hora": "13:00", "origem": "camara"},           # tolerância de 3 h
            {"id": 4, "data": "2026-11-03", "hora": "10:00", "origem": "camara"},           # passou (+3 h)
            {"id": 5, "data": "2026-11-03", "hora": "14:00", "origem": "camara", "situacao": "Encerrada"},
            {"id": 6, "data": "2026-11-03", "hora": "09:00", "origem": "camara", "situacao": "Em Andamento"},
            {"id": 7, "data": "2026-11-03", "hora": None, "origem": "equipe"},              # sem hora: fica até o fim do dia
            {"id": 8, "data": "2026-11-03", "hora": "16:00", "origem": "equipe"}]},
        {"data": "2026-11-05", "itens": [{"id": 9, "data": "2026-11-05", "hora": "09:00", "origem": "camara"}]},
    ]
    prox, hist = meu.separar_agenda(dias, agora)
    assert [e["id"] for d in prox for e in d["itens"]] == [3, 6, 7, 8, 9]
    assert [d["data"] for d in hist] == ["2026-11-03", "2026-11-01"]
    assert sorted(e["id"] for e in hist[0]["itens"]) == [2, 4, 5]


def test_agenda_pdf():
    """Impressão da agenda: período escolhido, PDF válido e período inválido volta com aviso."""
    from datetime import date
    import agenda_pdf as ap
    ap.foto_redonda = lambda url, lado=360: None          # sem rede nos testes
    hoje = date(2026, 11, 4)                               # quarta-feira
    assert ap.periodo({"periodo": "semana"}, hoje)[:2] == (date(2026, 11, 2), date(2026, 11, 8))
    assert ap.periodo({"periodo": "proxima_semana"}, hoje)[:2] == (date(2026, 11, 9), date(2026, 11, 15))
    assert ap.periodo({"periodo": "mes"}, hoje)[:2] == (date(2026, 11, 1), date(2026, 11, 30))
    assert ap.periodo({"periodo": "data", "de": "2026-12-01"}, hoje)[:2] == (date(2026, 12, 1),) * 2
    assert ap.periodo({"periodo": "intervalo", "de": "2026-11-20", "ate": "2026-11-10"}, hoje)[:2] == \
        (date(2026, 11, 10), date(2026, 11, 20))
    for ruim in ({"periodo": "data"}, {"periodo": "intervalo", "de": "2026-01-01", "ate": "2026-12-31"}):
        try:
            ap.periodo(ruim, hoje)
            assert False, ruim
        except ValueError:
            pass
    adm = _cliente()
    r = adm.get("/meu/101/agenda.pdf?periodo=semana&descricao=1")
    assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data[:5] == b"%PDF-"
    r = adm.get("/meu/101/agenda.pdf?periodo=intervalo&de=2026-01-01")
    assert r.status_code == 302
    assert "Imprimir agenda" in adm.get("/meu/101?secao=agenda").get_data(as_text=True)


def test_importa_usuarios_do_minha_pauta():
    import base64
    import sqlite3
    import bcrypt
    import usuarios_mp
    from sqlalchemy import create_engine
    caminho = os.path.join(_tmp, "minha_pauta_usuarios.db")
    db = sqlite3.connect(caminho)
    db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, role TEXT, "
               "categoria TEXT, foto TEXT, nome_display TEXT, responsavel_pauta INTEGER)")
    h = lambda s: bcrypt.hashpw(s.encode(), bcrypt.gensalt(4)).decode()
    foto = "data:image/png;base64," + base64.b64encode(_png((10, 80, 160))).decode()
    db.executemany("INSERT INTO users (username, password, role, categoria, foto, nome_display) VALUES (?,?,?,?,?,?)", [
        ("admin", h("senha-do-mp"), "Admin", "geral", None, "Admin"),
        ("marcelo.uvara", h("marcelo123"), "Admin", "oposicao", foto, "Marcelo Uvara"),
        ("Luisa.Marreco", h("luisa123"), "Assessor", "minoria", foto, "Luisa Marreco"),
        ("PL", h("123"), "Assessor", "restrito", None, "Orientação"),
    ])
    db.commit()
    adm = _cliente()
    with create_engine(f"sqlite:///{caminho}").connect() as cf:
        r = usuarios_mp.importar(cf)
    assert {"marcelo.uvara", "luisa.marreco", "pl"} <= set(r["criados"]) and r["admins"] == ["marcelo.uvara"]
    assert "admin" in r["atualizados"]
    adms = {x[0] for x in _q("SELECT login FROM usuarios WHERE admin")}
    assert adms == {"marcelo.uvara"}                                       # só Marcelo é administrador
    nome, = _q("SELECT nome FROM usuarios WHERE login='luisa.marreco'")[0]
    assert nome == "Luisa Marreco"
    eq = dict(_q("SELECT login, equipe FROM usuarios WHERE login IN ('luisa.marreco','pl','admin')"))
    assert eq == {"luisa.marreco": "minoria", "pl": "restrito", "admin": "geral"}
    lid = _q("SELECT id FROM usuarios WHERE login='luisa.marreco'")[0][0]
    assert _q("SELECT origem FROM fotos_usuarios WHERE usuario_id = :u", u=lid)[0][0] == "minha_pauta"
    # login com a senha do Minha Pauta (bcrypt), que vira o hash do painel no 1º acesso
    u = _cliente_usuario("Luisa.Marreco", "luisa123")
    assert u.get("/orientacoes").status_code == 200
    assert _q("SELECT senha_hash FROM usuarios WHERE id = :u", u=lid)[0][0].startswith(("scrypt:", "pbkdf2:"))
    assert u.get("/orientacoes").status_code == 200                         # sessão continua após o rehash
    assert _cliente_usuario("luisa.marreco", "luisa123").get("/usuarios").status_code == 403  # não é admin
    m = _cliente_usuario("marcelo.uvara", "marcelo123")
    html = m.get("/usuarios").get_data(as_text=True)
    assert "Minoria (1)" in html and 'eq-sel eq-minoria' in html
    assert "<b>luisa.marreco</b>" in m.get("/usuarios?equipe=minoria").get_data(as_text=True)
    assert "<b>luisa.marreco</b>" not in m.get("/usuarios?equipe=oposicao").get_data(as_text=True)
    mid = _q("SELECT id FROM usuarios WHERE login='marcelo.uvara'")[0][0]
    m.post("/usuarios", data={"_csrf": _tok(m, "/usuarios"), "acao": "equipe", "id": mid, "equipe": "oposicao"})
    assert _q("SELECT equipe FROM usuarios WHERE id = :u", u=mid)[0][0] == "oposicao"
    assert "Importar do Minha Pauta" in html and "Só marcelo.uvara fica como administrador" in html
    c = _anonimo()
    tok = re.search(r'name="_csrf" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
    assert c.post("/login", data={"_csrf": tok, "login": "luisa.marreco", "senha": "errada"}).status_code == 200
    # reimportar não troca a senha que já foi convertida, a menos que mude no Minha Pauta
    with create_engine(f"sqlite:///{caminho}").connect() as cf:
        r2 = usuarios_mp.importar(cf)
    assert "luisa.marreco" not in r2["atualizados"]
    assert _cliente_usuario("luisa.marreco", "luisa123")
    db.execute("UPDATE users SET password = ? WHERE username = 'Luisa.Marreco'", (h("nova-senha-1"),))
    db.commit()
    with create_engine(f"sqlite:///{caminho}").connect() as cf:
        assert "luisa.marreco" in usuarios_mp.importar(cf)["atualizados"]
    assert _cliente_usuario("luisa.marreco", "nova-senha-1")
    assert usuarios_mp.ja_importou() and usuarios_mp.importar_se_preciso() is None
    # sem nenhum dos administradores previstos, ninguém perde o acesso
    os.environ["ADMINS_PAINEL"] = "fulano.inexistente"
    try:
        with create_engine(f"sqlite:///{caminho}").connect() as cf:
            assert usuarios_mp.importar(cf)["admins"] == []
        assert {x[0] for x in _q("SELECT login FROM usuarios WHERE admin")} == {"marcelo.uvara"}
    finally:
        os.environ.pop("ADMINS_PAINEL", None)
    # devolve o admin dos testes
    with engine.begin() as cx:
        cx.execute(text("UPDATE usuarios SET admin = :t WHERE login = 'admin'"), {"t": True})
        from werkzeug.security import generate_password_hash
        cx.execute(text("UPDATE usuarios SET senha_hash = :h WHERE login = 'admin'"),
                   {"h": generate_password_hash("senha-de-teste-123")})


def test_radar_qualquer_noticia_vira_solicitacao_com_responsavel():
    from datetime import date, datetime, timedelta
    from db import noticias
    from sqlalchemy import insert as ins
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "rita", "nome": "Rita Souza", "senha": "senha-segura-1"})
    with engine.begin() as c:
        nid = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Ministério muda regra do Pix",
                                             link="https://exemplo.com/pix", fonte="Folha", publicado=datetime.now(),
                                             origem="google", relevante=False, justificativa="Sem pertinência",
                                             analisado_em=datetime.now())).inserted_primary_key[0]
        nid2 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Notícia ainda não analisada",
                                              link="https://exemplo.com/x", origem="portal", fonte="Agência",
                                              publicado=datetime.now())).inserted_primary_key[0]
    html = adm.get("/meu/101?secao=radar").get_data(as_text=True)
    bloco = html.split(f'id="n{nid}"')[1].split("</article>")[0]
    assert 'name="responsavel"' in bloco and "Atribuir responsável / gerar ação" in bloco and "Rita Souza" in bloco
    assert 'name="responsavel"' in html.split(f'id="n{nid2}"')[1].split("</article>")[0]     # mesmo sem análise da IA
    tok = _tok(adm, "/meu/101?secao=radar")
    prazo = (date.today() + timedelta(days=2)).isoformat()
    r = adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": nid, "responsavel": "rita",
                                                "status": "Pendente", "prazo": prazo, "tarefa": "Avaliar RIC ao BC"})
    assert r.status_code == 302
    sid, = _q("SELECT solicitacao_id FROM noticias WHERE id = :n", n=nid)[0]
    tit, resp, pz, st, desc, sol = _q("SELECT titulo, responsavel, prazo, status, descricao, solicitante FROM solicitacoes "
                                      "WHERE id = :s", s=sid)[0]
    assert tit == "Radar: Ministério muda regra do Pix" and resp == "rita" and pz == prazo and st == "aberta"
    assert "https://exemplo.com/pix" in desc and "Avaliar RIC ao BC" in desc and sol == "Radar de notícias"
    assert _q("SELECT assessor FROM noticias WHERE id = :n", n=nid)[0][0] == "Rita Souza"
    # aviso de tarefa na tela inicial da Rita
    rita = _cliente_usuario("rita", "senha-segura-1")
    inicio = rita.get("/orientacoes").get_data(as_text=True)
    assert "Radar: Ministério muda regra do Pix" in inicio and "Nova tarefa atribuída a você" in inicio
    # salvar de novo não duplica; "Em análise" vira "em andamento"
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": nid, "responsavel": "rita", "status": "Em análise"})
    assert _q("SELECT COUNT(*) FROM solicitacoes WHERE titulo LIKE 'Radar: Ministério%'")[0][0] == 1
    assert _q("SELECT status FROM solicitacoes WHERE id = :s", s=sid)[0][0] == "andamento"
    html = adm.get("/meu/101?secao=radar&filtro=Em análise").get_data(as_text=True)
    assert "Ministério muda regra do Pix" in html and "ver solicitação" in html                     # filtro vale p/ qualquer notícia
    # ação efetuada conclui a solicitação e leva ao clipping
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": nid, "responsavel": "rita",
                                            "status": "Ação efetuada", "acao_efetuada": "RIC 900/2026 protocolado ao BC"})
    st, res, ds, clip = _q("SELECT status, resumo_realizado, data_solucao, no_clipping FROM solicitacoes WHERE id = :s", s=sid)[0]
    assert st == "concluida" and res == "RIC 900/2026 protocolado ao BC" and ds == date.today().isoformat() and clip
    assert "RIC 900/2026 protocolado ao BC" in adm.get("/meu/101?secao=clipping").get_data(as_text=True)
    assert "Radar: Ministério" not in rita.get("/orientacoes").get_data(as_text=True)              # saiu das pendências
    # e o caminho inverso: reabrir a solicitação devolve a notícia para "Pendente"
    t2 = _tok(adm, "/meu/101?secao=solicitacoes")
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "status", "id": sid, "status": "aberta"})
    assert _q("SELECT status FROM noticias WHERE id = :n", n=nid)[0][0] == "Pendente"
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "concluir", "id": sid, "no_clipping": "1",
                                                  "resumo": "Resposta do BC recebida"})
    assert _q("SELECT status, acao_efetuada FROM noticias WHERE id = :n", n=nid)[0] == ("Ação efetuada", "Resposta do BC recebida")
    # sem responsável: só acompanha a notícia, sem solicitação
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": nid2, "status": "Em análise"})
    assert _q("SELECT status, solicitacao_id FROM noticias WHERE id = :n", n=nid2)[0] == ("Em análise", None)
    # excluir a solicitação solta a notícia
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "excluir", "id": sid})
    assert _q("SELECT solicitacao_id FROM noticias WHERE id = :n", n=nid)[0][0] is None


def test_tutorial_e_convite_no_primeiro_acesso():
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "novato", "nome": "Novato", "senha": "senha-segura-1"})
    u = _cliente_usuario("novato", "senha-segura-1")
    html = u.get("/orientacoes").get_data(as_text=True)
    assert "Primeira vez por aqui?" in html and 'href="/ajuda"' in html
    t = u.get("/ajuda").get_data(as_text=True)
    assert "Tutorial rápido" in t and "SEM PROPOSIÇÃO DO DEPUTADO" in t and "Relatório de realizações" in t
    assert "Administração" not in t                                   # só para administradores
    assert "Primeira vez por aqui?" not in u.get("/orientacoes").get_data(as_text=True)   # abrir o tutorial dispensa
    assert "Administração" in adm.get("/ajuda").get_data(as_text=True)
    n2 = "novato2"
    adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": n2, "nome": "N2", "senha": "senha-segura-1"})
    u2 = _cliente_usuario(n2, "senha-segura-1")
    tk = _tok(u2, "/orientacoes")
    u2.post("/ajuda/dispensar", data={"_csrf": tk})
    assert "Primeira vez por aqui?" not in u2.get("/orientacoes").get_data(as_text=True)
    assert _anonimo().get("/ajuda").status_code == 302


def test_selecao_da_ia_distribui_topicos_para_a_oposicao():
    import random
    from datetime import datetime, timedelta
    import questoes
    import selecao_ia as si
    from db import noticias, temas_radar
    from sqlalchemy import insert as ins, delete as dele
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    for login, nome in (("lianna.souza", "Lianna Souza"), ("marcelo.uvara2", "Marcelo Uvara"), ("marcelo.oliveira", "Marcelo Oliveira"),
                        ("elyesley.silva", "Elyesley Silva"), ("vinicius.melo", "Vinicius Melo"), ("luiz.garibaldi", "Luiz Garibaldi"),
                        ("andre.alencar", "André Alencar")):
        adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": login, "nome": nome, "senha": "senha-segura-1"})
    with engine.begin() as c:
        c.execute(text("UPDATE usuarios SET equipe = 'oposicao' WHERE login IN ('lianna.souza','marcelo.uvara2','elyesley.silva','vinicius.melo','andre.alencar')"))
        c.execute(text("UPDATE usuarios SET equipe = 'minoria' WHERE login IN ('marcelo.oliveira','luiz.garibaldi')"))
        c.execute(text("UPDATE usuarios SET ativo = :f WHERE login = 'marcelo.uvara'"), {"f": False})   # do teste anterior
    eq = si.equipes()
    assert eq["comissao"] == ["lianna.souza"]
    assert eq["outros"] == ["marcelo.uvara2", "elyesley.silva", "vinicius.melo", "luiz.garibaldi", "andre.alencar"]
    assert si.nao_encontrados() == []
    # notícias de dois temas
    agora = datetime.now()
    with engine.begin() as c:
        c.execute(dele(noticias).where(noticias.c.codigo_deputado == 102))
        c.execute(ins(temas_radar).values(codigo_deputado=102, termo="segurança pública"))
        ids = {}
        for i, (termo, tit) in enumerate([("Bruno Governo", "Bruno Governo critica ministro da Justiça"),
                                          ("Bruno Governo", "Bruno Governo cobra ministro sobre presídios"),
                                          ("Bruno Governo", "Bruno Governo apresenta projeto sobre Pix"),
                                          ("segurança pública", "Facções avançam no Nordeste"),
                                          ("segurança pública", "Governo corta verba da PF"),
                                          ("segurança pública", "Facções dominam presídios")]):
            ids[i] = c.execute(ins(noticias).values(codigo_deputado=102, termo=termo, titulo=tit, link=f"https://n/{i}",
                                                    fonte="G1", origem="google", publicado=agora - timedelta(days=1))).inserted_primary_key[0]
        c.execute(ins(noticias).values(codigo_deputado=102, termo="Bruno Governo", titulo="Notícia antiga", link="https://n/old",
                                       origem="google", publicado=agora - timedelta(days=30)))
    resposta = {"temas": [
        {"tema": "Bruno Governo", "topicos": [
            {"topico": "Cobranças ao ministro da Justiça sobre presídios", "area": "segurança pública", "resumo": "Duas notícias.",
             "instrumento": "Requerimento de convocação de ministro", "tipo": "outros",
             "acao_sugerida": "Requerimento de convocação do ministro da Justiça na CSPCCO para explicar a crise nos presídios federais",
             "noticias": [ids[0], ids[1], 999999]},
            {"topico": "Projeto do deputado sobre o Pix", "area": "Economia", "resumo": "Uma notícia.", "instrumento": "Nota à imprensa",
             "tipo": "outros", "acao_sugerida": "Nota à imprensa do Líder defendendo o projeto e rebatendo a taxação do Pix",
             "noticias": [ids[2]]},
            {"topico": "Lula", "area": "Política", "instrumento": "Nota à imprensa", "acao_sugerida": "Nota criticando o presidente pela fala",
             "noticias": [ids[0]]},                                                   # título sem contexto: descartado
            {"topico": "Fala do ministro em entrevista", "area": "Política", "instrumento": "Discurso em Plenário",
             "acao_sugerida": "Avaliar as notícias", "noticias": [ids[1]]}]},       # providência genérica: descartada
        {"tema": "Segurança Pública", "topicos": [
            {"topico": "Avanço das facções no Nordeste", "area": "Segurança Pública", "instrumento": "RIC",
             "acao_sugerida": "RIC ao Ministério da Justiça pedindo dados de presos ligados a facções por estado do Nordeste",
             "tipo": "outros", "noticias": [ids[3], ids[5]]},
            {"topico": "Corte de verbas da Polícia Federal", "area": "Inventada", "instrumento": "Projeto de Lei (PL)",
             "acao_sugerida": "PL que proíbe contingenciamento das verbas de custeio da Polícia Federal", "tipo": "xyz",
             "noticias": [ids[4]]}]}]}
    pedidos = []
    orig_cfg, orig_ia = questoes.configurado, questoes.chamar_ia
    questoes.configurado = lambda: True
    questoes.chamar_ia = lambda msg, *a, **k: (pedidos.append(msg), "Aqui está:\n" + json.dumps(resposta))[1]
    try:
        tok = _tok(adm, "/meu/102?secao=radar&filtro=selecao")
        html = adm.get("/meu/102?secao=radar&filtro=selecao").get_data(as_text=True)
        assert "Seleção da IA" in html and "Nenhuma seleção ainda" in html and "Distribuição por sorteio" in html
        antes_sols = _q("SELECT COUNT(*) FROM solicitacoes")[0][0]
        random.seed(3)
        r = adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_gerar"})
        assert r.status_code == 302 and "#lote-" in r.headers["Location"]
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia
    assert "Notícia antiga" not in pedidos[0] and "### Tema: segurança pública" in pedidos[0]
    assert "últimas 72 horas" in pedidos[0] and "(G1)" in pedidos[0] and "1 veículos" in pedidos[0]
    assert "MAIS COMENTADOS" in si.SISTEMA and "MAIOR NÚMERO POSSÍVEL" in si.SISTEMA
    # nada vira solicitação sem confirmação humana
    assert _q("SELECT COUNT(*) FROM solicitacoes")[0][0] == antes_sols
    sel = si.ultimo_lote(102)
    assert sel["total"] == 4 and sel["pendente"] == 4 and set(sel["temas"]) == {"Bruno Governo", "segurança pública"}
    tops = {t["topico"]: t for ts in sel["temas"].values() for t in ts}
    assert "Lula" not in tops and "Fala do ministro em entrevista" not in tops
    assert all(t["status"] == "pendente" and not t["responsavel"] and not t["solicitacao_id"] for t in tops.values())
    cob = tops["Cobranças ao ministro da Justiça sobre presídios"]
    assert cob["tipo"] == "comissao" and cob["area"] == "Segurança Pública" and len(cob["noticias_l"]) == 2
    pf = tops["Corte de verbas da Polícia Federal"]
    assert pf["tipo"] == "outros" and pf["area"] == "Outros" and pf["instrumento"] == "Projeto de Lei (PL)"
    assert tops["Avanço das facções no Nordeste"]["instrumento"] == "Requerimento de Informação (RIC)"
    assert si.n_pendentes(102) == 4
    html = adm.get("/meu/102?secao=radar&filtro=selecao").get_data(as_text=True)
    assert "Seleção da IA — pendentes de abertura" in html and "4 tópicos aguardando" in html
    assert f"Lote</span> <b>{sel['gerado_em'].strftime('%d/%m/%Y')} às {sel['gerado_em'].strftime('%H:%M')}</b>" in html
    assert "Cobranças ao ministro da Justiça sobre presídios" in html and "CSPCCO para explicar" in html
    assert 'class="sel-inst">Requerimento de convocação de ministro' in html and 'class="area-chip">Economia' in html
    assert "Abrir solicitação" in html and "Abrir solicitações selecionadas" in html and "ver solicitação" not in html
    assert "✨ Seleção da IA (4)" in adm.get("/meu/102?secao=radar").get_data(as_text=True)
    li = _cliente_usuario("lianna.souza", "senha-segura-1")
    assert "Cobranças ao ministro da Justiça" not in li.get("/orientacoes").get_data(as_text=True)   # sem tarefa ainda
    # abrir um só, com sorteio → comissão → Lianna
    r = adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "um": cob["id"],
                                                              f"resp_{cob['id']}": si.SORTEAR})
    assert r.status_code == 302 and f"#t{cob['id']}" in r.headers["Location"]
    sol = _q("SELECT responsavel, solicitante, prazo, area, descricao, criado_por, atribuido_por FROM solicitacoes "
             "WHERE titulo = 'Seleção da IA: Cobranças ao ministro da Justiça sobre presídios'")
    assert len(sol) == 1 and sol[0][0] == "lianna.souza" and sol[0][1] == "Seleção da IA (radar)" and sol[0][2]
    assert sol[0][3] == "Segurança Pública" and "1. Requerimento de convocação de ministro: Requerimento de convocação do ministro" in sol[0][4]
    assert "Seleção da IA de " in sol[0][4] and sol[0][5] == "admin" and sol[0][6] == "admin"
    assert _q("SELECT solicitacao_id IS NOT NULL FROM noticias WHERE id = :n", n=ids[0])[0][0]
    assert "Seleção da IA: Cobranças ao ministro da Justiça sobre presídios" in li.get("/orientacoes").get_data(as_text=True)
    # abrir de novo o mesmo: não duplica
    assert si.abrir(102, [cob["id"]], "admin") == []
    # vários de uma vez: um com responsável escolhido, os outros sorteados sem repetir
    pix, fac, pfid = (tops[k]["id"] for k in ("Projeto do deputado sobre o Pix", "Avanço das facções no Nordeste",
                                               "Corte de verbas da Polícia Federal"))
    r = adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "modo": "abrir",
                                                              "ids": [pix, fac], f"resp_{pix}": "andre.alencar",
                                                              f"resp_{fac}": si.SORTEAR, f"resp_{pfid}": "vinicius.melo"})
    resp = dict(_q("SELECT topico, responsavel FROM selecao_ia WHERE id IN (:a, :b)", a=pix, b=fac))
    assert resp["Projeto do deputado sobre o Pix"] == "andre.alencar" and resp["Avanço das facções no Nordeste"] in eq["outros"]
    assert si.n_pendentes(102) == 1                                                         # PF continua pendente
    # descartar e voltar
    adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "descartar_um": pfid})
    assert si.n_pendentes(102) == 0
    html = adm.get("/meu/102?secao=radar&filtro=selecao").get_data(as_text=True)
    assert "1 descartado neste lote" in html and "aberta por" in html and "ver solicitação" in html
    adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "restaurar_um": pfid})
    assert si.n_pendentes(102) == 1
    adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "modo": "abrir"})
    assert "Marque pelo menos um tópico" in adm.get("/meu/102?secao=radar&filtro=selecao").get_data(as_text=True)
    html = adm.get("/meu/102?secao=solicitacoes").get_data(as_text=True)
    assert '<span class="area-chip">Segurança Pública</span>' in html
    # equipes editáveis
    adm.post("/meu/102?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_equipes",
                                                          "comissao": ["lianna.souza", "vinicius.melo"], "outros": ["andre.alencar"]})
    assert si.equipes() == {"comissao": ["lianna.souza", "vinicius.melo"], "outros": ["andre.alencar"]}
    assert not si.precisa_gerar(102, datetime.now().replace(hour=12))                        # já gerou hoje
    assert not si.precisa_gerar(102, datetime.now().replace(hour=6) + timedelta(days=1))     # antes das 7h
    assert si.precisa_gerar(102, datetime.now().replace(hour=8) + timedelta(days=1))
    # sem IA: não gera nada (nada de palavras soltas)
    antes = _q("SELECT COUNT(*) FROM solicitacoes")[0][0]
    try:
        si.gerar(102)
        assert False, "deveria exigir a chave"
    except ValueError as e:
        assert "GEMINI_API_KEY" in str(e)
    # IA respondendo só coisas genéricas duas vezes: erro, sem criar solicitações
    questoes.configurado = lambda: True
    questoes.chamar_ia = lambda *a, **k: json.dumps({"temas": [{"tema": "Bruno Governo", "topicos": [
        {"topico": "Lula", "instrumento": "Nota", "acao_sugerida": "Avaliar notícias"}]}]})
    try:
        si.gerar(102)
        assert False
    except ValueError as e:
        assert "não devolveu uma seleção utilizável" in str(e)
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia
    assert _q("SELECT COUNT(*) FROM solicitacoes")[0][0] == antes
    # limpeza do que a versão por palavras gerou
    from db import selecao_ia as tab, solicitacoes as tsol
    with engine.begin() as c:
        sid_lixo = c.execute(ins(tsol).values(codigo_deputado=102, titulo="Seleção da IA: Flavio", status="aberta")).inserted_primary_key[0]
        c.execute(ins(tab).values(codigo_deputado=102, lote="2026-01-01T08:00:00", tema="x", topico="Flavio",
                                  acao_sugerida="Avaliar as notícias e propor a providência cabível.", solicitacao_id=sid_lixo))
    assert si.limpar_selecao_por_palavras() == 1
    assert not _q("SELECT id FROM solicitacoes WHERE id = :s", s=sid_lixo)
    with engine.begin() as c:
        c.execute(text("UPDATE usuarios SET ativo = :t WHERE login = 'marcelo.uvara'"), {"t": True})


def test_area_automatica_e_hora_de_criacao():
    import areas
    adm = _cliente()
    tok = _tok(adm, "/meu/101?secao=solicitacoes")
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "nova", "titulo": "RIC sobre falta de vacinas nas UBS",
                                                  "descricao": "Pedido sobre o SUS"})
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": tok, "acao": "nova", "titulo": "Nota sobre o acordo com a Venezuela"})
    with engine.begin() as c:
        c.execute(text("UPDATE solicitacoes SET area = NULL WHERE titulo LIKE 'RIC sobre falta%' OR titulo LIKE 'Nota sobre o acordo%'"))
    while areas.classificar(esperar=True):
        pass
    a = dict(_q("SELECT titulo, area FROM solicitacoes WHERE titulo LIKE 'RIC sobre falta%' OR titulo LIKE 'Nota sobre o acordo%'"))
    assert a == {"RIC sobre falta de vacinas nas UBS": "Saúde", "Nota sobre o acordo com a Venezuela": "Política Externa"}
    assert not _q("SELECT id FROM solicitacoes WHERE area IS NULL")                   # todas ficam com área
    html = adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    assert '<span class="area-chip">Saúde</span>' in html and "criada em " in html
    assert re.search(r"criada em \d{2}/\d{2}/\d{4} às \d{2}:\d{2}", html)
    import meu
    from datetime import datetime, timezone
    assert meu.data_hora(datetime(2026, 11, 3, 21, 55, tzinfo=timezone.utc)) == "03/11/2026 às 18:55"


def test_trocar_responsavel_e_criar_pelo_radar_com_sorteio():
    from datetime import datetime
    import selecao_ia as si
    from db import noticias
    from sqlalchemy import insert as ins
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    for login, nome in (("lia.com", "Lia Comissão"), ("out.um", "Outro Um"), ("out.dois", "Outro Dois")):
        adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": login, "nome": nome, "senha": "senha-segura-1"})
    si.salvar_equipes(["lia.com"], ["out.um", "out.dois"])
    assert si.tipo_do_texto("Requerimento de convocação do ministro") == "comissao"
    assert si.tipo_do_texto("Nota à imprensa sobre o Pix") == "outros"
    with engine.begin() as c:
        n1 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Ministro some de audiência",
                                            link="https://n/a1", origem="google", publicado=datetime.now(), relevante=True,
                                            tipo_acao="Requerimento de convocação", acao_sugerida="Convocar o ministro na comissão")
                       ).inserted_primary_key[0]
        n2 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Preço do arroz dispara",
                                            link="https://n/a2", origem="google", publicado=datetime.now())).inserted_primary_key[0]
        n3 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Outra alta de preços",
                                            link="https://n/a3", origem="google", publicado=datetime.now())).inserted_primary_key[0]
    tok = _tok(adm, "/meu/101?secao=radar")
    html = adm.get("/meu/101?secao=radar").get_data(as_text=True)
    assert "＋ Criar solicitação" in html and "sortear pelos critérios" in html
    # sem responsável + "Criar solicitação": sorteia pelo tipo
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": n1, "status": "Pendente", "criar": "1"})
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": n2, "status": "Pendente", "criar": "1",
                                            "tarefa": "Nota à imprensa sobre a inflação dos alimentos"})
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": n3, "status": "Pendente", "criar": "1"})
    r1, r2, r3 = (_q("SELECT s.responsavel FROM noticias n JOIN solicitacoes s ON s.id = n.solicitacao_id WHERE n.id = :n", n=x)[0][0]
                  for x in (n1, n2, n3))
    assert r1 == "lia.com"                                                         # convocação → comissão
    assert {r2, r3} == {"out.um", "out.dois"}                                       # equilibra a carga entre os de outros
    assert "sorteado pelos critérios" in adm.get("/meu/101?secao=radar").get_data(as_text=True)
    # trocar o responsável direto na solicitação (e a notícia acompanha)
    sid = _q("SELECT solicitacao_id FROM noticias WHERE id = :n", n=n2)[0][0]
    t2 = _tok(adm, "/meu/101?secao=solicitacoes")
    html = adm.get(f"/meu/101?secao=solicitacoes&abrir={sid}").get_data(as_text=True)
    assert "Trocar responsável…" in html
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "responsavel", "id": sid, "responsavel": "lia.com"})
    assert _q("SELECT responsavel, visto_em FROM solicitacoes WHERE id = :s", s=sid)[0] == ("lia.com", None)
    assert _q("SELECT assessor FROM noticias WHERE id = :n", n=n2)[0][0] == "Lia Comissão"
    assert "Responsável: Lia Comissão." in adm.get("/meu/101?secao=solicitacoes").get_data(as_text=True)
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "responsavel", "id": sid, "responsavel": "__sortear__"})
    assert _q("SELECT responsavel FROM solicitacoes WHERE id = :s", s=sid)[0][0] in ("out.um", "out.dois")
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "responsavel", "id": sid, "responsavel": ""})
    assert _q("SELECT responsavel FROM solicitacoes WHERE id = :s", s=sid)[0][0] is None
    # nova solicitação manual com sorteio
    adm.post("/meu/101?secao=solicitacoes", data={"_csrf": t2, "acao": "nova", "titulo": "Audiência pública sobre o Pix",
                                                  "responsavel": "__sortear__"})
    assert _q("SELECT responsavel FROM solicitacoes WHERE titulo = 'Audiência pública sobre o Pix'")[0][0] == "lia.com"


if __name__ == "__main__":
    for nome, fn in list(globals().items()):
        if nome.startswith("test_"):
            fn()
            print("ok", nome)


PAGINA_NOTICIA = """<html><head><title>Ignorado</title>
<meta property="og:title" content="Hospital do DF fecha UTI por falta de m&eacute;dicos - Correio Braziliense">
<meta property="og:site_name" content="Correio Braziliense">
<meta name="description" content="Pacientes foram transferidos às pressas.">
<meta property="article:published_time" content="2026-11-02T14:30:00-03:00">
</head><body>...</body></html>"""


def test_radar_pesquisa_e_inclusao_manual():
    from datetime import datetime
    import radar
    with engine.begin() as c:
        c.execute(text("DELETE FROM noticias"))
        radar.gravar_noticias(c, 101, "saúde", [
            {"titulo": "Obras paradas em São Paulo", "link": "https://a.exemplo/1", "fonte": "G1", "resumo": "Saúde e educação"},
            {"titulo": "Campeonato termina", "link": "https://a.exemplo/2", "fonte": "Poder360"}], origem="portal")
    # pesquisa: sem acento, várias palavras, em qualquer campo
    assert [n["link"] for n in radar.lista(101, busca="sao paulo")] == ["https://a.exemplo/1"]
    assert [n["link"] for n in radar.lista(101, busca="SAUDE obras")] == ["https://a.exemplo/1"]
    assert [n["link"] for n in radar.lista(101, busca="poder360")] == ["https://a.exemplo/2"]
    assert radar.lista(101, busca="inexistente") == []

    # inclusão manual: lê os metadados da página
    pag = lambda u: (PAGINA_NOTICIA, u)
    nid, nova = radar.incluir_manual(101, {"link": "https://correio.exemplo/uti", "termo": ""}, "admin", baixar_=pag)
    assert nova
    n = next(x for x in radar.lista(101, filtro="manual"))
    assert n["id"] == nid and n["titulo"] == "Hospital do DF fecha UTI por falta de médicos"
    assert n["fonte"] == "Correio Braziliense" and n["resumo"] == "Pacientes foram transferidos às pressas."
    assert n["publicado"] == datetime(2026, 11, 2, 14, 30) and n["termo"] == "Inclusão manual" and n["status"] == "Pendente"
    assert radar.incluir_manual(101, {"link": "https://correio.exemplo/uti"}, baixar_=pag) == (nid, False)   # repetida
    with pytest.raises(ValueError):
        radar.incluir_manual(101, {"link": "correio sem http"})

    def falha(u):
        raise ValueError("HTTP 403")
    with pytest.raises(ValueError, match="título manualmente"):
        radar.incluir_manual(101, {"link": "https://bloqueado.exemplo/x"}, baixar_=falha)
    nid2, _ = radar.incluir_manual(101, {"link": "https://bloqueado.exemplo/x", "titulo": "Matéria fechada",
                                         "termo": "saúde", "publicado": "2026-11-03"}, baixar_=falha)
    n2 = next(x for x in radar.lista(101) if x["id"] == nid2)
    assert n2["fonte"] == "bloqueado.exemplo" and n2["termo"] == "saúde" and n2["publicado"] == datetime(2026, 11, 3)

    # busca avulsa no Google Notícias marca o que já está no radar
    web = radar.buscar_google(101, "Ana Oposição", buscar=_buscar_fake)
    assert web and web[0]["ja_id"] is None and web[0]["fonte"] == "Folha de S.Paulo"

    # tela: pesquisa, botão do Google, resultados com "Incluir" e inclusão pelo formulário
    adm = _cliente()
    html = adm.get("/meu/101?secao=radar&q=obras").get_data(as_text=True)
    assert "Obras paradas em São Paulo" in html and "Campeonato termina" not in html
    assert "Buscar “obras” no Google Notícias" in html and "Incluir notícia pelo link" in html
    assert "Incluídas manualmente (2)" in html
    assert "Incluída manualmente" in adm.get("/meu/101?secao=radar&filtro=manual").get_data(as_text=True)
    import radar as rd
    orig = rd.baixar
    rd.baixar = _buscar_fake
    try:
        html = adm.get("/meu/101?secao=radar&q=Ana%20Oposi%C3%A7%C3%A3o&web=1").get_data(as_text=True)
    finally:
        rd.baixar = orig
    assert "Deputada Ana Oposição visita hospital em SP" in html and "＋ Incluir" in html
    tok = _tok(adm, "/meu/101?secao=radar")
    r = adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "manual", "link": web[0]["link"],
                                               "titulo": web[0]["titulo"], "fonte": web[0]["fonte"], "q": "Ana Oposição"})
    assert r.status_code == 302 and "web=1" in r.headers["Location"]
    assert any(x["link"] == web[0]["link"] and x["origem"] == "manual" for x in radar.lista(101))
    assert radar.buscar_google(101, "Ana Oposição", buscar=_buscar_fake)[0]["ja_id"]
    r = adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "manual", "link": "nada"})
    assert "link completo" in adm.get("/meu/101?secao=radar").get_data(as_text=True)


def test_agenda_proxima_traz_sessao_do_plenario_convocada_depois():
    """Sessão convocada depois da coleta diária aparece na atualização dos próximos dias; dia com
    falha na API fica como estava."""
    from datetime import date, datetime, timedelta
    import app as painel
    import coleta_meu
    import meu
    from db import agenda
    from sqlalchemy import delete as dele
    hoje = coleta_meu.hoje_brt()
    amanha = hoje + timedelta(days=1)
    with engine.begin() as c:
        c.execute(dele(agenda).where(agenda.c.origem == "camara"))
        c.execute(text("DELETE FROM meta WHERE chave = :k"), {"k": coleta_meu.CHAVE_AGENDA_PROXIMA})
    # coleta diária da manhã: só a reunião da comissão
    manha = {hoje: [_evento(95001, hoje.isoformat(), "10:00", "CCJC", "Reunião Deliberativa Ordinária")],
             amanha: [_evento(95003, amanha.isoformat(), "09:00", "CFT", "Audiência Pública")]}
    orig = coleta_meu.pauta
    coleta_meu.pauta = lambda eid: []
    try:
        coleta_meu.atualizar_agenda_proxima(hoje, dias=1, ler_dia=lambda d: manha.get(d, []))
        assert {r[0] for r in _q("SELECT chave FROM agenda WHERE origem='camara'")} == {"E95001", "E95003"}
        assert not coleta_meu.precisa_agenda_proxima()
        assert coleta_meu.precisa_agenda_proxima(datetime.now() + timedelta(minutes=31))
        # depois: o Presidente convoca a sessão deliberativa; a API falha para amanhã
        tarde = {hoje: manha[hoje] + [_evento(95002, hoje.isoformat(), "13:55", "PLEN",
                                              "Sessão Deliberativa Extraordinária", "Plenário")]}
        def ler(d):
            if d not in tarde:
                raise RuntimeError("Falha ao obter /eventos após 7 tentativas")
            return tarde[d]
        coleta_meu.atualizar_agenda_proxima(hoje, dias=1, ler_dia=ler)
    finally:
        coleta_meu.pauta = orig
    chaves = {r[0] for r in _q("SELECT chave FROM agenda WHERE origem='camara'")}
    assert chaves == {"E95001", "E95002", "E95003"}          # amanhã (falha) preservado
    # aparece na agenda do deputado (Plenário vale para todos) e em "próximos" antes do horário
    from app import app as _app
    with _app.test_request_context("/"):
        from flask import g as _g
        _g.usuario = {"id": 1, "login": "admin", "admin": True}
        dias = meu.agenda_deputado(101, hoje, hoje, so_dele=True)
    plen = next(e for d in dias for e in d["itens"] if e["chave"] == "E95002")
    assert plen["titulo"] == "Plenário · Sessão Deliberativa Extraordinária" and plen["membro"]
    prox, _ = meu.separar_agenda(dias, datetime.combine(hoje, datetime.min.time()) + timedelta(hours=11, minutes=34))
    assert any(e["chave"] == "E95002" for d in prox for e in d["itens"])
    # agendador: roda quando passou o intervalo; AUTO_AGENDA=0 desliga
    os.environ["AUTO_AGENDA"] = "0"
    try:
        assert painel.agenda_proxima_se_preciso() is False
    finally:
        os.environ.pop("AUTO_AGENDA", None)


def test_agenda_relida_ao_acessar():
    import time
    from datetime import datetime, timedelta
    import coleta_meu
    chamadas = []
    orig = coleta_meu.atualizar_agenda_proxima

    def falso(*a, **k):
        chamadas.append(1)
        time.sleep(0.3)
        coleta_meu._gravar_meta(coleta_meu.CHAVE_AGENDA_PROXIMA, datetime.now().isoformat(timespec="seconds"))
    coleta_meu.atualizar_agenda_proxima = falso
    os.environ["AGENDA_AO_ACESSAR"] = "1"
    try:
        with engine.begin() as c:
            c.execute(text("DELETE FROM meta WHERE chave = :k"), {"k": coleta_meu.CHAVE_AGENDA_PROXIMA})
        adm = _cliente()
        html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)
        assert "Conferindo a agenda com a Câmara" in html and 'data-rodando="1"' in html
        st = adm.get("/meu/101/agenda/status").get_json()
        assert st["rodando"] is True
        adm.get("/meu/101?secao=agenda")                      # segunda abertura durante a leitura: não duplica
        for _ in range(50):
            if not coleta_meu.status_agenda_proxima()["rodando"]:
                break
            time.sleep(0.05)
        st = adm.get("/meu/101/agenda/status").get_json()
        assert st["rodando"] is False and st["atualizado"] and chamadas == [1]
        html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)   # acabou de ler: não relê de novo
        assert chamadas == [1] and "conferida com a Câmara agora há pouco" in html and 'data-rodando="0"' in html
        assert coleta_meu.reler_agenda_ao_acessar(datetime.now() + timedelta(seconds=61))   # passado 1 min, relê
        for _ in range(50):
            if not coleta_meu.status_agenda_proxima()["rodando"]:
                break
            time.sleep(0.05)
        assert chamadas == [1, 1]
        assert _anonimo().get("/meu/101/agenda/status").status_code in (302, 401, 403)
    finally:
        coleta_meu.atualizar_agenda_proxima = orig
        os.environ["AGENDA_AO_ACESSAR"] = "0"


def test_alerta_8_de_janeiro_retirado():
    import alertas
    from datetime import datetime
    from db import termos_alerta
    from sqlalchemy import insert as ins
    with engine.begin() as c:
        c.execute(text("DELETE FROM meta WHERE chave = 'alertas:retirado_8_de_janeiro'"))
        c.execute(text("DELETE FROM termos_alerta WHERE termo = '8 de janeiro'"))
        c.execute(ins(termos_alerta).values(termo="8 de janeiro", criado_por="padrão", criado_em=datetime.now()))
    assert "8 de janeiro" not in alertas.TERMOS_PADRAO
    assert "8 de janeiro" not in alertas.termos()                  # banco já existente: sai da lista salva
    assert "anistia" in alertas.termos()
    alertas.adicionar("8 de janeiro", "admin")                     # se a equipe quiser de volta, fica
    assert "8 de janeiro" in alertas.termos()
    alertas.remover("8 de janeiro")


def test_selecao_devolve_as_abertas_pela_ia_e_mantem_lotes():
    """Solicitações abertas sozinhas pela versão anterior voltam a pendentes (as já trabalhadas ficam); lotes
    antigos com pendentes continuam visíveis, cada um com dia e hora."""
    from datetime import datetime
    import selecao_ia as si
    from db import anexos, meta, noticias, selecao_ia as tab, solicitacoes as tsol
    from sqlalchemy import insert as ins
    with engine.begin() as c:
        c.execute(text("DELETE FROM selecao_ia WHERE codigo_deputado = 103"))
        c.execute(text("DELETE FROM meta WHERE chave = :k"), {"k": si.CHAVE_DEVOLVIDAS})
        def velho(topico, status="aberta", resumo=None, anexo=False, lote="2026-11-04T07:05:00"):
            sid = c.execute(ins(tsol).values(codigo_deputado=103, titulo="Seleção da IA: " + topico, status=status,
                                             responsavel="out.um", resumo_realizado=resumo,
                                             solicitante="Seleção da IA (radar)")).inserted_primary_key[0]
            if anexo:
                c.execute(ins(anexos).values(solicitacao_id=sid, nome="x.pdf"))
            nid = c.execute(ins(noticias).values(codigo_deputado=103, termo="t", titulo=topico, link=f"https://v/{sid}",
                                                 origem="google", solicitacao_id=sid)).inserted_primary_key[0]
            rid = c.execute(ins(tab).values(codigo_deputado=103, lote=lote, tema="t", topico=topico, tipo="outros",
                                            acao_sugerida="Nota à imprensa sobre o caso", noticias=json.dumps([nid]),
                                            responsavel="out.um", solicitacao_id=sid,
                                            criado_em=datetime.now())).inserted_primary_key[0]
            return rid, sid, nid
        intocada = velho("Tópico intocado")
        andamento = velho("Tópico em andamento", status="andamento")
        com_anexo = velho("Tópico com anexo", anexo=True)
        outro_lote = velho("Tópico do lote de ontem", lote="2026-11-03T07:10:00")
    assert si.devolver_abertas_pela_ia() == 2
    assert si.devolver_abertas_pela_ia() == 0                                   # roda uma vez só
    assert not _q("SELECT id FROM solicitacoes WHERE id IN (:a, :b)", a=intocada[1], b=outro_lote[1])
    assert _q("SELECT status, solicitacao_id, responsavel FROM selecao_ia WHERE id = :i", i=intocada[0])[0] == ("pendente", None, None)
    assert _q("SELECT solicitacao_id FROM noticias WHERE id = :n", n=intocada[2])[0][0] is None
    for rid, sid, _ in (andamento, com_anexo):
        assert _q("SELECT status, solicitacao_id FROM selecao_ia WHERE id = :i", i=rid)[0] == ("aberta", sid)
    ls = si.lotes(103)
    assert [l["lote"] for l in ls] == ["2026-11-04T07:05:00", "2026-11-03T07:10:00"]
    assert ls[0]["pendente"] == 1 and ls[0]["aberta"] == 2 and ls[1]["pendente"] == 1
    r = _cliente().get("/meu/103?secao=radar&filtro=selecao")
    if r.status_code == 200:
        html = r.get_data(as_text=True)
        assert "Lote</span> <b>04/11/2026 às 07:05</b>" in html and "Lote</span> <b>03/11/2026 às 07:10</b>" in html


def test_prelista_envio_pelo_whatsapp_e_aprovacao_da_chefia():
    """Notícias de qualquer filtro e tópicos da Seleção da IA vão para a pré-lista; o envio gera imagem e link
    público; a chefia aprova parte, escolhe analista ou sorteia; o resto fica recusado."""
    import random
    from datetime import datetime, timedelta
    from urllib.parse import unquote
    import prelista as pl
    import selecao_ia as si
    from db import noticias, selecao_ia as tab
    from sqlalchemy import insert as ins
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    for login, nome in (("ana.com", "Ana Comissão"), ("beto.out", "Beto Outros"), ("caio.out", "Caio Outros")):
        adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": login, "nome": nome, "senha": "senha-segura-1"})
    si.salvar_equipes(["ana.com"], ["beto.out", "caio.out"])
    agora = datetime.now()
    with engine.begin() as c:
        c.execute(text("DELETE FROM prelista")); c.execute(text("DELETE FROM prelista_envios"))
        n1 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Ministro falta à comissão de novo",
                                            link="https://p/1", fonte="Folha", origem="google", publicado=agora, relevante=True,
                                            tipo_acao="Requerimento de convocação", acao_sugerida="Convocar o ministro na comissão",
                                            status="Em análise")).inserted_primary_key[0]
        n2 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Preço da gasolina sobe pela 3ª vez",
                                            link="https://p/2", fonte="G1", origem="portal", publicado=agora)).inserted_primary_key[0]
        n3 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Notícia que ninguém quer",
                                            link="https://p/3", origem="google", publicado=agora)).inserted_primary_key[0]
        t1 = c.execute(ins(tab).values(codigo_deputado=101, lote=agora.replace(microsecond=0).isoformat(), tema="Ana Oposição",
                                       topico="Fila do INSS passa de 2 milhões", area="Previdência", tipo="outros",
                                       instrumento="Requerimento de Informação (RIC)", status="pendente", noticias=json.dumps([n2]),
                                       acao_sugerida="RIC ao Ministério da Previdência sobre a fila", criado_em=agora)).inserted_primary_key[0]
    tok = _tok(adm, "/meu/101?secao=radar")
    # em qualquer filtro há "Abrir solicitação" e "Enviar à pré-lista"
    for filtro in ("", "relevantes", "Em análise", "portal"):
        html = adm.get(f"/meu/101?secao=radar&filtro={filtro}").get_data(as_text=True)
        assert "＋ Abrir solicitação" in html and "📋 Enviar à pré-lista" in html and "📋 Pré-lista" in html, filtro
    for nid in (n1, n2, n3):
        r = adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "prelista_add", "id": nid, "filtro": "relevantes"})
        assert r.status_code == 302
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "prelista_add", "id": n1})          # repetida
    adm.post("/meu/101?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "pre_um": t1})
    assert pl.contagem(101) == 4 and _q("SELECT status FROM selecao_ia WHERE id = :i", i=t1)[0][0] == "prelista"
    html = adm.get("/meu/101?secao=radar").get_data(as_text=True)
    assert "📋 Pré-lista (4)" in html and "📋 na pré-lista" in html
    # retirar um e devolver o tópico; enviar de novo
    item_t1 = _q("SELECT id FROM prelista WHERE origem = 'selecao' AND ref_id = :i", i=t1)[0][0]
    adm.post("/meu/101?secao=radar&filtro=prelista", data={"_csrf": tok, "acao": "prelista_remover", "item": item_t1})
    assert _q("SELECT status FROM selecao_ia WHERE id = :i", i=t1)[0][0] == "pendente" and pl.contagem(101) == 3
    adm.post("/meu/101?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "modo": "prelista", "ids": [t1]})
    html = adm.get("/meu/101?secao=radar&filtro=prelista").get_data(as_text=True)
    assert "Pré-lista para aprovação da chefia" in html and "Fila do INSS passa de 2 milhões" in html
    assert "Gerar imagem e link para o WhatsApp" in html
    # gerar o envio
    r = adm.post("/meu/101?secao=radar&filtro=prelista", data={"_csrf": tok, "acao": "prelista_enviar"})
    assert r.status_code == 302 and "envio=" in r.headers["Location"]
    e = pl.aberta(101)
    assert len(e["itens"]) == 4 and e["status"] == "aguardando" and pl.contagem(101) == 4 and pl.envios(101) == []
    # o que entra depois vai para a MESMA pré-lista (mesmo link) até a chefia responder
    with engine.begin() as c:
        n5 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Entrou depois do envio",
                                            link="https://p/5", origem="google", publicado=agora)).inserted_primary_key[0]
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "prelista_add", "id": n5})
    e = pl.aberta(101)
    assert len(e["itens"]) == 5 and pl.contagem(101) == 5 and len(_q("SELECT id FROM prelista_envios WHERE status='aguardando'")) == 1
    assert pl.gerar_envio(101, "admin") == e["id"]                                         # não abre outra
    assert "aguardando a chefia" in adm.get("/meu/101?secao=radar").get_data(as_text=True)
    html = adm.get("/meu/101?secao=radar&filtro=prelista").get_data(as_text=True)
    assert "Pré-lista aberta" in html and "incluído depois" in html and "Reenviar pelo WhatsApp" in html
    assert "Gerar imagem e link para o WhatsApp" not in html and "Entrou depois do envio" in html
    # duas listas abertas (versão anterior) são juntadas na mais antiga
    from db import prelista_envios as tenv
    with engine.begin() as c:
        e_dup = c.execute(ins(tenv).values(codigo_deputado=101, token="duplicada-xyz", status="aguardando", criado_por="admin",
                                           criado_em=agora, expira_em=agora + timedelta(days=7))).inserted_primary_key[0]
        c.execute(text("UPDATE prelista SET envio_id = :d WHERE ref_id = :n AND origem = 'noticia'"), {"d": e_dup, "n": n5})
    assert pl.consolidar(101) == e["id"]
    assert _q("SELECT status FROM prelista_envios WHERE id = :i", i=e_dup)[0][0] == "cancelada"
    assert len(pl.aberta(101)["itens"]) == 5
    item_n5 = _q("SELECT id FROM prelista WHERE ref_id = :n AND origem = 'noticia'", n=n5)[0][0]
    html = adm.get(f"/meu/101?secao=radar&filtro=prelista&envio={e['id']}").get_data(as_text=True)
    assert "Enviar pelo WhatsApp" in html and "https://wa.me/?text=" in html and f"/aprovar/{e['token']}" in html
    wa = unquote(re.search(r'href="https://wa.me/\?text=([^"]+)"', html).group(1))
    assert "Pré-lista de providências" in wa and "1. Ministro falta à comissão de novo" in wa and e["token"] in wa
    assert "5. Entrou depois do envio" in wa
    assert "aguardando a chefia" in adm.get("/meu/101?secao=radar").get_data(as_text=True)
    img = adm.get(f"/meu/101/prelista/{e['id']}.png")
    assert img.status_code == 200 and img.data[:8] == b"\x89PNG\r\n\x1a\n" and len(img.data) > 5000
    # página pública: sem login
    anon = _anonimo()
    pub = anon.get(f"/aprovar/{e['token']}")
    page = pub.get_data(as_text=True)
    assert pub.status_code == 200 and "Pré-lista para aprovação" in page and "Fila do INSS" in page
    assert 'property="og:image"' in page and "Beto Outros" in page and "Sortear" in page
    assert anon.get(f"/aprovar/{e['token']}/imagem.png").data[:4] == b"\x89PNG"
    assert anon.get("/aprovar/token-que-nao-existe").status_code == 404
    assert anon.get("/meu/101?secao=radar&filtro=prelista").status_code == 302           # o painel continua fechado
    csrf = re.search(r'name="_csrf" value="([^"]+)"', page).group(1)
    ids = {it["titulo"]: it["id"] for it in e["itens"]}
    vistos = [i for t, i in ids.items() if t != "Entrou depois do envio"]          # como se tivesse entrado com a página aberta
    i_min, i_gas, i_inss, i_nao = (ids[k] for k in ("Ministro falta à comissão de novo", "Preço da gasolina sobe pela 3ª vez",
                                                    "Fila do INSS passa de 2 milhões", "Notícia que ninguém quer"))
    assert "Marque pelo menos uma" in anon.post(f"/aprovar/{e['token']}", data={"_csrf": csrf, "nome": "Chefe"}).get_data(as_text=True)
    random.seed(1)
    r = anon.post(f"/aprovar/{e['token']}", data={"_csrf": csrf, "nome": "Dra. Chefe de Gabinete", "vistos": vistos,
                                                  "itens": [i_min, i_gas, i_inss], f"resp_{i_min}": pl.SORTEAR,
                                                  f"resp_{i_gas}": "caio.out", f"resp_{i_inss}": pl.SORTEAR,
                                                  f"resp_{i_nao}": "beto.out"})
    page = r.get_data(as_text=True)
    assert "Pré-lista respondida por Dra. Chefe de Gabinete" in page and "3 solicitações criadas" in page
    assert "Caio Outros" in page and "não aprovada" in page
    sols = {t: (resp, sol, por) for t, resp, sol, por in _q(
        "SELECT titulo, responsavel, solicitante, criado_por FROM solicitacoes WHERE solicitante = 'Pré-lista aprovada pela chefia'")}
    assert sols["Radar: Ministro falta à comissão de novo"][0] == "ana.com"               # convocação → comissão (sorteio)
    assert sols["Radar: Preço da gasolina sobe pela 3ª vez"][0] == "caio.out"            # escolhido pela chefia
    assert sols["Seleção da IA: Fila do INSS passa de 2 milhões"][0] in ("beto.out", "caio.out")
    assert "Radar: Notícia que ninguém quer" not in sols and len(sols) == 3
    assert all(v[2] == "Pré-lista · Dra. Chefe de Gabinete" for v in sols.values())
    assert _q("SELECT status, solicitacao_id IS NOT NULL FROM selecao_ia WHERE id = :i", i=t1)[0] == ("aberta", 1)
    assert _q("SELECT solicitacao_id IS NOT NULL, assessor FROM noticias WHERE id = :n", n=n1)[0] == (1, "Ana Comissão")
    assert _q("SELECT solicitacao_id FROM noticias WHERE id = :n", n=n3)[0][0] is None
    desc = _q("SELECT descricao FROM solicitacoes WHERE titulo = 'Radar: Ministro falta à comissão de novo'")[0][0]
    assert "Aprovada na pré-lista por Dra. Chefe de Gabinete" in desc and "responsável sorteado" in desc and "https://p/1" in desc
    ana = _cliente_usuario("ana.com", "senha-segura-1")
    assert "Radar: Ministro falta à comissão de novo" in ana.get("/orientacoes").get_data(as_text=True)    # aviso de tarefa
    # link vale uma vez
    r = anon.post(f"/aprovar/{e['token']}", data={"_csrf": csrf, "itens": [i_nao]})
    assert "Pré-lista respondida" in r.get_data(as_text=True) and len(_q(
        "SELECT id FROM solicitacoes WHERE solicitante = 'Pré-lista aprovada pela chefia'")) == 3
    html = adm.get("/meu/101?secao=radar&filtro=prelista").get_data(as_text=True)
    assert "Respondida por Dra. Chefe de Gabinete" in html and "3 aprovadas, 1 recusada" in html
    assert _q("SELECT status, envio_id FROM prelista WHERE id = :i", i=item_n5)[0] == ("na_lista", None)   # não foi recusado
    assert pl.contagem(101) == 1 and "Pré-listas encerradas" in html and "Gerar imagem e link" in html
    pl.remover(101, item_n5)
    # cancelar um envio devolve os itens; envio expirado não aceita resposta
    with engine.begin() as c:
        n4 = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Outra",
                                            link="https://p/4", origem="google", publicado=agora)).inserted_primary_key[0]
    pl.adicionar_noticia(101, n4, "admin")
    e2 = pl.envio_por_id(101, pl.gerar_envio(101, "admin"))
    assert pl.cancelar_envio(101, e2["id"]) and pl.contagem(101) == 1
    assert "não está mais disponível" in anon.get(f"/aprovar/{e2['token']}").get_data(as_text=True)
    e3 = pl.envio_por_id(101, pl.gerar_envio(101, "admin"))
    with engine.begin() as c:
        c.execute(text("UPDATE prelista_envios SET expira_em = :d WHERE id = :i"), {"d": agora - timedelta(days=1), "i": e3["id"]})
    assert "expirou" in anon.get(f"/aprovar/{e3['token']}").get_data(as_text=True)
    try:
        pl.responder(e3["token"], {e3["itens"][0]["id"]: pl.SORTEAR}, "x")
        assert False
    except ValueError:
        pass
    # notícia já com solicitação não entra
    try:
        pl.adicionar_noticia(101, n1, "admin")
        assert False
    except ValueError as ex:
        assert "já tem solicitação" in str(ex)


def test_ia_sugere_alternativas_curtas_com_vies_de_oposicao():
    import questoes
    import radar
    import selecao_ia as si
    from datetime import datetime
    from db import noticias, selecao_ia as tab
    from sqlalchemy import insert as ins
    # linha editorial nos dois prompts
    for prompt in (radar.SISTEMA, si.SISTEMA):
        assert "OPOSIÇÃO ao governo federal atual" in prompt and "Não fique em cima do" in prompt
        assert "valores caros à oposição" in prompt and "não invente" in prompt
    assert "2 a 3" in radar.SISTEMA and "NO MÁXIMO 20 palavras" in radar.SISTEMA and '"alternativas"' in radar.SISTEMA
    assert "2 a 3 ALTERNATIVAS" in si.SISTEMA and "NO MÁXIMO 20 palavras" in si.SISTEMA
    # radar: grava as alternativas (curtas, sem instrumento repetido); a 1ª vira tipo_acao/acao_sugerida
    with engine.begin() as c:
        nid = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Governo esconde gastos do cartão",
                                             link="https://alt/1", origem="google", publicado=datetime.now())).inserted_primary_key[0]
    longa = " ".join(["palavra"] * 45)
    resp = {"relevante": True, "categoria": "Gastos públicos / corrupção", "justificativa": "Falta de transparência.",
            "alternativas": [{"tipo_acao": "Requerimento de informações", "acao": "RIC à Casa Civil cobrando os gastos do cartão corporativo"},
                             {"tipo_acao": "Requerimento de informações", "acao": "repetida"},
                             {"tipo_acao": "Denúncia ao TCU/MPF", "acao": longa},
                             {"tipo_acao": "Nota à imprensa", "acao": "Nota do Líder denunciando o sigilo dos gastos"}]}
    orig_cfg, orig_ia = questoes.configurado, questoes.chamar_ia
    questoes.configurado = lambda: True
    questoes.chamar_ia = lambda *a, **k: json.dumps(resp)
    try:
        assert radar.analisar(101, ids=[nid]) == 1
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia
    n = next(x for x in radar.lista(101) if x["id"] == nid)
    assert [a["instrumento"] for a in n["alts"]] == ["Requerimento de informações", "Denúncia ao TCU/MPF", "Nota à imprensa"]
    assert n["tipo_acao"] == "Requerimento de informações" and n["acao_sugerida"].startswith("RIC à Casa Civil")
    assert len(n["alts"][1]["acao"].split()) <= radar.MAX_PALAVRAS_ALT and n["alts"][1]["acao"].endswith("…")
    adm = _cliente()
    html = adm.get("/meu/101?secao=radar&filtro=relevantes").get_data(as_text=True)
    assert "Caminhos possíveis — escolha um" in html and f'data-usar="tarefa-{nid}"' in html and "Nota do Líder denunciando" in html
    # ao abrir pelo radar, a solicitação leva a escolha e as alternativas
    tok = _tok(adm, "/meu/101?secao=radar")
    adm.post("/meu/101?secao=radar", data={"_csrf": tok, "acao": "item", "id": nid, "status": "Pendente", "criar": "1",
                                            "tarefa": "Nota à imprensa: Nota do Líder denunciando o sigilo dos gastos"})
    desc = _q("SELECT s.descricao FROM solicitacoes s JOIN noticias n ON n.solicitacao_id = s.id WHERE n.id = :n", n=nid)[0][0]
    assert "O que fazer: Nota à imprensa: Nota do Líder" in desc and "Alternativas sugeridas pela IA" in desc
    assert "2. Denúncia ao TCU/MPF:" in desc
    # registro antigo (sem alternativas) continua aparecendo
    assert radar.alternativas_de({"tipo_acao": "PEC", "acao_sugerida": "PEC X"}) == [{"instrumento": "PEC", "acao": "PEC X"}]
    # seleção: alternativas validadas; ao abrir, a escolhida vira o "caminho escolhido"
    ok = si._topico_ok({"topico": "Sigilo nos gastos do cartão corporativo", "area": "Corrupção e Transparência", "tipo": "outros",
                        "alternativas": [{"instrumento": "RIC", "acao": "RIC à Casa Civil cobrando a abertura dos gastos"},
                                         {"instrumento": "Nota à imprensa", "acao": "Avaliar"},              # genérica: fora
                                         {"instrumento": "Requerimento de convocação de ministro",
                                          "acao": "Convocar o ministro da Casa Civil para explicar o sigilo"},
                                         {"instrumento": "Inventado", "acao": "algo"}]})
    assert [a["instrumento"] for a in ok["alternativas"]] == ["Requerimento de Informação (RIC)", "Requerimento de convocação de ministro"]
    assert ok["instrumento"] == "Requerimento de Informação (RIC)" and ok["tipo"] == "outros"
    with engine.begin() as c:
        tid = c.execute(ins(tab).values(codigo_deputado=101, lote="2026-11-05T09:00:00", tema="Ana Oposição", topico=ok["topico"],
                                        area=ok["area"], tipo="outros", instrumento=ok["instrumento"], acao_sugerida=ok["acao_sugerida"],
                                        alternativas=json.dumps(ok["alternativas"]), noticias="[]", status="pendente",
                                        criado_em=datetime.now())).inserted_primary_key[0]
    html = adm.get("/meu/101?secao=radar&filtro=selecao").get_data(as_text=True)
    assert f'name="alt_{tid}" value="1"' in html and "Escolha o caminho:" in html
    adm.post("/meu/101?secao=radar&filtro=selecao", data={"_csrf": tok, "acao": "selecao_decidir", "um": tid, f"alt_{tid}": "1"})
    desc = _q("SELECT s.descricao FROM solicitacoes s JOIN selecao_ia t ON t.solicitacao_id = s.id WHERE t.id = :t", t=tid)[0][0]
    assert "Caminho escolhido (Requerimento de convocação de ministro): Convocar o ministro" in desc
    assert "Outras alternativas sugeridas pela IA:\n1. Requerimento de Informação (RIC): RIC à Casa Civil" in desc


def test_reanalise_das_relevantes_recentes_ganha_alternativas():
    import questoes
    import radar
    from datetime import datetime, timedelta
    from db import noticias
    from sqlalchemy import insert as ins
    agora = datetime.now()
    with engine.begin() as c:
        c.execute(text("DELETE FROM meta WHERE chave = :k"), {"k": radar.CHAVE_REANALISE})
        c.execute(text("UPDATE noticias SET alternativas = '[]' WHERE alternativas IS NULL"))   # isola o teste
        def nova(tit, dias, rel=True, sid=None):
            return c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo=tit, link=f"https://re/{tit}",
                                                  origem="google", publicado=agora - timedelta(days=dias), relevante=rel,
                                                  tipo_acao="Ofício", acao_sugerida="Sugestão antiga e longa", status="Em análise",
                                                  assessor="Fulano", solicitacao_id=sid)).inserted_primary_key[0]
        recente = nova("Recente relevante", 1, sid=4242)
        vira_nao = nova("IA agora acha que não", 2)
        antiga = nova("Antiga", 20)
        irrelevante = nova("Irrelevante", 1, rel=False)
    respostas = {"Recente relevante": {"relevante": True, "categoria": "Saúde pública", "justificativa": "Falha do governo.",
                                       "alternativas": [{"tipo_acao": "Requerimento de convocação", "acao": "Convocar o ministro da Saúde"},
                                                        {"tipo_acao": "Nota à imprensa", "acao": "Nota denunciando o descaso"}]},
                 "IA agora acha que não": {"relevante": False, "alternativas": [], "justificativa": "x"}}
    chamadas = []
    orig_cfg, orig_ia = questoes.configurado, questoes.chamar_ia
    questoes.configurado = lambda: True
    def ia(msg, *a, **k):
        tit = re.search(r"Título: (.+)", msg).group(1)
        chamadas.append(tit)
        return json.dumps(respostas[tit])
    questoes.chamar_ia = ia
    try:
        assert radar.reanalisar_alternativas() == 1
        assert radar.reanalisar_alternativas() == 0                       # roda uma vez só
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia
    assert sorted(chamadas) == ["IA agora acha que não", "Recente relevante"]  # antigas e irrelevantes ficam de fora
    r = _q("SELECT tipo_acao, acao_sugerida, status, assessor, solicitacao_id, relevante FROM noticias WHERE id = :i", i=recente)[0]
    assert r[:2] == ("Requerimento de convocação", "Convocar o ministro da Saúde") and r[2:5] == ("Em análise", "Fulano", 4242)
    assert json.loads(_q("SELECT alternativas FROM noticias WHERE id = :i", i=recente)[0][0])[1]["instrumento"] == "Nota à imprensa"
    assert _q("SELECT acao_sugerida, relevante FROM noticias WHERE id = :i", i=vira_nao)[0] == ("Sugestão antiga e longa", True)
    # IA fora do ar no meio: não marca como concluída
    with engine.begin() as c:
        c.execute(text("DELETE FROM meta WHERE chave = :k"), {"k": radar.CHAVE_REANALISE})
    questoes.configurado = lambda: True
    questoes.chamar_ia = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("timeout"))
    try:
        radar.reanalisar_alternativas()
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia
    assert not _q("SELECT valor FROM meta WHERE chave = :k", k=radar.CHAVE_REANALISE)


def test_prelista_acompanha_as_sugestoes_atuais():
    import prelista as pl
    from datetime import datetime
    from db import noticias
    from sqlalchemy import insert as ins
    with engine.begin() as c:
        c.execute(text("DELETE FROM prelista")); c.execute(text("DELETE FROM prelista_envios"))
        nid = c.execute(ins(noticias).values(codigo_deputado=101, termo="Ana Oposição", titulo="Sugestão vai mudar",
                                             link="https://sinc/1", origem="google", publicado=datetime.now(), relevante=True,
                                             tipo_acao="Ofício", acao_sugerida="Sugestão antiga e longa demais")).inserted_primary_key[0]
    pl.adicionar_noticia(101, nid, "admin")
    eid = pl.gerar_envio(101, "admin")
    e = pl.envio_por_id(101, eid)
    assert e["itens"][0]["alts"] == [{"instrumento": "Ofício", "acao": "Sugestão antiga e longa demais"}]
    novas = [{"instrumento": "Requerimento de convocação", "acao": "Convocar o ministro"},
             {"instrumento": "Nota à imprensa", "acao": "Nota denunciando o caso"}]
    with engine.begin() as c:       # como faz a reanálise do radar
        c.execute(text("UPDATE noticias SET alternativas = :a, tipo_acao = 'Requerimento de convocação', "
                       "acao_sugerida = 'Convocar o ministro' WHERE id = :i"), {"a": json.dumps(novas), "i": nid})
    e = pl.aberta(101)
    it = e["itens"][0]
    assert it["alts"] == novas and it["acao"] == "Convocar o ministro" and it["tipo"] == "comissao"
    page = _anonimo().get(f"/aprovar/{e['token']}").get_data(as_text=True)
    assert "Convocar o ministro" in page and "Nota denunciando o caso" in page and "Sugestão antiga" not in page
    assert pl.sincronizar() == 0                                           # nada mais a mudar
    # depois de respondida, o item fica como foi aprovado
    pl.responder(e["token"], {it["id"]: pl.SORTEAR}, "Chefe")
    with engine.begin() as c:
        c.execute(text("UPDATE noticias SET alternativas = :a WHERE id = :i"),
                  {"a": json.dumps([{"instrumento": "PEC", "acao": "Outra"}]), "i": nid})
    pl.sincronizar()
    assert json.loads(_q("SELECT alternativas FROM prelista WHERE id = :i", i=it["id"])[0][0]) == novas


def test_api_de_tarefas_para_o_minha_pauta():
    from datetime import datetime
    from db import solicitacoes
    from sqlalchemy import insert as ins
    anon = _anonimo()
    r = anon.get("/api/tarefas?login=admin")
    assert r.status_code == 503 and r.get_json()["erro"] == "sem_token"           # sem TAREFAS_TOKEN: desligado
    os.environ["TAREFAS_TOKEN"] = "chave-secreta-123"
    try:
        assert anon.get("/api/tarefas?login=admin").status_code == 403
        assert anon.get("/api/tarefas?login=admin", headers={"X-Painel-Token": "errada"}).status_code == 403
        with engine.begin() as c:
            sid = c.execute(ins(solicitacoes).values(codigo_deputado=101, titulo="RIC sobre o apagão", status="aberta",
                                                     responsavel="tarefa.mp", prazo="2026-11-10", atribuido_em=datetime.now(),
                                                     criado_em=datetime.now())).inserted_primary_key[0]
            c.execute(ins(solicitacoes).values(codigo_deputado=101, titulo="Concluída", status="concluida", responsavel="tarefa.mp"))
        r = anon.get("/api/tarefas?login=Tarefa.MP", headers={"X-Painel-Token": "chave-secreta-123"})
        d = r.get_json()
        assert r.status_code == 200 and d["total"] == 1 and d["novas"] == 1 and d["url"].endswith("/orientacoes")
        assert d["itens"][0]["titulo"] == "RIC sobre o apagão" and d["itens"][0]["url"].endswith(f"abrir={sid}#s{sid}")
        assert "descricao" not in d["itens"][0]
        d = anon.get("/api/tarefas?login=ninguem", headers={"X-Painel-Token": "chave-secreta-123"}).get_json()
        assert d["total"] == 0 and d["usuario_encontrado"] is False
        # login diferente no Minha Pauta: casa pelo nome exibido
        adm = _cliente()
        tok = _tok(adm, "/usuarios")
        adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "tarefa.mp", "nome": "Tárefa Pauta", "senha": "senha-segura-1"})
        d = anon.get("/api/tarefas?login=outro.login&nome=Tarefa%20Pauta", headers={"X-Painel-Token": "chave-secreta-123"}).get_json()
        assert d["login"] == "tarefa.mp" and d["total"] == 1 and d["usuario_encontrado"] is True
    finally:
        os.environ.pop("TAREFAS_TOKEN", None)


def test_selecao_gerar_roda_em_segundo_plano_quando_a_ia_demora():
    """O botão não prende a requisição (o gunicorn mata em 120 s): responde 'em andamento' e grava o lote depois."""
    import threading
    import questoes
    import selecao_ia as si
    from db import engine as eng, noticias
    from sqlalchemy import insert as ins
    from datetime import datetime as dt
    with eng.begin() as c:
        nid = c.execute(ins(noticias).values(codigo_deputado=104, termo="saúde", titulo="Fila do SUS cresce",
                                             fonte="G1", publicado=dt.now(), link="https://x/fila-sus-104")).inserted_primary_key[0]
    libera = threading.Event()
    resposta = {"temas": [{"tema": "saúde", "topicos": [
        {"topico": "Crescimento da fila do SUS", "area": "Saúde",
         "alternativas": [{"instrumento": "RIC", "acao": "RIC ao Ministério da Saúde cobrando o tamanho da fila por estado"},
                          {"instrumento": "Nota à imprensa", "acao": "Nota do Líder denunciando a fila recorde do SUS"}],
         "tipo": "outros", "noticias": [nid]},
        {"topico": "Falta de médicos nos postos", "area": "Saúde",
         "alternativas": [{"instrumento": "Indicação ao Executivo", "acao": "Indicação ao Ministério da Saúde para reforçar o Mais Médicos nas capitais"}],
         "tipo": "outros", "noticias": [nid]}]}]}

    def lenta(*a, **k):
        libera.wait(10)
        return json.dumps(resposta)
    orig_cfg, orig_ia, orig_esp = questoes.configurado, questoes.chamar_ia, si.ESPERA_BOTAO
    questoes.configurado, questoes.chamar_ia = (lambda: True), lenta
    try:
        r = si.gerar_em_segundo_plano(104, esperar=0.2)
        assert r["rodando"]
        assert si.gerar_em_segundo_plano(104, esperar=0)["rodando"]       # um clique a mais não dispara outra rodada
        libera.set()
        for _ in range(100):
            if not si.estado(104).get("rodando"):
                break
            __import__("time").sleep(0.05)
        e = si.estado(104)
        assert not e["rodando"] and e["n"] == 2 and not e.get("erro")
        assert si.ultimo_lote(104)["total"] == 2
    finally:
        questoes.configurado, questoes.chamar_ia, si.ESPERA_BOTAO = orig_cfg, orig_ia, orig_esp


def test_selecao_mostra_o_motivo_quando_a_ia_nao_responde_em_json():
    import questoes
    import selecao_ia as si
    from db import engine as eng, noticias
    from sqlalchemy import insert as ins
    from datetime import datetime as dt
    with eng.begin() as c:
        c.execute(ins(noticias).values(codigo_deputado=105, termo="economia", titulo="Inflação sobe",
                                       fonte="G1", publicado=dt.now(), link="https://x/inflacao-105"))
    pedidos = []

    def prosa(msg, *a, **k):
        pedidos.append(msg)
        questoes.ULTIMA.stop_reason = "end_turn"
        return "Desculpe, não consigo selecionar tópicos com essas notícias."
    orig_cfg, orig_ia = questoes.configurado, questoes.chamar_ia
    questoes.configurado, questoes.chamar_ia = (lambda: True), prosa
    try:
        with pytest.raises(ValueError, match="não respondeu em JSON — começou com: 'Desculpe"):
            si.gerar(105)
        assert len(pedidos) == 3 and "SOMENTE com o objeto JSON" in pedidos[1]
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia


def test_chamar_ia_sem_texto_diz_o_motivo(monkeypatch):
    import questoes

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "...", "thought": True}]}}]}

    class S:
        def post(self, *a, **k):
            return R()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    with pytest.raises(RuntimeError, match="sem texto .*max_tokens.*raciocínio"):
        questoes.chamar_ia("oi", S())


def test_prelista_aceita_noticia_pelo_link():
    import prelista as pl
    adm = _cliente()
    tok = _tok(adm, "/meu/106?secao=radar&filtro=prelista")
    html = adm.get("/meu/106?secao=radar&filtro=prelista").get_data(as_text=True)
    assert "Adicionar notícia pelo link" in html and 'value="prelista_link"' in html
    dados = {"_csrf": tok, "acao": "prelista_link", "link": "https://jornal.exemplo/noticia-106",
             "titulo": "Governo corta verba da saúde", "fonte": "Jornal Exemplo", "publicado": "2026-11-06"}
    r = adm.post("/meu/106?secao=radar&filtro=prelista", data=dados)
    assert r.status_code == 302 and "filtro=prelista" in r.headers["Location"]
    assert pl.contagem(106) == 1
    assert _q("SELECT titulo FROM prelista WHERE codigo_deputado = 106")[0][0] == "Governo corta verba da saúde"
    adm.post("/meu/106?secao=radar&filtro=prelista", data=dados)                    # repetida: não duplica
    assert pl.contagem(106) == 1
    r = adm.post("/meu/106?secao=radar&filtro=prelista", data={**dados, "link": "sem-link"})
    assert pl.contagem(106) == 1
    assert "link completo" in adm.get("/meu/106?secao=radar&filtro=prelista").get_data(as_text=True)


def test_chamar_ia_gemini_429_espera_e_tenta_de_novo(monkeypatch):
    import questoes
    esperas, chamadas = [], []

    class R429:
        status_code = 429
        text = "quota"

        def json(self):
            return {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED",
                              "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}

    class ROk:
        status_code = 200

        def json(self):
            return {"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": "pensando", "thought": True}, {"text": "resposta final"}]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3}}

    class S:
        def __init__(self, respostas):
            self.respostas = respostas

        def post(self, url, json=None, timeout=None, headers=None):
            chamadas.append((url, json))
            return self.respostas.pop(0)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(questoes.time, "sleep", lambda s: esperas.append(s))
    assert questoes.chamar_ia("oi", S([R429(), ROk()]), modelo_="gemini-x", max_tokens=700) == "resposta final"
    assert esperas == [7.0] and len(chamadas) == 2 and chamadas[0][0].endswith("/gemini-x:generateContent")
    assert chamadas[0][1]["generationConfig"]["maxOutputTokens"] == 700 + questoes.FOLGA_RACIOCINIO
    assert questoes.ULTIMA.uso["promptTokenCount"] == 10
    monkeypatch.setenv("GEMINI_FALLBACK", "")          # sem modelo de reserva nem Groq/Cloudflare: o erro sobe
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    with pytest.raises(RuntimeError, match="Limite do plano gratuito"):
        questoes.chamar_ia("oi", S([R429(), R429()]))
    questoes._esgotado.clear()


class _Resp:
    def __init__(self, status, dados=None, headers=None):
        self.status_code, self._dados, self.headers = status, dados or {}, headers or {}
        self.text = str(self._dados)

    def json(self):
        return self._dados


def _r429_dia():
    return _Resp(429, {"error": {"code": 429, "message": "Generate content requests per day limit exceeded",
                                 "details": [{"retryDelay": "52841s"}]}})


def _rok_gemini(txt):
    return _Resp(200, {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": txt}]}}]})


class _SessaoFila:
    def __init__(self, respostas):
        self.respostas, self.urls = list(respostas), []

    def post(self, url, json=None, timeout=None, headers=None):
        self.urls.append(url)
        return self.respostas.pop(0)

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        return _Resp(200, {"data": [{"id": "whisper-large-v3"}, {"id": "llama-4-scout-17b"},
                                    {"id": "openai/gpt-oss-120b"}]})


def test_chamar_ia_cota_do_dia_passa_para_o_modelo_rapido_e_depois_pula(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.delenv("GEMINI_FALLBACK", raising=False)
    monkeypatch.delenv("GEMINI_MODEL_RAPIDO", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    s = _SessaoFila([_r429_dia(), _rok_gemini("pelo lite")])
    assert questoes.chamar_ia("oi", s, modelo_="gemini-3.8-flash") == "pelo lite"
    assert s.urls[1].endswith(f"/{questoes.MODELO_RAPIDO}:generateContent")
    assert questoes.ULTIMA.provedor == f"gemini:{questoes.MODELO_RAPIDO}"
    # na chamada seguinte o modelo sem cota nem é tentado
    s = _SessaoFila([_rok_gemini("direto no lite")])
    assert questoes.chamar_ia("oi", s, modelo_="gemini-3.8-flash") == "direto no lite" and len(s.urls) == 1
    # o radar (já no modelo rápido) não "sobe" para o modelo principal
    assert questoes._modelos_reserva_gemini(questoes.MODELO_RAPIDO) == []
    questoes._esgotado.clear()


def test_chamar_ia_reserva_groq_e_cloudflare(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    questoes._groq_cache["modelo"] = None
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("GEMINI_FALLBACK", "")
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.setenv("CF_ACCOUNT_ID", "conta")
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    groq_ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "pelo groq"}}]})
    s = _SessaoFila([_r429_dia(), groq_ok])
    assert questoes.chamar_ia("oi", s, sistema="sis") == "pelo groq"
    assert questoes.ULTIMA.provedor == "groq" and questoes._groq_cache["modelo"] == "openai/gpt-oss-120b"
    # Groq também sem cota -> Cloudflare
    cf_ok = _Resp(200, {"result": {"response": "pela cloudflare"}})
    s = _SessaoFila([_Resp(429, {"error": "rate"}, {"retry-after": "120"}), cf_ok])
    assert questoes.chamar_ia("oi", s) == "pela cloudflare" and questoes.ULTIMA.provedor == "cloudflare"
    assert "/accounts/conta/ai/run/" in s.urls[-1]
    # tudo sem cota: erro claro, sem chamar ninguém
    questoes._marcar_esgotado("cloudflare", 600)
    with pytest.raises(RuntimeError, match="sem cota"):
        questoes.chamar_ia("oi", _SessaoFila([]))
    # erro de configuração do Gemini (401) também tenta a reserva
    questoes._esgotado.clear()
    s = _SessaoFila([_Resp(401, {"error": {"message": "API key not valid"}}), groq_ok])
    assert questoes.chamar_ia("oi", s) == "pelo groq"
    questoes._esgotado.clear()


def test_modelo_antigo_da_anthropic_no_railway_e_ignorado(monkeypatch):
    import questoes
    import radar
    monkeypatch.setenv("RADAR_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("GEMINI_MODEL", "claude-sonnet-5-5")
    assert radar.modelo() == questoes.MODELO_RAPIDO and questoes.modelo() == questoes.MODELO_PADRAO
    monkeypatch.setenv("RADAR_MODEL", "gemini-outro")
    assert radar.modelo() == "gemini-outro"


def test_proposicoes_relatorio_pdf():
    import io
    from pypdf import PdfReader
    cli = _cliente()
    r = cli.get("/proposicoes/exportar?deputado=101&papel=todos&formato=pdf&ordem=urgencia")
    assert r.status_code == 200 and r.mimetype == "application/pdf"
    assert r.headers["Content-Disposition"].endswith('.pdf"')
    txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages)
    assert "Ana Oposição" in txt and "Em urgência" in txt and "PL 2100/2025" in txt
    assert txt.index("PL 2100/2025") < txt.index("PL 1087/2025")             # urgência vem primeiro
    r = cli.get("/proposicoes/exportar?deputado=101&papel=relator&formato=pdf&regime=prioridade")
    assert r.status_code == 200 and "Nenhuma proposição" in PdfReader(io.BytesIO(r.data)).pages[0].extract_text()


def test_proposicoes_filtros_multiplos():
    import paineis
    n_pl_pdl = paineis.proposicoes(101, sigla="PL")["total"] + paineis.proposicoes(101, sigla="PDL")["total"]
    assert n_pl_pdl >= 2 and paineis.proposicoes(101, sigla=["PL", "PDL"])["total"] == n_pl_pdl
    assert paineis.proposicoes(101, sigla=["PL", "PDL"], situacao=["tramitando"])["total"] == \
        paineis.proposicoes(101, sigla=["PL", "PDL"], situacao="tramitando")["total"]
    assert paineis.proposicoes(101, situacao=["tramitando", "norma"])["total"] == \
        paineis.proposicoes(101, situacao="tramitando")["total"] + paineis.proposicoes(101, situacao="norma")["total"]
    # papéis combinados: 1º autor OU relator (sem as coautorias)
    combo = paineis.proposicoes(101, papel=["autor", "relator"])
    assert combo["total"] == paineis.proposicoes(101, papel="autor")["total"] + 1
    assert all(i["papel"] in ("1º autor", "relator") for i in combo["itens"])
    assert paineis.papel_chave(["autor", "coautor", "relator"]) == "todos"
    assert paineis.papel_chave(["coautor", "autor"]) == ""
    assert paineis.papel_rotulo(["autor", "relator"]) == "1º autor ou Relator atual"
    assert paineis.proposicoes(102, papel="todos", regime=["especial", "urgencia"])["total"] == 1
    assert paineis.proposicoes(106, orgao=["CESPO", "PLEN"])["total"] == 1
    cli = _cliente()
    html = cli.get("/proposicoes?deputado=101&sigla=PL&sigla=PDL&papel=autor&papel=relator").get_data(as_text=True)
    assert 'value="PDL" checked' in html and 'value="relator" checked' in html and "PDL, PL" in html
    r = cli.get("/proposicoes/exportar?deputado=101&formato=csv&sigla=PL&sigla=PDL")
    assert len(r.data.decode("utf-8-sig").strip().splitlines()) == 1 + n_pl_pdl
    assert 'sigla=PL&amp;sigla=PDL' in html                                  # exportação leva a seleção


def test_proposicoes_ementa_resumida():
    import io
    import json
    import re
    from pypdf import PdfReader
    import questoes
    import resumos
    chamadas = []

    def falsa_ia(msg, *a, **k):
        chamadas.append(msg)
        ids = [int(x) for x in re.findall(r'"id": (\d+)', msg)]
        return "```json\n" + json.dumps([{"id": i, "resumo": f"Resumo simples {i}."} for i in ids]) + "\n```"

    orig_cfg, orig_ia = questoes.configurado, questoes.chamar_ia
    questoes.configurado, questoes.chamar_ia = (lambda: True), falsa_ia
    try:
        cli = _cliente()
        r = cli.get("/proposicoes/exportar?deputado=101&papel=todos&formato=pdf")
        txt = "".join(p.extract_text() for p in PdfReader(io.BytesIO(r.data)).pages)
        assert "Resumo simples 2440210." in txt and "geradas por IA" in " ".join(txt.split())
        assert "Ementa:" not in txt and "Cria o programa de bolsas" not in txt     # PDF só com o resumo
        n = len(chamadas)
        assert n >= 1
        # reaproveita: exportar de novo não chama a IA
        r = cli.get("/proposicoes/exportar?deputado=101&papel=todos&formato=csv")
        assert len(chamadas) == n and "Resumo simples 2440210." in r.data.decode("utf-8-sig")
        assert r.data.decode("utf-8-sig").split("\n")[0].split(";")[3] == "Ementa resumida"
        # ementa mudou → resumo antigo não vale
        assert resumos.resumos_de([{"id": 2440210, "ementa": "Outra ementa"}]) == {}
        # resposta sem JSON não quebra nada
        questoes.chamar_ia = lambda *a, **k: "não sei"
        assert resumos.gerar([{"id": 1, "ementa": "x"}]) == {}
    finally:
        questoes.configurado, questoes.chamar_ia = orig_cfg, orig_ia


def test_agenda_consulta_dia_para_tras_e_para_frente():
    """?dia=AAAA-MM-DD mostra só aquele dia (passado ou futuro), com navegação ‹ › e volta à lista."""
    from datetime import date, timedelta
    from db import agenda
    from sqlalchemy import insert as ins
    import meu
    hoje = meu.agora_brt().date()
    passado, futuro = hoje - timedelta(days=90), hoje + timedelta(days=100)
    with engine.begin() as c:
        c.execute(ins(agenda).values(origem="equipe", codigo_deputado=101, data=passado.isoformat(), hora="09:00",
                                     titulo="Café com prefeitos (antigo)", criado_por="admin"))
        c.execute(ins(agenda).values(origem="equipe", codigo_deputado=101, data=futuro.isoformat(), hora="15:00",
                                     titulo="Audiência marcada lá na frente", criado_por="admin"))
    adm = _cliente()
    html = adm.get("/meu/101?secao=agenda").get_data(as_text=True)
    assert "Consultar dia" in html and "Café com prefeitos (antigo)" not in html     # fora dos 60 dias do histórico
    assert f"dia={(hoje + timedelta(days=1)).isoformat()}" in html
    html = adm.get(f"/meu/101?secao=agenda&dia={passado.isoformat()}").get_data(as_text=True)
    assert "Café com prefeitos (antigo)" in html and "Audiência marcada lá na frente" not in html
    assert "ag-item" in html and "passado" in html and "Voltar à lista" in html and ">Hoje<" in html
    assert f"dia={(passado - timedelta(days=1)).isoformat()}" in html and f"dia={(passado + timedelta(days=7)).isoformat()}" in html
    assert f'value="{passado.isoformat()}"' in html                                  # impressão já vem com o dia
    html = adm.get(f"/meu/101?secao=agenda&dia={futuro.isoformat()}").get_data(as_text=True)
    assert "Audiência marcada lá na frente" in html and "Café com prefeitos (antigo)" not in html
    vazio = futuro + timedelta(days=3)
    html = adm.get(f"/meu/101?secao=agenda&dia={vazio.isoformat()}").get_data(as_text=True)
    assert "Nenhum compromisso do deputado" in html and "Ver toda a Câmara nesse dia" in html
    assert adm.get("/meu/101?secao=agenda&dia=lixo").status_code == 200              # data inválida: lista normal


def test_agenda_dia_lido_na_camara_sob_demanda():
    import time
    from datetime import date, datetime, timedelta
    import coleta_meu
    hoje = date(2026, 11, 11)
    assert not coleta_meu.precisa_ler_dia(hoje - timedelta(days=3), hoje)            # coleta automática cobre
    assert not coleta_meu.precisa_ler_dia(hoje + timedelta(days=30), hoje)
    antigo = hoje - timedelta(days=200)
    assert coleta_meu.precisa_ler_dia(antigo, hoje)
    lidos = []

    def falso(d):
        lidos.append(d)
        return [{"id": 777001, "dataHoraInicio": f"{d}T10:00", "situacao": "Encerrada",
                 "descricaoTipo": "Audiência Pública", "orgaos": [{"sigla": "CCJC", "nome": "Comissão de Constituição e Justiça"}],
                 "descricao": "Debate antigo"}]
    orig = coleta_meu.eventos_do_dia
    coleta_meu.eventos_do_dia = falso
    os.environ["AGENDA_AO_ACESSAR"] = "1"
    try:
        assert coleta_meu.ler_dia_ao_acessar(antigo, hoje) is True
        for _ in range(100):
            if not coleta_meu.status_dia(antigo)["rodando"]:
                break
            time.sleep(0.02)
        st = coleta_meu.status_dia(antigo)
        assert lidos == [antigo] and st["rodando"] is False and st["atualizado"]
        assert not coleta_meu.precisa_ler_dia(antigo, hoje)                          # dia passado: não relê
        assert coleta_meu.ler_dia_ao_acessar(antigo, hoje) is False and lidos == [antigo]
        with engine.connect() as c:
            n = c.execute(text("SELECT COUNT(*) FROM agenda WHERE data = :d AND origem = 'camara'"),
                          {"d": antigo.isoformat()}).scalar()
        assert n == 1
        longe = hoje + timedelta(days=120)                                           # futuro: relê depois de 6 h
        coleta_meu._gravar_meta(coleta_meu.CHAVE_DIA_LIDO + longe.isoformat(), datetime.now().isoformat())
        assert not coleta_meu.precisa_ler_dia(longe, hoje)
        assert coleta_meu.precisa_ler_dia(longe, hoje, datetime.now() + timedelta(hours=7))
        adm = _cliente()
        st = adm.get(f"/meu/101/agenda/status?dia={antigo.isoformat()}").get_json()
        assert st["rodando"] is False and st["atualizado"]
    finally:
        coleta_meu.eventos_do_dia = orig
        os.environ["AGENDA_AO_ACESSAR"] = "0"


def test_aprovacao_fica_no_clipping_mesmo_depois_que_a_situacao_muda():
    """Aprovou → registrado no clipping; a proposição segue tramitando e o registro continua lá."""
    from datetime import date, datetime
    import clipping_auto
    import meu
    from db import autorias, clipping_aprovacoes, notificacoes, processos, relatorias
    from sqlalchemy import insert as ins, update as upd, delete as dele
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        c.execute(ins(processos).values(id=8801, identificacao="PL 4321/2026", sigla="PL", ementa="Cria o programa X",
                                        situacao="Aprovado o Projeto", data_situacao="2026-10-05",
                                        url="https://camara.leg.br/8801"))
        c.execute(ins(autorias).values(processo_id=8801, codigo_deputado=101, principal=True))
        # aprovação antiga que só ficou na notificação (a situação já mudou de novo)
        c.execute(ins(processos).values(id=8802, identificacao="PL 99/2026", sigla="PL", ementa="Ementa do PL 99",
                                        situacao="Aguardando Apreciação pelo Senado Federal", data_situacao="2026-09-20"))
        c.execute(ins(autorias).values(processo_id=8802, codigo_deputado=101, principal=False))
        c.execute(ins(notificacoes).values(codigo_deputado=101, processo_id=8802, identificacao="PL 99/2026",
                                           tipo="situacao", situacao_anterior="Pronta para Pauta",
                                           situacao_nova="Aprovada a Redação Final", data_situacao="2026-09-10",
                                           detectado_em=datetime(2026, 9, 11, 8)))
        c.execute(ins(relatorias).values(codigo_deputado=101, chave="PL 555/2026|CCJC", identificacao="PL 555/2026",
                                         colegiado="CCJC", situacao="Aprovado o Parecer", data_situacao="2026-10-01"))
    assert clipping_auto.registrar_todos(com_tramitacao=False) >= 0 and clipping_auto.registrar(101) == 0     # coleta diária já gravou
    ini, fim = date(2026, 9, 1), date(2026, 10, 31)
    itens = {(e["tipo"], e["identificacao"], e["data_situacao"]) for d in meu.clipping(101, ini, fim)["dias"]
             for e in d["itens"]}
    assert ("autoria", "PL 4321/2026", "2026-10-05") in itens
    assert ("autoria", "PL 99/2026", "2026-09-10") in itens                 # recuperado da notificação
    assert ("relatoria", "PL 555/2026", "2026-10-01") in itens

    with engine.begin() as c:                                                # a tramitação seguiu
        c.execute(upd(processos).where(processos.c.id == 8801).values(
            situacao="Aguardando Apreciação pelo Senado Federal", data_situacao="2026-10-20"))
        c.execute(upd(relatorias).where(relatorias.c.chave == "PL 555/2026|CCJC").values(
            situacao="Retirado de pauta", data_situacao="2026-10-15"))
    itens = {(e["tipo"], e["identificacao"], e["data_situacao"]) for d in meu.clipping(101, ini, fim)["dias"]
             for e in d["itens"]}
    assert ("autoria", "PL 4321/2026", "2026-10-05") in itens and ("relatoria", "PL 555/2026", "2026-10-01") in itens

    with engine.begin() as c:                                                # nova etapa aprovada = novo registro
        c.execute(upd(processos).where(processos.c.id == 8801).values(
            situacao="Transformado em Norma Jurídica", data_situacao="2026-10-28"))
    clip = meu.clipping(101, ini, fim)
    pl = [e for d in clip["dias"] for e in d["itens"] if e["identificacao"] == "PL 4321/2026"]
    assert sorted(e["data_situacao"] for e in pl) == ["2026-10-05", "2026-10-28"]
    assert {e["rotulo"] for e in pl} == {"Proposição aprovada"}
    assert clipping_auto.registrar(101) == 0                                 # sem duplicar
    html = _cliente().get("/meu/101?secao=clipping&inicio=2026-09-01&fim=2026-10-31").get_data(as_text=True)
    assert "PL 4321/2026" in html and "PL 99/2026" in html and "Proposição (coautoria) aprovada" in html


def test_clipping_busca_aprovacoes_dos_ultimos_7_dias_na_tramitacao():
    """Aprovada e já seguida de outra etapa na mesma semana: a tramitação recupera a aprovação."""
    from datetime import date
    import clipping_auto
    import meu
    from db import autorias, clipping_aprovacoes, processos
    from sqlalchemy import insert as ins, delete as dele
    trams = [
        {"dataHora": "2026-11-05T10:00", "siglaOrgao": "CCJC", "descricaoSituacao": "Pronta para Pauta",
         "despacho": "Aprovado o Parecer. Encaminhe-se."},
        {"dataHora": "2026-11-05T11:00", "siglaOrgao": "CCJC", "descricaoSituacao": "Pronta para Pauta",
         "despacho": "Aprovado o Parecer, com emenda."},                      # mesmo dia e órgão: um registro só
        {"dataHora": "2026-11-06T15:00", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Deliberação",
         "despacho": "Aprovado o Requerimento n. 10/2026, de urgência."},     # urgência: registro próprio
        {"dataHora": "2026-11-09T18:00", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "Encaminhada à publicação."},
        {"dataHora": "2026-10-01T10:00", "siglaOrgao": "CFT", "despacho": "Aprovado o Parecer."},   # fora dos 7 dias
    ]
    achadas = clipping_auto.aprovacoes_na_tramitacao(trams, "2026-11-03", "2026-11-10")
    assert [(a["data"], a["situacao"]) for a in achadas] == [
        ("2026-11-05", "Aprovado o Parecer (CCJC)"), ("2026-11-06", "Aprovado o requerimento de urgência (PLEN)"),
        ("2026-11-09", "Aguardando Envio ao Senado Federal")]
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        c.execute(ins(processos).values(id=8901, identificacao="PL 7000/2026", sigla="PL", ementa="Ementa 7000",
                                        situacao="Aguardando Apreciação pelo Senado Federal", data_situacao="2026-11-10"))
        c.execute(ins(autorias).values(processo_id=8901, codigo_deputado=101, principal=True))
    lidos = []

    def ler(pid, ini, fim):
        lidos.append((pid, ini, fim))
        return trams if pid == 8901 else []
    extras = clipping_auto.buscar_tramitacoes(101, 7, date(2026, 11, 10), ler)
    assert (8901, "2026-11-03", "2026-11-10") in lidos
    assert clipping_auto.registrar(101, extras) >= 2
    assert clipping_auto.registrar(101, extras) == 0                         # sem duplicar
    clip = meu.clipping(101, date(2026, 11, 3), date(2026, 11, 10))
    pl = sorted((e["data_situacao"], e["situacao"]) for d in clip["dias"] for e in d["itens"]
                if e["identificacao"] == "PL 7000/2026")
    assert pl == [("2026-11-05", "Aprovado o Parecer (CCJC)"), ("2026-11-06", "Aprovado o requerimento de urgência (PLEN)"),
                  ("2026-11-09", "Aguardando Envio ao Senado Federal")]
    rot = {e["situacao"]: (e["tipo"], e["rotulo"]) for d in clip["dias"] for e in d["itens"]
           if e["identificacao"] == "PL 7000/2026"}
    assert rot["Aprovado o requerimento de urgência (PLEN)"] == ("urgencia", "Urgência aprovada")
    assert rot["Aguardando Envio ao Senado Federal"] == ("autoria", "Proposição aprovada")
    assert clip["urgencia"] == 1
    adm = _cliente()
    html = adm.get("/meu/101?secao=clipping").get_data(as_text=True)
    assert "Buscar aprovações dos últimos 7 dias" in html
    orig = clipping_auto.buscar_tramitacoes
    clipping_auto.buscar_tramitacoes = lambda cod, dias=7: []
    try:
        tok = _tok(adm, "/meu/101?secao=clipping")
        html = adm.post("/meu/101?secao=clipping", data={"_csrf": tok, "acao": "buscar_aprovacoes"},
                        follow_redirects=True).get_data(as_text=True)
        assert "aprovações dos últimos 7 dias" in html
    finally:
        clipping_auto.buscar_tramitacoes = orig


def test_clipping_agrupa_aprovacoes_do_mesmo_dia_e_colegiado():
    from datetime import date
    import meu
    from db import clipping_aprovacoes
    from sqlalchemy import insert as ins, delete as dele
    linhas = [("autoria", "p:1", "PL 1/2026", "Aprovado o Parecer (CCJC)", "CCJC", True),
              ("relatoria", "PL 2/2026|CCJC", "PL 2/2026", "Aprovado o Parecer", "CCJC", None),
              ("autoria", "p:3", "PL 3/2026", "Aprovado o Parecer (CCJC)", "CCJC", False),
              ("relatoria", "PL 4/2026|CFT", "PL 4/2026", "Aprovado o Parecer", "CFT", None),
              ("autoria", "p:5", "PL 5/2026", "Aprovado o Projeto (PLEN)", "PLEN", True),
              ("autoria", "p:6", "PL 6/2026", "Aprovado o Projeto (PLEN)", "PLEN", True)]
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        for tipo, chave, ident, sit, col, princ in linhas:
            c.execute(ins(clipping_aprovacoes).values(codigo_deputado=101, tipo=tipo, chave=chave, identificacao=ident,
                                                      situacao=sit, data="2026-08-12", colegiado=col, principal=princ,
                                                      ementa=f"Ementa de {ident}", origem="teste"))
    dia = [d for d in meu.clipping(101, date(2026, 8, 12), date(2026, 8, 12))["dias"] if d["data"] == "2026-08-12"][0]
    bl = [b for b in dia["blocos"] if b["grupo"] or b["item"]["tipo"] != "realizacao"]
    assert [(b.get("colegiado"), len(b["itens"])) if b["grupo"] else ("só", b["item"]["identificacao"]) for b in bl] == [
        ("PLEN", 2), ("CCJC", 3), ("só", "PL 4/2026")]
    ccjc = next(b for b in bl if b.get("colegiado") == "CCJC")
    assert {e["situacao_curta"] for e in ccjc["itens"]} == {"Aprovado o Parecer"}
    html = _cliente().get("/meu/101?secao=clipping&inicio=2026-08-12&fim=2026-08-12").get_data(as_text=True)
    assert html.count('class="clip-item clip-grupo"') == 2 and "3 aprovações" in html and "Coautoria" in html


def test_clipping_e_pdf_juntam_aprovacoes_iguais():
    """15 relatorias com o mesmo parecer no mesmo dia e comissão: uma linha com os números (tela e PDF)."""
    import io
    from datetime import date
    from pypdf import PdfReader
    import meu
    from db import clipping_aprovacoes
    from sqlalchemy import insert as ins, delete as dele
    parecer = "Parecer do Relator, Dep. Gustavo Gayer (PL-GO), pela aprovação."
    nums = [787, 788, 799, 800, 804, 823, 1130]
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        for n in nums:
            c.execute(ins(clipping_aprovacoes).values(codigo_deputado=101, tipo="relatoria", chave=f"TVR {n}/2025|CCOM",
                                                      identificacao=f"TVR {n}/2025", situacao="Aprovado o Parecer.",
                                                      ementa=parecer, data="2026-07-08", colegiado="CCOM", origem="teste"))
        c.execute(ins(clipping_aprovacoes).values(codigo_deputado=101, tipo="relatoria", chave="PL 9/2026|CCOM",
                                                  identificacao="PL 9/2026", situacao="Aprovado o Parecer.",
                                                  ementa="Outro parecer", data="2026-07-08", colegiado="CCOM", origem="teste"))
    dia = meu.clipping(101, date(2026, 7, 8), date(2026, 7, 8))["dias"][0]
    q = [b for b in dia["blocos"] if b["grupo"]][0]
    assert [len(l["itens"]) for l in q["linhas"]] == [7, 1]
    adm = _cliente()
    html = adm.get("/meu/101?secao=clipping&inicio=2026-07-08&fim=2026-07-08").get_data(as_text=True)
    assert html.count(parecer.replace("(", "(")) >= 1 and html.count("Gustavo Gayer") == 2      # texto + title, uma vez só
    assert "Relatoria · 7" in html and "TVR 1130/2025" in html
    pdf = adm.get("/meu/101/realizacoes.pdf?ano=&de=2026-07-08&ate=2026-07-08")
    txt = " ".join(" ".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages).split())
    assert "7 RELATORIAS APROVADAS · CCOM" in txt and txt.count("Gustavo Gayer") == 1
    assert "TVR 787/2025, TVR 788/2025" in txt and "8 registros" in txt and "RELATORIA APROVADA · CCOM" in txt
    assert len(PdfReader(io.BytesIO(pdf.data)).pages) == 1


def test_clipping_carga_da_legislatura_inteira():
    """Aprovações de anos anteriores: tramitação desde fev/2023 (autoria) e pautas antigas (relatoria)."""
    from datetime import date
    import clipping_auto
    import meu
    from db import autorias, clipping_aprovacoes, meta, processos, relatorias
    from sqlalchemy import insert as ins, delete as dele, select
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        c.execute(dele(meta).where(meta.c.chave.like("clipping:legislatura:%")))
        c.execute(ins(processos).values(id=9101, identificacao="PL 100/2023", sigla="PL", ementa="Ementa 100/2023",
                                        situacao="Aguardando Apreciação pelo Senado Federal", data_situacao="2024-06-01"))
        c.execute(ins(autorias).values(processo_id=9101, codigo_deputado=101, principal=True))
        c.execute(ins(processos).values(id=9102, identificacao="RIC 5/2023", sigla="RIC", ementa="Informações",
                                        situacao="Aguardando Resposta", data_situacao="2023-05-01"))
        c.execute(ins(autorias).values(processo_id=9102, codigo_deputado=101, principal=True))
    trams = [
        {"dataHora": "2023-09-12T10:00", "siglaOrgao": "CCJC", "descricaoSituacao": "Pronta para Pauta",
         "despacho": "Aprovado o Parecer."},
        {"dataHora": "2024-05-20T18:00", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "Encaminhada à publicação."},
        {"dataHora": "2022-12-01T10:00", "siglaOrgao": "CFT", "despacho": "Aprovado o Parecer."},   # legislatura anterior
    ]
    lidos = []

    def ler(pid, ini, fim):
        lidos.append((pid, ini, fim))
        return trams if pid == 9101 else []
    assert clipping_auto.carga_legislatura_deputado(101, date(2026, 11, 11), ler) >= 2
    assert (9101, "2023-02-01", "2026-11-11") in lidos and not any(p == 9102 for p, *_ in lidos)  # RIC não é votado
    assert clipping_auto.legislatura_concluida(101)
    assert clipping_auto.carga_legislatura_deputado(101, date(2026, 11, 11), ler) == 0           # sem duplicar

    # relatorias: pautas de reuniões antigas
    ev = {"id": 77001, "dataHoraInicio": "2023-10-04T10:00", "descricaoTipo": "Reunião Deliberativa",
          "orgaos": [{"sigla": "CSAUDE"}]}
    itens = [{"relator": {"id": 101}, "situacaoItem": "Aprovado o Parecer",
              "proposicao_": {"id": 9201, "siglaTipo": "PL", "numero": 321, "ano": 2023, "ementa": "Ementa 321"}},
             {"relator": {"id": 101}, "situacaoItem": "Retirado de pauta",
              "proposicao_": {"id": 9202, "siglaTipo": "PL", "numero": 322, "ano": 2023, "ementa": "Ementa 322"}}]
    meses = []

    def eventos(ini, fim):
        meses.append(ini)
        return [ev] if ini <= date(2023, 10, 4) <= fim else []
    n = clipping_auto.carga_legislatura_pautas(date(2023, 12, 15), eventos, lambda i: itens if i == 77001 else [])
    assert n >= 1 and meses[0] == date(2023, 2, 1) and len(meses) == 11
    with engine.connect() as c:
        assert c.execute(select(relatorias.c.chave).where(relatorias.c.codigo_deputado == 101,
                                                          relatorias.c.codigo_materia == 9201)).first()
    meses.clear()        # retomada: só o mês corrente (não anotado) é relido
    clipping_auto.carga_legislatura_pautas(date(2023, 12, 15), eventos, lambda i: [])
    assert meses == [date(2023, 12, 1)]

    clip = meu.clipping(101, date(2023, 2, 1), date(2026, 11, 11))
    achados = {(e["identificacao"], e["data_situacao"], e["tipo"]) for d in clip["dias"] for e in d["itens"]}
    assert {("PL 100/2023", "2023-09-12", "autoria"), ("PL 100/2023", "2024-05-20", "autoria"),
            ("PL 321/2023", "2023-10-04", "relatoria")} <= achados
    assert not any(i == "PL 322/2023" for i, *_ in achados)
    adm = _cliente()
    html = adm.get("/meu/101?secao=clipping").get_data(as_text=True)
    assert "Buscar aprovações de toda a legislatura" in html and "Ver toda a legislatura" in html
    orig = clipping_auto.iniciar_carga_legislatura
    clipping_auto.iniciar_carga_legislatura = lambda cods=None, pautas=None: True
    try:
        tok = _tok(adm, "/meu/101?secao=clipping")
        html = adm.post("/meu/101?secao=clipping", data={"_csrf": tok, "acao": "buscar_legislatura"},
                        follow_redirects=True).get_data(as_text=True)
        assert "toda a legislatura (desde fev/2023)" in html
    finally:
        clipping_auto.iniciar_carga_legislatura = orig


def test_clipping_diferencia_urgencia_de_aprovacao_do_projeto():
    import clipping_auto
    u = clipping_auto.eh_urgencia
    assert u("Aprovado o requerimento de urgência (PLEN)") and u("Aprovada a Urgência")
    assert u("Aprovado", "REQ 1234/2026", "Requer, nos termos do art. 155 do RICD, urgência para o PL 10/2026")
    assert not u("Aguardando Envio ao Senado Federal") and not u("Aprovado o Parecer (CCJC)")
    assert not u("Aprovado o Projeto, em regime de urgência")              # mérito prevalece
    assert not u("Aprovado", "PL 10/2026", "Dispõe sobre atendimento de urgência")   # ementa de PL não conta
    # mérito e urgência no mesmo dia e órgão: dois registros
    trams = [{"dataHora": "2026-11-04T15:00", "siglaOrgao": "PLEN",
              "despacho": "Aprovado o Requerimento n. 5/2026, que requer regime de urgência (Art. 155 do RICD)."},
             {"dataHora": "2026-11-04T19:00", "siglaOrgao": "PLEN", "despacho": "Aprovado o Projeto de Lei."},
             {"dataHora": "2026-11-04T20:00", "siglaOrgao": "PLEN",
              "despacho": "Aprovado o Requerimento de retirada de pauta."}]          # outro requerimento: não conta
    assert [a["situacao"] for a in clipping_auto.aprovacoes_na_tramitacao(trams, "2026-11-01", "2026-11-10")] == [
        "Aprovado o requerimento de urgência (PLEN)", "Aprovado o Projeto de Lei (PLEN)"]


def test_clipping_pl_3240_urgencia_em_marco_aprovacao_em_maio():
    """Caso real: em 02/03 só a urgência (a API trouxe "Aguardando Envio ao Senado" nessa linha);
    o projeto foi aprovado em 21/05, com o despacho começando por "Votação em turno único"."""
    from datetime import date
    import clipping_auto
    import meu
    from db import autorias, clipping_aprovacoes, meta, processos
    from sqlalchemy import insert as ins, delete as dele
    trams = [
        {"dataHora": "2026-03-02T18:00", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "Aprovado o requerimento nº 1158/2026, que solicita urgência (art. 155 do RICD) para o PL 5764/2025."},
        {"dataHora": "2026-03-02T18:01", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "Alteração do Regime de Tramitação desta proposição em virtude da alteração do regime do PL 5764/2025."},
        {"dataHora": "2026-05-21T16:00", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "Votação em turno único. Aprovado o Substitutivo ao Projeto de Lei nº 3.240, de 2025, adotado pelo relator."},
        {"dataHora": "2026-05-21T16:30", "siglaOrgao": "PLEN", "descricaoSituacao": "Aguardando Envio ao Senado Federal",
         "despacho": "A matéria vai ao Senado Federal (PL 3.240-A/2025)."},
    ]
    achadas = clipping_auto.aprovacoes_na_tramitacao(trams, "2026-01-01", "2026-06-30")
    assert [(a["data"], a["situacao"]) for a in achadas] == [
        ("2026-03-02", "Aprovado o requerimento de urgência (PLEN)"),
        ("2026-05-21", "Aprovado o Substitutivo ao Projeto de Lei nº 3.240, de 2025, adotado pelo relator (PLEN)")]
    # registro antigo e errado no banco (02/03 como aprovação do projeto) é apagado pela correção
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        c.execute(dele(meta).where(meta.c.chave == clipping_auto.CHAVE_CORRECAO_TRAM))
        c.execute(ins(processos).values(id=8902, identificacao="PL 3240/2025", sigla="PL", ementa="Sigilo de gastos",
                                        situacao="Aguardando Apreciação pelo Senado Federal", data_situacao="2026-06-09"))
        c.execute(ins(autorias).values(processo_id=8902, codigo_deputado=101, principal=True))
    clipping_auto.registrar(101, [{"tipo": "autoria", "chave": "p:8902", "identificacao": "PL 3240/2025",
                                   "ementa": "Sigilo de gastos", "url": None, "principal": True, "origem": "tramitacao",
                                   "data": "2026-03-02", "situacao": "Aguardando Envio ao Senado Federal",
                                   "colegiado": "PLEN"}])
    assert clipping_auto.corrigir_registros_da_tramitacao() == 1
    assert clipping_auto.corrigir_registros_da_tramitacao() == 0                     # uma vez só
    clipping_auto.carga_legislatura_deputado(101, hoje=date(2026, 6, 30),
                                             ler=lambda pid, i, f: trams if pid == 8902 else [])
    clip = meu.clipping(101, date(2026, 1, 1), date(2026, 6, 30))
    pl = sorted((e["data_situacao"], e["tipo"]) for d in clip["dias"] for e in d["itens"]
                if e["identificacao"] == "PL 3240/2025")
    assert pl == [("2026-03-02", "urgencia"), ("2026-05-21", "autoria")]


def test_groq_413_por_tpm_reduz_saida_ou_troca_de_modelo(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    questoes._groq_cache["modelo"] = None
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    enviados = []

    class S(_SessaoFila):
        def post(self, url, json=None, timeout=None, headers=None):
            enviados.append((json["model"], json["max_tokens"]))
            return super().post(url, json, timeout, headers)

    def r413(lim, ped):
        return _Resp(413, {"error": {"message": f"Request too large on tokens per minute (TPM): Limit {lim}, "
                                                f"Requested {ped}, please reduce"}})
    ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})
    # gpt-oss: entrada de ~7 mil tokens não deixa espaço útil em 8 mil -> próximo modelo (llama-4-scout)
    s = S([r413(8000, 15065), ok])
    assert questoes._groq("x", s, "sis", 16000, 30) == "{}"
    assert enviados == [("openai/gpt-oss-120b", 8192), ("llama-4-scout-17b", 8192)]
    # limite maior que a entrada: só reduz a saída no mesmo modelo
    enviados.clear()
    questoes._groq_cache["modelo"] = "llama-4-scout-17b"
    s = S([r413(14000, 15065), ok])
    assert questoes._groq("x", s, "sis", 16000, 30) == "{}"
    assert enviados == [("llama-4-scout-17b", 8192), ("llama-4-scout-17b", 14000 - (15065 - 8192) - 200)]
    questoes._groq_cache["modelo"] = None


def test_chamar_ia_pular_reserva_que_respondeu_mal(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.delenv("GEMINI_FALLBACK", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GROQ_MODEL", "llama-4-scout-17b")
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    questoes._marcar_esgotado("gemini:gemini-3.8-flash", 3600)
    ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "pelo groq"}}]})
    s = _SessaoFila([ok])
    assert questoes.chamar_ia("oi", s, modelo_="gemini-3.8-flash",
                              pular=[f"gemini:{questoes.MODELO_RAPIDO}"]) == "pelo groq"
    assert len(s.urls) == 1 and "groq" in s.urls[0]
    questoes._esgotado.clear()


def test_groq_nunca_usa_modelo_fora_da_lista_e_respeita_teto_de_max_tokens(monkeypatch):
    import questoes
    questoes._groq_cache["modelo"] = None
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.delenv("GROQ_MODEL", raising=False)

    class S(_SessaoFila):
        def get(self, url, headers=None, timeout=None):
            return _Resp(200, {"data": [{"id": "allam-2-7b"}, {"id": "qwen/qwen3-32b"}]})
    enviados = []

    class S2(S):
        def post(self, url, json=None, timeout=None, headers=None):
            enviados.append((json["model"], json["max_tokens"]))
            return super().post(url, json, timeout, headers)
    teto = _Resp(400, {"error": {"message": "`max_tokens` must be less than or equal to `4096`, the maximum"}})
    ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})
    assert questoes._groq("x", S2([teto, ok]), "sis", 16000, 30) == "ok"
    assert enviados == [("qwen/qwen3-32b", 8192), ("qwen/qwen3-32b", 4096)]
    questoes._groq_cache["modelo"] = None

    class S3(_SessaoFila):
        def get(self, url, headers=None, timeout=None):
            return _Resp(200, {"data": [{"id": "allam-2-7b"}]})
    with pytest.raises(questoes._CotaEsgotada, match="nenhum modelo adequado"):
        questoes._groq("x", S3([]), "sis", 16000, 30)
    questoes._groq_cache["modelo"] = None


def test_reservas_recebem_mensagem_enxuta_e_cloudflare_troca_de_modelo_no_timeout(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("GEMINI_FALLBACK", "")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("CF_ACCOUNT_ID", "conta")
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.delenv("CF_MODEL", raising=False)
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    corpos = []

    class S(_SessaoFila):
        def post(self, url, json=None, timeout=None, headers=None):
            corpos.append(json)
            return super().post(url, json, timeout, headers)
    s = S([_r429_dia(), _Resp(408, {"errors": [{"message": "AiError: Request timeout"}]}),
           _Resp(200, {"result": {"response": "ok"}})])
    assert questoes.chamar_ia("longa", s, mensagem_reserva="curta", max_tokens=16000,
                              max_tokens_reserva=6000) == "ok"
    assert corpos[0]["contents"][0]["parts"][0]["text"] == "longa"          # Gemini recebe a completa
    assert corpos[1]["messages"][1]["content"] == "curta" and corpos[1]["max_tokens"] == questoes.CF_MAX_SAIDA
    assert s.urls[1].endswith(questoes.CF_MODELOS[0]) and s.urls[2].endswith(questoes.CF_MODELOS[1])
    questoes._esgotado.clear()


def test_selecao_mensagem_enxuta_limita_noticias_e_tira_resumos():
    import selecao_ia as si
    temas = {"economia": [{"id": i, "titulo": f"Manchete {i}", "fonte": "G1", "resumo": "resumo longo"}
                          for i in range(50)],
             "saude": [{"id": 100 + i, "titulo": f"Saúde {i}", "fonte": "UOL", "resumo": "x"} for i in range(50)]}
    curta = si.montar_mensagem("Dep", temas, [], por_tema=12, com_resumo=False, total=20)
    assert curta.count("[") == 20 and "resumo longo" not in curta
    assert si.montar_mensagem("Dep", temas, []).count("resumo longo") == si.MAX_POR_TEMA


def test_zai_vem_logo_depois_do_gemini_e_recebe_o_pedido_completo(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("GEMINI_FALLBACK", "")
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.delenv("ZAI_MODEL", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    assert [n for n, _ in questoes.cadeia("gemini-3.8-flash")] == ["gemini:gemini-3.8-flash", "zai", "groq"]
    corpos = []

    class S(_SessaoFila):
        def post(self, url, json=None, timeout=None, headers=None):
            corpos.append(json)
            return super().post(url, json, timeout, headers)
    # glm-4.7-flash ocupado (5xx) -> glm-4.5-flash responde
    ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "pela zai"}}]})
    s = S([_r429_dia(), _Resp(500, {"error": "busy"}), _Resp(500, {"error": "busy"}), ok])
    assert questoes.chamar_ia("longa", s, mensagem_reserva="curta", max_tokens=16000) == "pela zai"
    assert questoes.ULTIMA.provedor == "zai" and s.urls[1] == questoes.ZAI_URL
    assert [c["model"] for c in corpos[1:]] == ["glm-4.7-flash", "glm-4.7-flash", "glm-4.5-flash"]
    assert corpos[1]["messages"][1]["content"] == "longa" and corpos[1]["max_tokens"] == 16000
    # chave errada na Z.ai: segue para a Groq
    questoes._esgotado.clear()
    questoes._groq_cache["modelo"] = "llama-x"
    monkeypatch.setenv("GROQ_MODEL", "llama-x")
    gok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "pela groq"}}]})
    s = S([_r429_dia(), _Resp(401, {"error": "invalid key"}), gok])
    assert questoes.chamar_ia("longa", s, mensagem_reserva="curta") == "pela groq"
    assert corpos[-1]["messages"][1]["content"] == "curta"
    questoes._esgotado.clear()
    questoes._groq_cache["modelo"] = None


def test_radar_e_selecao_usam_zai_antes_do_gemini(monkeypatch):
    import questoes
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.delenv("GEMINI_FALLBACK", raising=False)
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("CF_ACCOUNT_ID", raising=False)
    monkeypatch.delenv("RADAR_IA_PREFERIDA", raising=False)
    nomes = lambda pref: [n for n, _ in questoes.cadeia("gemini-3.8-flash", pref)]
    assert nomes(questoes.preferidas_radar()) == ["zai", "gemini:gemini-3.8-flash",
                                                   f"gemini:{questoes.MODELO_RAPIDO}"]
    assert nomes(()) == ["gemini:gemini-3.8-flash", f"gemini:{questoes.MODELO_RAPIDO}", "zai"]   # demais funções
    monkeypatch.setenv("RADAR_IA_PREFERIDA", "gemini")
    assert nomes(questoes.preferidas_radar())[0] == "gemini:gemini-3.8-flash"
    monkeypatch.delenv("ZAI_API_KEY")
    monkeypatch.delenv("RADAR_IA_PREFERIDA")
    assert nomes(questoes.preferidas_radar())[0] == "gemini:gemini-3.8-flash"            # sem chave: Gemini na frente


def test_ciclo_automatico_so_coleta_sem_gastar_ia(monkeypatch):
    import radar
    import questoes
    import selecao_ia
    chamou = []
    monkeypatch.setattr(radar, "IA_AUTO", False)
    monkeypatch.setattr(radar, "analisar", lambda *a, **k: chamou.append("triagem") or 0)
    monkeypatch.setattr(radar, "reanalisar_alternativas", lambda *a, **k: chamou.append("reanalise") or 0)
    monkeypatch.setattr(selecao_ia, "gerar", lambda *a, **k: chamou.append("selecao"))
    monkeypatch.setattr(selecao_ia, "precisa_gerar", lambda *a, **k: True)
    monkeypatch.setattr(questoes, "configurado", lambda: True)
    radar.ciclo([101], buscar=lambda u: None)                 # agendador de 2 h / coleta diária
    assert chamou == []
    radar.ciclo([101], buscar=lambda u: None, ia=True)        # botão "Atualizar agora": só a triagem
    assert chamou == ["triagem"]


def test_zai_sobrecarregada_1305_nao_e_cota(monkeypatch):
    import questoes
    questoes._esgotado.clear()
    monkeypatch.setenv("ZAI_API_KEY", "z")
    monkeypatch.delenv("ZAI_MODEL", raising=False)
    monkeypatch.setattr(questoes.time, "sleep", lambda s: None)
    sobre = _Resp(429, {"error": {"code": "1305", "message": "The service may be temporarily overloaded, "
                                                              "please try again later"}})
    ok = _Resp(200, {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})
    assert questoes._zai("x", _SessaoFila([sobre, ok]), "sis", 1000, 30) == "ok"     # tenta de novo e consegue
    with pytest.raises(questoes._CotaEsgotada):
        questoes._zai("x", _SessaoFila([sobre] * 4), "sis", 1000, 30)
    assert questoes._disponivel("zai")                                              # continua na fila
    questoes._esgotado.clear()


def test_groq_modelos_que_pensam_vao_com_raciocinio_minimo():
    import questoes
    assert questoes._groq_raciocinio("openai/gpt-oss-120b")["reasoning_effort"] == "low"
    assert questoes._groq_raciocinio("qwen/qwen3.8-27b") == {"reasoning_effort": "none"}
    assert questoes._groq_raciocinio("llama-4-scout") == {}


def test_extrair_json_conserta_virgula_faltando():
    import radar
    quebrado = '{"temas": [{"tema": "Lula", "topicos": [{"topico": "A b c" "area": "Outros"}]}]}'
    d = radar.extrair_json(quebrado)
    assert d["temas"][0]["topicos"][0]["area"] == "Outros"
    with pytest.raises(ValueError):
        radar.extrair_json("Desculpe, não consigo.")


# ---------------- Termômetro ----------------

def _csrf(cli, url):
    return re.search(r'name="_csrf" value="([^"]+)"', cli.get(url).get_data(as_text=True)).group(1)


def test_termometro_whatsapp_e_palavras():
    import termometro as tm
    assert tm.numero_whatsapp("(61) 99999-1234") == "5561999991234"
    assert tm.numero_whatsapp("+55 61 99999-1234") == "5561999991234"
    assert tm.numero_whatsapp("061 99999-1234") == "5561999991234"
    assert tm.numero_whatsapp("3216-0000") is None and tm.numero_whatsapp("") is None
    assert tm.link_whatsapp("(61) 99999-1234", "Olá, tudo bem?") == "https://wa.me/5561999991234?text=Ol%C3%A1%2C%20tudo%20bem%3F"
    assert tm.parse_identificacao("PL nº 1.087/2025") == ("PL", 1087, 2025)
    assert {"imposto", "renda", "isencao"} <= tm.palavras("Isenção do Imposto de Renda e outras providências")
    assert "lei" not in tm.palavras("Altera a Lei")
    assert tm.faixa(0.8) == "sim" and tm.faixa(0.5) == "indef" and tm.faixa(0.1) == "nao"
    assert tm.quorum({"identificacao": "PEC 45/2025"})["sim"] == 308


def test_termometro_previsao_posicao_notas_e_contatos():
    import termometro as tm
    cli = _cliente()
    assert "Termômetro" in cli.get("/orientacoes").get_data(as_text=True)          # item no menu
    tok = _csrf(cli, "/termometro")
    r = cli.post("/termometro/novo", data={"_csrf": tok, "proposicao_id": "2480001", "orientacao_oposicao": "NÃO"})
    assert r.status_code == 302
    tid = int(re.search(r"/termometro/(\d+)", r.headers["Location"]).group(1))
    t = tm.obter(tid)
    assert t["identificacao"] == "PL 1087/2025" and "imposto de renda" in t["ementa"]

    prev = tm.calcular(t)
    d = {x["codigo"]: x for x in prev["deputados"]}
    assert 108 not in d                                     # só deputados em exercício
    assert d[101]["faixa"] == "nao" and d[101]["mesma"]     # Ana sempre com a Oposição: vai de NÃO
    assert d[102]["faixa"] == "sim"                         # Bruno sempre contra a Oposição: SIM
    assert all(s["mesma"] for s in prev["similares"][:2])
    assert prev["placar"]["sim"] + prev["placar"]["nao"] + prev["placar"]["indef"] == len(d)

    # posição apurada prevalece; anotação junto
    cli.post(f"/termometro/{tid}/deputado/104/posicao", data={"_csrf": tok, "posicao": "sim",
                                                              "texto": "Chefe de gabinete confirmou SIM"})
    d = {x["codigo"]: x for x in tm.calcular(tm.obter(tid))["deputados"]}
    assert d[104]["faixa"] == "sim" and d[104]["manual"] == "sim" and d[104]["notas"] == 1
    cli.post(f"/termometro/{tid}/nota", data={"_csrf": tok, "texto": "Acordo com o Centrão em andamento"})

    # contato da assessoria com WhatsApp
    r = cli.post(f"/termometro/{tid}/deputado/101/contato", data={"_csrf": tok, "nome": "Maria Souza",
                                                                   "cargo": "Chefe de gabinete",
                                                                   "whatsapp": "(61) 99999-1234"})
    assert r.status_code == 302
    r = cli.post(f"/termometro/{tid}/deputado/101/contato", data={"_csrf": tok, "nome": "X", "whatsapp": "123"})
    assert _q("SELECT COUNT(*) FROM contatos_assessoria")[0][0] == 1           # número inválido não grava

    html = cli.get(f"/termometro/{tid}/deputado/101").get_data(as_text=True)
    assert "https://wa.me/5561999991234?text=" in html and "Maria Souza" in html
    assert "PL 1087/2025" in html and "mesma proposição" in html
    html_ver = cli.get(f"/termometro/{tid}").get_data(as_text=True)
    assert "já teve 2 votação(ões) nominal(is)" in html_ver and "Retirada de pauta" in html_ver
    assert "Oposição orientou" in html_ver and "/votacoes?id=2500001" in html_ver
    assert "ver votações" in html_ver and "contra a Oposição" in html_ver               # coluna Base clicável
    html_105 = cli.get(f"/termometro/{tid}/deputado/105").get_data(as_text=True)         # presidente: não votou
    assert "Votações usadas no cálculo" in html_105 and "não conta" in html_105 and "Não votou SIM ou NÃO" in html_105
    html = cli.get(f"/termometro/{tid}").get_data(as_text=True)
    assert "btn-whats" in html and "Acordo com o Centrão" in html and "Placar previsto" in html
    assert cli.get(f"/termometro/{tid}?faixa=sim&partido=MDB").get_data(as_text=True).count('class="tm-faixa tm-f-sim"') >= 1
    assert cli.get(f"/termometro/{tid}?so=contatos").status_code == 200
    html = cli.get("/termometro").get_data(as_text=True)
    assert "PL 1087/2025" in html and "Em acompanhamento" in html
    assert "PL 1087/2025" in cli.get("/termometro?busca=PL+1087/2025").get_data(as_text=True)
    cid = _q("SELECT id FROM contatos_assessoria")[0][0]
    assert cli.get(f"/termometro/{tid}/deputado/101?editar={cid}").status_code == 200
    cli.post(f"/termometro/{tid}/deputado/101/contato/{cid}/apagar", data={"_csrf": tok})
    assert _q("SELECT COUNT(*) FROM contatos_assessoria")[0][0] == 0

    # termômetro por tema acha a votação parecida pelas palavras
    tid2 = tm.criar({"identificacao": "Isenção do IR", "ementa": "Isenção do imposto de renda para professores",
                     "orientacao_oposicao": "SIM"}, "admin")
    sims = tm.votacoes_similares(tm.obter(tid2))
    assert sims and sims[0]["sigla_materia"] == "PL" and not sims[0]["mesma"]

    cli.post(f"/termometro/{tid}/apagar", data={"_csrf": tok})
    cli.post(f"/termometro/{tid2}/apagar", data={"_csrf": tok})
    assert tm.obter(tid) is None and _q("SELECT COUNT(*) FROM termometro_notas")[0][0] == 0


def test_termometro_ia_le_discursos_e_noticias():
    import termometro as tm
    tid = tm.criar({"identificacao": "PL 1087/2025", "ementa": "Amplia a faixa de isenção do imposto de renda.",
                    "palavras": "imposto de renda, isenção", "orientacao_oposicao": "SIM"}, "admin")
    pedidos = []

    def api(url):
        pedidos.append(url)
        return {"dados": [
            {"dataHoraInicio": "2025-04-02T15:00", "tipoDiscurso": "Breves Comunicações",
             "sumario": "Defende a ampliação da isenção do imposto de renda.",
             "transcricao": "Sou a favor de ampliar a isenção do imposto de renda para quem ganha pouco.",
             "urlTexto": "https://www.camara.leg.br/discurso/1"},
            {"dataHoraInicio": "2025-04-01T15:00", "sumario": "Homenagem ao Dia do Atleta.", "transcricao": "..."}],
            "links": []}

    vistos = {}

    def ia(msg):
        vistos["msg"] = msg
        return '```json\n{"posicao": "favor", "confianca": 80, "justificativa": "Defendeu a ampliação.", ' \
               '"evidencias": [{"fonte": 1, "trecho": "Sou a favor de ampliar a isenção"}]}\n```'

    reg = tm.analisar_deputado(tid, 102, "admin", pedir=api, buscar=lambda u: None, ia=ia)
    assert "/deputados/102/discursos" in pedidos[0] and "dataInicio=" in pedidos[0]
    assert reg["posicao"] == "favor" and reg["confianca"] == 80
    assert "Sou a favor" in vistos["msg"] and "Atleta" not in vistos["msg"]      # só discursos do tema
    ev = json.loads(reg["evidencias"])
    assert ev[0]["link"] == "https://www.camara.leg.br/discurso/1"

    # sem discursos nem notícias: não chama a IA
    reg = tm.analisar_deputado(tid, 101, "admin", pedir=lambda u: {"dados": []}, buscar=lambda u: None,
                               ia=lambda m: (_ for _ in ()).throw(AssertionError("não devia chamar")))
    assert reg["posicao"] == "sem_sinal"

    t = tm.obter(tid)
    prev = tm.calcular(t)
    d = {x["codigo"]: x for x in prev["deputados"]}
    assert d[102]["fonte"] == "votos + partido + IA" and d[102]["ia"]["posicao"] == "favor"
    assert 102 not in tm.escolher_para_ia(prev) and 101 not in tm.escolher_para_ia(prev)
    cli = _cliente()
    html = cli.get(f"/termometro/{tid}/deputado/102").get_data(as_text=True)
    assert "Sou a favor de ampliar a isenção" in html and "A favor" in html
    tok = _csrf(cli, "/termometro")
    cli.post(f"/termometro/{tid}/apagar", data={"_csrf": tok})


def test_termometro_busca_proposicao_sem_sigla_e_pela_api():
    import termometro as tm
    assert tm._numero_ano("4675/2025") == (None, 4675, 2025)
    assert tm._numero_ano("PL 4.675/25") == ("PL", 4675, 2025)
    achou = tm.buscar_proposicao("1087/2025", pedir=lambda u: None)          # sem a sigla, no banco do painel
    assert achou[0]["identificacao"] == "PL 1087/2025"
    assert tm.buscar_proposicao("1300/2025", pedir=lambda u: None)[0]["identificacao"] == "MPV 1300/2025"  # só votada
    urls = []

    def api(url):
        urls.append(url)
        return {"dados": [{"id": 9, "siglaTipo": "REQ", "numero": 4675, "ano": 2025, "ementa": "Requer..."},
                          {"id": 7, "siglaTipo": "PL", "numero": 4675, "ano": 2025, "ementa": "Do Executivo."}]}
    achou = tm.buscar_proposicao("4675/2025", pedir=api)
    assert "numero=4675&ano=2025" in urls[0] and "siglaTipo" not in urls[0]
    assert achou[0]["identificacao"] == "PL 4675/2025"                       # projeto antes do requerimento
    cli = _cliente()
    import termometro
    orig = termometro._http_json
    termometro._http_json = api
    try:
        html = cli.get("/termometro?busca=4675/2025").get_data(as_text=True)
    finally:
        termometro._http_json = orig
    assert "PL 4675/2025" in html and 'name="ementa" value="Do Executivo."' in html
    tok = _csrf(cli, "/termometro")
    r = cli.post("/termometro/novo", data={"_csrf": tok, "proposicao_id": "7", "identificacao": "PL 4675/2025",
                                          "ementa": "Do Executivo.", "orientacao_oposicao": "NÃO"})
    tid = int(re.search(r"/termometro/(\d+)", r.headers["Location"]).group(1))
    assert tm.obter(tid)["identificacao"] == "PL 4675/2025"
    cli.post(f"/termometro/{tid}/apagar", data={"_csrf": tok})


def test_termometro_orientacao_do_partido_entra_na_conta():
    import termometro as tm
    cli = _cliente()
    tok = _csrf(cli, "/termometro")
    tid = tm.criar({"proposicao_id": 2480001, "orientacao_oposicao": "NÃO"}, "admin")
    prev = tm.calcular(tm.obter(tid))
    pm = prev["partidos_materia"]
    # PT orientou contra a Oposição nas votações anteriores da matéria → estimado SIM; PL com a Oposição → NÃO
    assert pm["PT"]["orientacao"] == "SIM" and pm["PT"]["fonte"] == "estimada"
    assert pm["PL"]["orientacao"] == "NÃO"
    d = {x["codigo"]: x for x in prev["deputados"]}
    assert "partido" in d[102]["fonte"] and d[102]["partido_materia"]["orientacao"] == "SIM"
    antes = d[102]["p_sim"]
    # equipe informa que o PT vai orientar NÃO: a chance de SIM do Bruno cai
    r = cli.post(f"/termometro/{tid}/partidos", data={"_csrf": tok, "ori_PT": "NÃO", "ori_PL": ""})
    assert r.status_code == 302
    d = {x["codigo"]: x for x in tm.calcular(tm.obter(tid))["deputados"]}
    assert d[102]["partido_materia"]["fonte"] == "informada" and d[102]["p_sim"] < antes
    html = cli.get(f"/termometro/{tid}").get_data(as_text=True)
    assert "Orientação dos partidos nesta matéria" in html and "PT orienta NÃO (informada)" in html
    html = cli.get(f"/termometro/{tid}/deputado/102").get_data(as_text=True)
    assert "orientação do PT nesta matéria" in html and "segue a orientação do partido" in html
    cli.post(f"/termometro/{tid}/partidos", data={"_csrf": tok, "ori_PT": ""})            # volta à estimativa
    assert tm.calcular(tm.obter(tid))["partidos_materia"]["PT"]["fonte"] == "estimada"
    cli.post(f"/termometro/{tid}/apagar", data={"_csrf": tok})
    assert _q("SELECT COUNT(*) FROM termometro_partidos")[0][0] == 0


def test_termometro_individualidade_estado_bandeiras_autoria_e_fator():
    import termometro as tm
    tm.limpar_cache_individual()
    assert tm.ufs_de("am, PA; Nordeste")[:3] == ["AM", "PA", "AL"] and "BA" in tm.ufs_de("Nordeste")
    cli = _cliente()
    tok = _csrf(cli, "/termometro")
    tid = tm.criar({"identificacao": "PL 9999/2025", "ementa": "Endurece as penas de crimes contra a segurança "
                    "pública e cria programa de bolsas para atletas policiais.", "orientacao_oposicao": "SIM"}, "admin")

    def dep(tid_):
        return {x["codigo"]: x for x in tm.calcular(tm.obter(tid_))["deputados"]}
    d = dep(tid)
    tipos = lambda cod: {f["tipo"] for f in d[cod]["fatores"]}  # noqa: E731
    assert "frente" in tipos(101)                       # Frente Parlamentar da Segurança Pública
    assert "autoria" in tipos(106)                      # autora do PL 2100/2025 (bolsas para atletas)
    assert "individual" in d[106]["fonte"]
    base_106 = d[106]["p_sim"]

    # estados: Nordeste beneficiado → deputados da BA, PE e PB puxados para SIM
    cli.post(f"/termometro/{tid}/impacto", data={"_csrf": tok, "ufs_favorecidas": "Nordeste", "ufs_prejudicadas": "RS",
                                                 "temas_proposicao": "segurança pública", "efeito_pauta": "favorece"})
    d = dep(tid)
    assert any(f["tipo"] == "uf" and f["direcao"] == "SIM" for f in d[102]["fatores"])
    assert any(f["tipo"] == "uf" and f["direcao"] == "NÃO" for f in d[104]["fatores"])

    # tema caro informado pela equipe + "contraria a pauta" → puxa para NÃO
    cli.post(f"/termometro/{tid}/deputado/106/bandeira", data={"_csrf": tok, "tema": "Segurança pública",
                                                               "palavras": "polícia, crimes"})
    cli.post(f"/termometro/{tid}/impacto", data={"_csrf": tok, "ufs_favorecidas": "", "temas_proposicao":
                                                 "segurança pública", "efeito_pauta": "contraria"})
    d = dep(tid)
    f106 = [f for f in d[106]["fatores"] if f["tipo"] == "bandeira"]
    assert f106 and f106[0]["direcao"] == "NÃO" and d[106]["p_sim"] < base_106

    # fator avulso da equipe
    cli.post(f"/termometro/{tid}/deputado/107/fator", data={"_csrf": tok, "direcao": "NÃO",
                                                            "motivo": "base eleitoral contrária"})
    d = dep(tid)
    assert any(f["tipo"] == "avulso" and "base eleitoral" in f["rotulo"] for f in d[107]["fatores"])
    html = cli.get(f"/termometro/{tid}").get_data(as_text=True)
    assert "Individualidade dos parlamentares" in html and "Fator da equipe: base eleitoral contrária → NÃO" in html
    html = cli.get(f"/termometro/{tid}/deputado/106").get_data(as_text=True)
    assert "Individualidade do parlamentar" in html and "Segurança pública" in html and "PL 2100/2025" in html

    # IA: impacto da proposição e temas caros do deputado
    t = tm.analisar_impacto(tid, "admin", ia=lambda m: '{"ufs_favorecidas": ["Norte"], "ufs_prejudicadas": [], '
                            '"temas": ["Segurança pública"], "palavras": ["polícia"], "efeito_pauta": "favorece", '
                            '"resumo": "Interessa às bancadas da segurança."}')
    assert t["ufs_favorecidas"].startswith("AC,AM") and t["impacto_origem"] == "ia" and t["efeito_pauta"] == "favorece"
    temas = tm.identificar_bandeiras(101, "admin", ia=lambda m: '{"temas": [{"tema": "Segurança pública", '
                                     '"palavras": ["polícia", "crime"], "justificativa": "Frente da Segurança."}]}')
    assert temas and tm.bandeiras(101)[0]["origem"] == "ia"
    tm.identificar_bandeiras(101, "admin", ia=lambda m: '{"temas": [{"tema": "Empreendedorismo"}]}')  # substitui as da IA
    assert [b["tema"] for b in tm.bandeiras(101)] == ["Empreendedorismo"]
    assert [b["tema"] for b in tm.bandeiras(106)] == ["Segurança pública"]                         # equipe fica
    bid = tm.bandeiras(106)[0]["id"]
    cli.post(f"/termometro/{tid}/deputado/106/bandeira/{bid}/apagar", data={"_csrf": tok})
    assert tm.bandeiras(106) == []
    cli.post(f"/termometro/{tid}/apagar", data={"_csrf": tok})
    assert _q("SELECT COUNT(*) FROM termometro_fatores")[0][0] == 0


# ======================= Ex-deputado acompanhado (Subtenente Gonzaga / Luísa) =======================

def test_ex_deputado_gonzaga_para_luisa():
    """Ex-deputado fora da legislatura: cadastro protegido, vínculo com a Luísa, proposições dos anos do
    mandato, aprovações pela tramitação e tela 'Mandato e aprovações'; nada disso entra nos rankings."""
    import collector
    import ex_deputados
    import paineis
    from db import meta
    from sqlalchemy import delete as dele
    cod = 177282
    adm = _cliente()
    tok = _tok(adm, "/usuarios")
    adm.post("/usuarios", data={"_csrf": tok, "acao": "criar", "login": "luisa.m",
                                "nome": "Luísa Martins", "senha": "senha-segura-9"})
    with engine.begin() as c:
        c.execute(dele(meta).where(meta.c.chave.like("ex:%")))
    assert ex_deputados.garantir_cadastro() == 1 and ex_deputados.garantir_cadastro() == 0
    assert ex_deputados.vincular_usuarios() >= 1      # toda Luísa ativa (ex.: Luisa.Marreco, do Minha Pauta)
    uid = _q("SELECT id FROM usuarios WHERE login='luisa.m'")[0][0]
    assert _q(f"SELECT 1 FROM usuario_deputados WHERE usuario_id={uid} AND codigo_deputado={cod}")
    assert ex_deputados.vincular_usuarios() == 0      # uma vez só (o admin pode desvincular depois)

    with engine.begin() as c:
        collector.limpar_deputados_sem_atividade(c)   # sem voto nem despesa, mas continua no cadastro
    assert paineis.deputado(cod)["nome"] == "Subtenente Gonzaga"
    assert paineis.deputado(cod)["foto"] == "/static/fotos/dep-177282.jpg"

    # perfil (API fictícia)
    det = {"dados": {"nomeCivil": "LUIZ GONZAGA RIBEIRO", "dataNascimento": "1962-05-31",
                     "municipioNascimento": "Manhuaçu", "ufNascimento": "MG",
                     "ultimoStatus": {"nomeEleitoral": "Subtenente Gonzaga", "siglaPartido": "PSD", "siglaUf": "MG",
                                      "situacao": "Fim de Mandato"}}}
    hist = {"dados": [{"idLegislatura": 55, "siglaPartido": "PDT", "siglaUf": "MG", "situacao": "Exercício",
                       "condicaoEleitoral": "Titular"},
                      {"idLegislatura": 56, "siglaPartido": "PDT", "siglaUf": "MG", "situacao": "Exercício"},
                      {"idLegislatura": 56, "siglaPartido": "PSD", "siglaUf": "MG", "situacao": "Exercício"}]}
    resp = {f"/deputados/{cod}": det, f"/deputados/{cod}/historico": hist, f"/deputados/{cod}/frentes": {"dados": []}}
    org = [{"siglaOrgao": "CREDN", "nomeOrgao": "Comissão de Relações Exteriores e de Defesa Nacional",
            "titulo": "Titular", "dataInicio": "2019-03-13T00:00", "dataFim": "2021-03-01T00:00"}]
    ex_deputados.carregar_perfil(cod, ler=lambda u: resp.get(u), ler_paginas=lambda u: org)
    assert paineis.deputado(cod)["foto"] == "/static/fotos/dep-177282.jpg"   # a da Câmara não substitui

    # proposições de 2019 (layout dos arquivos anuais)
    def prop(pid, sigla, num, sit, data_sit="2021-07-01T10:00"):
        return {"id": str(pid), "siglaTipo": sigla, "numero": str(num), "ano": "2019", "ementa": f"Ementa {sigla} {num}",
                "dataApresentacao": "2019-03-01T10:00", "ultimoStatus_dataHora": data_sit,
                "ultimoStatus_descricaoSituacao": sit, "descricaoTipo": sigla}
    props = [prop(880001, "PL", 1, "Transformado em Norma Jurídica"),
             prop(880002, "PL", 2, "Aguardando Apreciação pelo Senado Federal"),
             prop(880003, "PL", 3, "Arquivada"),                   # aprovado só em comissão (tramitação)
             prop(880004, "PL", 4, "Arquivada"),                   # nunca aprovado
             prop(880005, "REQ", 5, "Aprovado"),                   # requerimento: não é projeto
             prop(880006, "PL", 6, "Transformado em Norma Jurídica"),   # de outro deputado
             {**prop(880007, "PL", 7, "Aguardando Parecer do Relator na Comissão de Segurança Pública"),
              "ultimoStatus_uriRelator": f"https://dadosabertos.camara.leg.br/api/v2/deputados/{cod}"}]  # relator
    auts = [{"idProposicao": str(p), "idDeputadoAutor": str(cod), "nomeAutor": "Subtenente Gonzaga",
             "ordemAssinatura": "2" if p == 880002 else "1", "proponente": "1"}
            for p in (880001, 880002, 880003, 880004, 880005)]
    auts.insert(0, {"idProposicao": "880002", "idDeputadoAutor": "999", "nomeAutor": "Outro", "ordemAssinatura": "1",
                    "proponente": "1"})                            # coautoria
    for pid in ("880006", "880007"):
        auts.append({"idProposicao": pid, "idDeputadoAutor": "999", "nomeAutor": "Outro", "ordemAssinatura": "1",
                     "proponente": "1"})
    with engine.begin() as c:
        assert ex_deputados.gravar_ano(c, cod, 2019, props, auts) == 6     # 5 de autoria + 1 relatoria
    assert ex_deputados.anos_do_mandato(cod) == list(range(2015, 2023))

    trams = {880003: [{"dataHora": "2020-11-10T10:00", "siglaOrgao": "CSPCCO", "despacho": "Aprovado o Parecer."}],
             880001: [{"dataHora": "2020-05-05T10:00", "siglaOrgao": "PLEN", "despacho": "Aprovado o Projeto."}]}
    lidos = []

    def ler(pid, ini, fim):
        lidos.append(pid)
        return trams.get(pid, [])
    ex_deputados.carregar_aprovacoes(cod, ler=ler)
    assert 880005 not in lidos and 880001 in lidos               # requerimento não é lido

    ap = {p["identificacao"]: p for p in ex_deputados.projetos_aprovados(cod)}
    assert set(ap) == {"PL 1/2019", "PL 2/2019", "PL 3/2019"}
    assert ap["PL 1/2019"]["classe"] == "lei" and ap["PL 2/2019"]["classe"] == "senado"
    assert ap["PL 3/2019"]["classe"] == "comissao" and ap["PL 3/2019"]["etapas"][0]["data"] == "2020-11-10"
    assert ap["PL 2/2019"]["principal"] is False and ap["PL 1/2019"]["principal"] is True
    assert [p["identificacao"] for p in ex_deputados.projetos_aprovados(cod)][0] == "PL 1/2019"   # norma primeiro

    # rankings da legislatura não incluem o ex-deputado
    assert cod not in {r["codigo"] for r in paineis.ranking_proposicoes()}

    # tela da Luísa
    with engine.begin() as c:
        c.execute(dele(meta).where(meta.c.chave == f"ex:carga:{cod}"))
        from sqlalchemy import insert as ins
        c.execute(ins(meta).values(chave=f"ex:carga:{cod}", valor="2026-11-19T10:00:00"))
    lu = _cliente_usuario("luisa.m", "senha-segura-9")
    r = lu.get("/meu/", follow_redirects=True)
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Subtenente Gonzaga" in html and "Mandato e aprovações" in html
    assert "LUIZ GONZAGA RIBEIRO" in html and "Manhuaçu" in html and "CREDN" in html
    assert "56ª legislatura" in html and "PDT → PSD" in html
    assert "PL 1/2019" in html and "Virou norma jurídica" in html and "PL 3/2019" in html
    assert "PL 4/2019" in html and "Arquivada" in html                   # todos os projetos, não só os aprovados
    assert "PL 7/2019" in html and "Em tramitação" in html and ">relator<" in html
    assert "REQ 5/2019" not in html and "PL 6/2019" not in html
    todos = {p["identificacao"]: p for p in ex_deputados.projetos(cod)}
    assert todos["PL 4/2019"]["classe"] == "encerrado" and todos["PL 7/2019"]["papel"] == "relator"
    assert "REQ 5/2019" in lu.get(f"/meu/{cod}?secao=visao&tipo=todas").get_data(as_text=True)
    rel = lu.get(f"/meu/{cod}?secao=visao&f=relator").get_data(as_text=True)
    assert "PL 7/2019" in rel and "PL 1/2019" not in rel
    assert "Agenda" not in re.search(r'<nav class="mh-nav">(.*?)</nav>', html, re.S).group(1)
    so_lei = lu.get(f"/meu/{cod}?secao=visao&f=lei").get_data(as_text=True)
    assert "PL 1/2019" in so_lei and "PL 2/2019" not in so_lei
    assert lu.get(f"/meu/{cod}?secao=clipping").status_code == 200
    assert lu.get(f"/meu/{cod}?secao=agenda").status_code == 200          # cai na visão geral
    assert lu.get(f"/perfil?deputado={cod}").status_code == 200
    assert "PL 1/2019" in lu.get(f"/proposicoes?deputado={cod}").get_data(as_text=True)


def test_clipping_completa_projeto_aprovado_fora_da_janela():
    """PL 1845/2025 (Carlos Jordy): aprovado no Plenário em 08/07/2026 e hoje "Aguardando Apreciação pelo Senado".
    A aprovação caiu fora da janela de 7 dias e da carga da legislatura — o relatório tem de trazê-la."""
    from datetime import date
    import clipping_auto
    from db import autorias, clipping_aprovacoes, processos
    from sqlalchemy import insert as ins, delete as dele
    with engine.begin() as c:
        c.execute(dele(clipping_aprovacoes).where(clipping_aprovacoes.c.codigo_deputado == 101))
        for pid, ident in ((8951, "PL 1845/2025"), (8952, "PL 1846/2025")):
            c.execute(ins(processos).values(id=pid, identificacao=ident, sigla="PL", ementa="Ementa " + ident,
                                            situacao="Aguardando Apreciação pelo Senado Federal",
                                            data_situacao="2026-07-15"))
            c.execute(ins(autorias).values(processo_id=pid, codigo_deputado=101, principal=True))
    trams = {8951: [{"dataHora": "2026-07-08T13:55", "siglaOrgao": "PLEN",
                     "despacho": "Aprovado o Substitutivo ao Projeto de Lei nº 1.845, de 2025, adotado pelo relator "
                                 "da CCJC. (Sessão Deliberativa Extraordinária de 08/07/2026)"}]}

    def ler(pid, ini, fim):
        if pid == 8952:
            raise RuntimeError("API fora do ar")
        return trams.get(pid, [])
    ids = [p["identificacao"] for p in clipping_auto.sem_aprovacao_registrada(101)]
    assert "PL 1845/2025" in ids and "PL 1846/2025" in ids
    assert clipping_auto.completar_aprovadas(101, ler=ler, hoje=date(2026, 11, 23)) >= 2
    regs = {(r["identificacao"], r["data"]) for r in clipping_auto.do_periodo(101, date(2026, 1, 1), date(2026, 12, 31))}
    assert ("PL 1845/2025", "2026-07-08") in regs                     # data real da aprovação, pela tramitação
    assert ("PL 1846/2025", "2026-07-15") in regs                     # sem tramitação: situação atual
    pend = [p["identificacao"] for p in clipping_auto.sem_aprovacao_registrada(101)]
    assert "PL 1845/2025" not in pend and "PL 1846/2025" in pend            # provisório: será relido
    assert clipping_auto.completar_aprovadas(101, ler=ler, hoje=date(2026, 11, 23)) == 0     # sem duplicar

    # relatório com a API fora do ar: não trava — uma falha e o resto fica provisório
    chamadas = []

    def fora(pid, ini, fim):
        chamadas.append(pid)
        raise RuntimeError("HTTP 504")
    clipping_auto.completar_aprovadas(101, ler=fora, hoje=date(2026, 11, 23), rapido=True)
    assert len(chamadas) == 1
    # a API voltou: a data real substitui o provisório
    trams[8952] = [{"dataHora": "2026-07-01T18:00", "siglaOrgao": "PLEN", "despacho": "Aprovado o Projeto."}]
    assert clipping_auto.completar_aprovadas(101, ler=lambda pid, i, f: trams.get(pid, []),
                                             hoje=date(2026, 11, 23)) >= 1
    regs = {(r["identificacao"], r["data"]) for r in clipping_auto.do_periodo(101, date(2026, 1, 1), date(2026, 12, 31))}
    assert ("PL 1846/2025", "2026-07-01") in regs and ("PL 1846/2025", "2026-07-15") not in regs


def test_votacoes_ao_vivo_grava_so_o_periodo():
    """Busca por data recente: as votações do dia vêm da API na hora e só elas são gravadas,
    sem apagar as demais do ano; as já completas não são relidas."""
    from datetime import date as _date
    orig_pag, orig_get = collector.paginado, collector.get_json
    nova, simb = "2777001-5", "2777002-1"
    pedidos = []

    def fake_pag(caminho, limite_paginas=200):
        pedidos.append(caminho)
        if caminho.startswith("/votacoes?"):
            return [{"id": nova, "siglaOrgao": "PLEN", "data": "2025-11-24"},
                    {"id": simb, "siglaOrgao": "PLEN", "data": "2025-11-24"},
                    {"id": "2777003-1", "siglaOrgao": "CCJC", "data": "2025-11-24"}]
        if caminho == f"/votacoes/{nova}/votos":
            return [{"tipoVoto": "Sim", "deputado_": {"id": 101, "nome": "Ana", "siglaPartido": "PL", "siglaUf": "SP"}},
                    {"tipoVoto": "Não", "deputado_": {"id": 102, "nome": "Bruno", "siglaPartido": "PT", "siglaUf": "BA"}}]
        return []

    def fake_get(caminho):
        if caminho == f"/votacoes/{nova}":
            return {"dados": {"id": nova, "siglaOrgao": "PLEN", "data": "2025-11-24",
                              "dataHoraRegistro": "2025-11-24T18:30:00", "aprovacao": 1, "descricao": "Aprovado.",
                              "proposicoesAfetadas": [{"id": 2777001, "siglaTipo": "PL", "numero": 10, "ano": 2025}],
                              "objetosPossiveis": [], "ultimaAberturaVotacao": {}, "ultimaApresentacaoProposicao": {}}}
        if caminho == f"/votacoes/{simb}":
            return {"dados": {"id": simb, "siglaOrgao": "PLEN", "data": "2025-11-24", "aprovacao": 1,
                              "descricao": "Aprovada a redação final.",
                              "proposicoesAfetadas": [{"id": 2777002, "siglaTipo": "PL", "numero": 11, "ano": 2025}]}}
        if caminho == f"/votacoes/{nova}/orientacoes":
            return {"dados": [{"siglaPartidoBloco": "Governo", "orientacaoVoto": "Não", "codTipoLideranca": "G"},
                              {"siglaPartidoBloco": "Oposição", "orientacaoVoto": "Sim", "codTipoLideranca": "O"}]}
        return None

    antes = {r[0] for r in _q("SELECT id FROM votacoes")}
    antes_simb = {r[0] for r in _q("SELECT id FROM votacoes_simbolicas")}
    collector.paginado, collector.get_json = fake_pag, fake_get
    try:
        n = collector.atualizar_votacoes_periodo(_date(2025, 11, 24), _date(2025, 11, 24), hoje=_date(2025, 11, 24))
        assert n == 2                                       # a nominal e a simbólica são novas
        depois = {r[0] for r in _q("SELECT id FROM votacoes")}
        assert depois == antes | {nova}                     # nada do resto do ano foi apagado
        assert {r[0] for r in _q("SELECT id FROM votacoes_simbolicas")} == antes_simb | {simb}
        assert len(_q(f"SELECT * FROM votos WHERE votacao_id='{nova}'")) == 2
        # segunda busca: a votação já completa não é relida (só a lista do dia e a simbólica)
        pedidos.clear()
        n = collector.atualizar_votacoes_periodo(_date(2025, 11, 24), _date(2025, 11, 24), hoje=_date(2025, 11, 24))
        assert n == 0                                       # nada mudou: a página não recarrega à toa
        assert f"/votacoes/{nova}/votos" not in pedidos and f"/votacoes/{simb}/votos" in pedidos
        assert {r[0] for r in _q("SELECT id FROM votacoes")} == depois
        # no dia seguinte a simbólica de ontem, já lida, não é relida a cada consulta
        pedidos.clear()
        collector.atualizar_votacoes_periodo(_date(2025, 11, 24), _date(2025, 11, 25), hoje=_date(2025, 11, 25))
        assert f"/votacoes/{simb}/votos" not in pedidos
    finally:
        collector.paginado, collector.get_json = orig_pag, orig_get
        collector._SIMBOLICAS_LIDAS.clear()
        with engine.begin() as c:
            c.execute(text(f"DELETE FROM votos WHERE votacao_id='{nova}'"))
            c.execute(text(f"DELETE FROM orientacoes WHERE votacao_id='{nova}'"))
            c.execute(text(f"DELETE FROM orientacoes_partido WHERE votacao_id='{nova}'"))
            c.execute(text(f"DELETE FROM votacoes WHERE id='{nova}'"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE id='{simb}'"))


def test_janela_ao_vivo_so_periodos_recentes():
    from datetime import date as _date
    import app as appmod
    hoje = _date(2026, 11, 24)
    F = metrics.Filtros
    assert appmod._janela_ao_vivo(F(), hoje) == (_date(2026, 11, 23), hoje)
    assert appmod._janela_ao_vivo(F(inicio=hoje, fim=hoje), hoje) == (hoje, hoje)
    assert appmod._janela_ao_vivo(F(inicio=_date(2026, 1, 1), fim=_date(2026, 12, 31)), hoje) == (_date(2026, 11, 17), hoje)
    assert appmod._janela_ao_vivo(F(inicio=_date(2026, 3, 1), fim=_date(2026, 3, 31)), hoje) is None


def test_tela_votacoes_dispara_ao_vivo_e_informa(monkeypatch):
    import threading as _th
    import app as appmod
    import collector as col
    liberar, chamadas = _th.Event(), []

    def fake(ini, fim, hoje=None):
        chamadas.append((ini, fim))
        liberar.wait(5)
        return 2

    monkeypatch.setattr(appmod, "VOTACOES_AO_VIVO", True)
    monkeypatch.setattr(col, "atualizar_votacoes_periodo", fake)
    appmod._ao_vivo.clear()
    cli = _cliente()
    html = cli.get("/votacoes").get_data(as_text=True)
    assert 'id="aoVivo"' in html and "Conferindo na Câmara" in html and len(chamadas) == 1
    ini, fim = chamadas[0]
    cli.get("/votacoes")                                   # em andamento: não dispara de novo
    assert len(chamadas) == 1
    assert cli.get(f"/api/votacoes/ao-vivo?inicio={ini}&fim={fim}").get_json()["status"] == "rodando"
    liberar.set()
    for _ in range(50):
        d = cli.get(f"/api/votacoes/ao-vivo?inicio={ini}&fim={fim}").get_json()
        if d["status"] != "rodando":
            break
        import time as _t; _t.sleep(0.05)
    assert d == {"status": "pronto", "novas": 2}
    assert not appmod._coleta_lock.locked()
    html = cli.get("/votacoes?inicio=2025-01-01&fim=2025-03-31").get_data(as_text=True)   # período antigo
    assert 'id="aoVivo"' not in html and len(chamadas) == 1
    appmod._ao_vivo.clear()


def test_simbolicas_provisorias_pela_tramitacao():
    """Matéria da pauta com "Aprovado o Projeto" na tramitação do PLEN e sem votação oficial: entra como simbólica
    provisória; some quando a oficial aparece; decisões de outros órgãos e duplicatas da nominal são ignoradas."""
    import json as _json
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    from db import plenario_pautas, votacoes_simbolicas
    dia = _date(2025, 11, 25)
    itens = [{"id_principal": "2777010", "projeto": "PL 20/2025", "ementa": "Institui o dia X."},
             {"id_principal": "2777011", "projeto": "PEC 3/2025", "ementa": "Altera a Constituição."}]
    with engine.begin() as c:
        c.execute(plenario_pautas.insert().values(evento_id=999001, data="2025-11-25", titulo="Sessão",
                                                  itens=_json.dumps(itens)))
    trams = {
        2777010: [{"dataHora": "2025-11-25T19:40", "siglaOrgao": "PLEN",
                   "despacho": "Aprovado o Projeto. A matéria vai ao Senado Federal."},
                  {"dataHora": "2025-11-25T10:00", "siglaOrgao": "CCJC", "despacho": "Aprovado o Parecer."}],
        # votação nominal: o despacho traz o placar — vira nominal provisória até sair em /votacoes
        2777011: [{"dataHora": "2025-11-25T18:00", "siglaOrgao": "PLEN",
                   "despacho": "Rejeitada a Emenda de Plenário nº 23. Sim: 146; Não: 315; Abstenção: 1; Total: 462."}],
    }
    ler = lambda pid, ini, fim: trams.get(pid, [])  # noqa: E731
    try:
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: b"<x/>") == 2
        nom = _q("SELECT id, aprovacao, descricao_votacao FROM votacoes_simbolicas WHERE id LIKE 'TRAM-N%'")
        assert len(nom) == 1 and nom[0][1] in (0, False) and nom[0][2] == "Rejeitada a Emenda de Plenário nº 23"
        prov = _q("SELECT id, sigla_materia, numero_materia, ano_materia, aprovacao, descricao_votacao "
                  "FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%' AND id NOT LIKE 'TRAM-N%'")
        assert len(prov) == 1 and tuple(prov[0][1:4]) == ("PL", 20, 2025) and prov[0][4] in (1, True)
        assert prov[0][5] == "Aprovado o Projeto"
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: b"<x/>") == 0                 # nada mudou
        lista = metrics.lista_votacoes(metrics.Filtros(dia, dia, opostas=False), simbolicas=True)
        assert any(v.get("provisoria") for v in lista)
        n = next(v for v in lista if v.get("nominal_provisoria"))
        assert (n["qtd_sim"], n["qtd_nao"]) == (146, 315)
        import proposicao_pdf, sintese_pdf   # nos relatórios conta como nominal, com o placar  # noqa: E401
        d = proposicao_pdf.dados(pid=2777011, buscar=False)
        x = next(x for x in d["votacoes"] if x.get("nominal_provisoria"))
        assert not x["simbolica"] and x["contagem"]["SIM"] == 146
        assert sintese_pdf.balanco([d])["vot_nominais"] >= 1
        assert sintese_pdf.gerar(d)[:4] == b"%PDF"
        with engine.begin() as c:   # a Câmara publicou a simbólica oficial: a provisória sai
            c.execute(votacoes_simbolicas.insert().values(id="2777010-40", ano=2025, data=_dt(2025, 11, 25, 19, 35),
                                                          proposicao_id=2777010, sigla_materia="PL",
                                                          descricao_votacao="Aprovado o Projeto. A matéria vai ao Senado."))
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: b"<x/>") == 1
        assert [r[0][:6] for r in _q("SELECT id FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%'")] == ["TRAM-N"]
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM plenario_pautas WHERE evento_id = 999001"))
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE id = '2777010-40' OR id LIKE 'TRAM-%'"))


def test_requerimento_de_urgencia_provisorio_fora_da_pauta():
    """REQ de urgência votado no Plenário, fora do Minha Pauta (caso de 02/12/2026, REQ 3538/2025): a decisão da
    tramitação do REQ entra como provisória ligada à matéria principal da ementa; o mérito da matéria votado no
    mesmo dia também; REQ de comissão é ignorado; some quando a oficial ("Aprovado o Requerimento.") sai."""
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    from db import votacoes_simbolicas
    dia = _date(2026, 12, 2)
    reqs = [{"id": 2552505, "siglaTipo": "REQ", "numero": 3538, "ano": 2025,
             "ementa": "Requer urgência para o 5875/2013 e seus apensados"},
            {"id": 2654331, "siglaTipo": "REQ", "numero": 386, "ano": 2026, "ementa": "Moção de louvor a PMs do RN"}]
    trams = {
        2552505: [{"dataHora": "2026-12-02T13:55", "siglaOrgao": "PLEN", "despacho": "Matéria sobre a Mesa."},
                  {"dataHora": "2026-12-02T13:55", "siglaOrgao": "PLEN",
                   "despacho": "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)."}],
        2654331: [{"dataHora": "2026-12-02T10:00", "siglaOrgao": "PLEN", "despacho": "Aprovado o Requerimento."}],
        888001: [{"dataHora": "2026-12-02T13:55", "siglaOrgao": "PLEN", "despacho": "Aprovado o Projeto."}],
    }
    lidos = []

    def ler(pid, ini, fim):
        lidos.append(pid)
        return trams.get(pid, [])
    buscar = lambda s, n, a: [(888002, "REQ", "x"), (888001, "PL", "Dispõe sobre Y.")]  # noqa: E731
    kw = dict(ler=ler, baixar_ws=lambda s, n, a: b"<x/>", listar_reqs=lambda i, f: reqs, buscar=buscar)
    try:
        assert sp.atualizar(dia, dia, **kw) == 2
        assert 2654331 not in lidos                         # moção: requerimento de comissão, nem é lido
        prov = _q("SELECT id, proposicao_id, sigla_materia, numero_materia, ano_materia, descricao_votacao, aprovacao "
                  "FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%' ORDER BY descricao_votacao")
        assert len(prov) == 2 and all(p[1] == 888001 and tuple(p[2:5]) == ("PL", 5875, 2013) for p in prov)
        assert prov[0][5] == "Aprovado o Projeto"
        assert prov[1][5] == "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD) (REQ 3538/2025)"
        assert prov[1][6] in (1, True)
        assert sp.atualizar(dia, dia, **kw) == 0                                                     # nada mudou
        lista = metrics.lista_votacoes(metrics.Filtros(dia, dia, opostas=False), simbolicas=True)
        assert sum(1 for v in lista if v.get("provisoria")) == 2
        with engine.begin() as c:   # a Câmara publicou a urgência oficial, ligada à matéria: a provisória sai
            c.execute(votacoes_simbolicas.insert().values(id="888001-5", ano=2026, data=_dt(2026, 12, 2, 18, 20),
                                                          proposicao_id=888001, sigla_materia="PL",
                                                          descricao_votacao="Aprovado o Requerimento."))
        assert sp.atualizar(dia, dia, **kw) == 1
        assert [r[0] for r in _q("SELECT descricao_votacao FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%'")] == \
            ["Aprovado o Projeto"]
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE id = '888001-5' OR id LIKE 'TRAM-%'"))


def test_nominal_provisoria_com_voto_a_voto_do_sitcamaraws():
    """Nominal na tramitação + mesma votação (dia e placar) no serviço antigo: entra em `votacoes` como "WS-..."
    com votos e orientações; sai quando a votação oficial da API aparece."""
    import json as _json
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    from db import plenario_pautas, votacoes
    dia = _date(2025, 11, 26)
    itens = [{"id_principal": "2777020", "projeto": "PL 4887/2023", "ementa": "Dispõe sobre X."}]
    with engine.begin() as c:
        c.execute(plenario_pautas.insert().values(evento_id=999002, data="2025-11-26", titulo="Sessão",
                                                  itens=_json.dumps(itens)))
    trams = {2777020: [{"dataHora": "2025-11-26T13:55", "siglaOrgao": "PLEN",
                        "despacho": "Aprovado o Substitutivo ao Projeto de Lei nº 4.887, de 2023. Sim: 2; Não: 1; "
                                    "Total: 3. Aprovada a Redação Final."}]}
    xml = """<proposicao><Votacoes>
      <Votacao Resumo="Aprovado o Substitutivo ao Projeto de Lei nº 4.887, de 2023. Sim: 2; Não: 1; Total: 3."
               Data="26/11/2025" Hora="17:26" ObjVotacao="SUBSTITUTIVO OFERECIDO PELA RELATORA" codSessao="1">
        <orientacaoBancada><bancada Sigla="PL" orientacao="Não"/><bancada Sigla="Governo" orientacao="Sim"/>
          <bancada Sigla="PSB" orientacao=""/></orientacaoBancada>
        <votos><Deputado Nome="A" ideCadastro="1" Partido="Republican" UF="RR" Voto="Sim       "/>
          <Deputado Nome="B" ideCadastro="2" Partido="PT        " UF="SP" Voto="Sim"/>
          <Deputado Nome="C" ideCadastro="3" Partido="PL        " UF="RJ" Voto="Não"/>
          <Deputado Nome="D" ideCadastro="4" Partido="PL        " UF="RJ" Voto="-"/></votos>
      </Votacao></Votacoes></proposicao>""".encode()
    ler = lambda pid, ini, fim: trams.get(pid, [])  # noqa: E731
    try:
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: xml) == 2   # WS + simbólica da redação
        ws = _q("SELECT id, qtd_sim, qtd_nao, aprovacao, sigla_materia, data FROM votacoes WHERE id LIKE 'WS-%'")
        assert len(ws) == 1 and tuple(ws[0][1:3]) == (2, 1) and ws[0][3] in (1, True) and ws[0][4] == "PL"
        assert "17:26" in str(ws[0][5])
        assert len(_q(f"SELECT * FROM votos WHERE votacao_id = '{ws[0][0]}'")) == 3
        assert len(_q(f"SELECT * FROM orientacoes WHERE votacao_id = '{ws[0][0]}'")) == 2
        assert not _q("SELECT id FROM votacoes_simbolicas WHERE id LIKE 'TRAM-N%'")
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: xml) == 0     # nada mudou
        lista = metrics.lista_votacoes(metrics.Filtros(dia, dia, opostas=False), simbolicas=True)
        assert any(v["id"].startswith("WS-") and v.get("provisoria") for v in lista)
        # sem o serviço antigo: fica só a nominal pela tramitação, com o placar
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: b"<x/>") == 2
        assert not _q("SELECT id FROM votacoes WHERE id LIKE 'WS-%'")
        assert sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: xml) == 2
        with engine.begin() as c:   # a API publicou a oficial: a WS sai
            c.execute(votacoes.insert().values(id="2777020-99", ano=2025, data=_dt(2025, 11, 26, 17, 26),
                                               proposicao_id=2777020, sigla_materia="PL", qtd_sim=2, qtd_nao=1,
                                               descricao_votacao="Aprovado o Substitutivo ao Projeto de Lei nº 4.887"))
        sp.atualizar(dia, dia, ler=ler, baixar_ws=lambda s, n, a: xml)
        assert not _q("SELECT id FROM votacoes WHERE id LIKE 'WS-%'")
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM plenario_pautas WHERE evento_id = 999002"))
            c.execute(text("DELETE FROM votacoes WHERE id = '2777020-99' OR id LIKE 'WS-%'"))
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%'"))
            c.execute(text("DELETE FROM votos WHERE votacao_id LIKE 'WS-%'"))
            c.execute(text("DELETE FROM orientacoes WHERE votacao_id LIKE 'WS-%'"))


def test_requerimentos_votados_na_tramitacao_da_materia():
    """PL 4675/2025 em 03/12/2026: retirada de pauta, adiamento e votação nominal pedidos em Plenário, sem REQ
    numerado, aparecem só na tramitação da matéria ("Votação do Requerimento do Dep. X, que solicita..." e depois
    "Rejeitado o Requerimento."). Cada decisão entra como provisória, com o pedido no texto; a nominal com placar."""
    import json as _json
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    from db import plenario_pautas, votacoes_simbolicas
    dia = _date(2026, 12, 3)
    pid = 2562481
    with engine.begin() as c:
        c.execute(plenario_pautas.insert().values(evento_id=999003, data="2026-12-03", titulo="Sessão", itens=_json.dumps(
            [{"id_principal": str(pid), "projeto": "PL 4675/2025", "ementa": "Mercados digitais."}])))
    h = "2026-12-03T11:00"
    t = lambda seq, desp: {"dataHora": h, "sequencia": seq, "siglaOrgao": "PLEN", "despacho": desp}  # noqa: E731
    trams = {pid: [
        t(23, "Discussão em turno único."),
        t(24, "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita votação nominal para o Requerimento de retirada de pauta."),
        t(25, "Rejeitado o Requerimento."),
        t(26, "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita a retirada de pauta deste Projeto de Lei."),
        t(27, "Encaminhou a Votação a Deputada Soraya Santos (PL/RJ)."),
        t(28, "Rejeitado o Requerimento."),
        t(30, "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da discussão por uma sessão."),
        t(31, "Retirado pelo autor."),
        t(36, "Encerrada a discussão."),
        t(39, "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita adiamento da votação por uma sessão."),
        t(41, "Rejeitado o Requerimento. Sim: 166; Não: 277; Abstenção: 2; Total: 445."),
        t(42, "Votação em turno único."),
    ]}
    kw = dict(ler=lambda p, i, f: trams.get(p, []), baixar_ws=lambda s, n, a: b"<x/>", listar_reqs=lambda i, f: [])
    try:
        assert sp.atualizar(dia, dia, **kw) == 3
        prov = _q("SELECT id, descricao_votacao, aprovacao, etapa FROM votacoes_simbolicas "
                  f"WHERE proposicao_id = {pid} AND id LIKE 'TRAM-%' ORDER BY id")
        textos = sorted(p[1] for p in prov)
        assert any("retirada de pauta deste Projeto" in x for x in textos)
        assert any("votação nominal para o Requerimento" in x for x in textos)
        assert all(x.startswith("Rejeitado o Requerimento — Requerimento do Dep. Sóstenes") for x in textos)
        assert all(p[2] in (0, False) for p in prov)
        nom = [p for p in prov if p[0].startswith("TRAM-N")]
        assert len(nom) == 1 and "adiamento da votação" in nom[0][1] and "166" in nom[0][3]
        with engine.begin() as c:   # a Câmara publica uma delas: só aquela sai
            c.execute(votacoes_simbolicas.insert().values(id="2562481-9", ano=2026, data=_dt(2026, 12, 3, 15, 0),
                                                          proposicao_id=pid, sigla_materia="PL",
                                                          descricao_votacao="Rejeitado o Requerimento."))
        assert sp.atualizar(dia, dia, **kw) == 1
        assert len(_q(f"SELECT id FROM votacoes_simbolicas WHERE proposicao_id = {pid} AND id LIKE 'TRAM-%'")) == 2
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM plenario_pautas WHERE evento_id = 999003"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))


_PORTAL_SESSAO = """<div class="resultadoVotacaoNominal"><h3 class="documentFirstHeading tituloPagina">Votação Nominal e Simbólica</h3>
<ul class="reuniaoDataLocal visualNoMarker"><li><label>Reunião:</label> Sessão Deliberativa Extraordinária</li>
<li><label>Data/Local:</label> 03/12/2026 - Plenário da Câmara dos Deputados</li></ul>
<form id="formVotacao"><input type="hidden" name="reuniao" value="85631"/><select id="dropDownReunioes" name="itemVotacao" class="form-control">
<option value="14051">PL   Nº 4675/2025 - DTQ 9 - PL - EMENDA DE PLENÁRIO Nº 26 (Simbólica)</option>
<option value="14049" selected="selected">PL   Nº 4675/2025 - REQUERIMENTO DE ADIAMENTO DA VOTAÇÃO (Nominal)</option>
<option value="14048">PL   Nº 4675/2025 - REQUERIMENTO DE RETIRADA DE PAUTA (Simbólica)</option>
</select></form><hr/><h4 class="tituloNomePauta"></h4>
{corpo}</div>"""

_PORTAL_VOTACAO = """<ul class="painelVotos clearedBox">
<li class="quorum"><span class="label">Quórum votação</span><span class="qtd">4</span></li>
<li class="sim"><span class="label">Sim</span><span class="qtd">1</span></li>
<li class="nao"><span class="label">Não</span><span class="qtd">2</span></li>
<li class="abstencao"><span class="label">Abstenção</span><span class="qtd">0</span></li>
<li class="obstrucao"><span class="label">Obstrução</span><span class="qtd">0</span></li>
<li class="votoPresidente"><span class="label">Voto do Presidente</span><span class="qtd">1</span></li>
<li class="totalVotantes"><span class="label">Total de votantes</span><span class="qtd">4</span></li></ul>
<div class="painelOrientacaoLiderancas aberto"><div class="containerVotos"><ul>
<li><span class="lideranca">PL</span><span class="voto sim">Sim</span></li>
<li><span class="lideranca">PSB</span></li>
<li><span class="lideranca">Governo</span><span class="voto nao">Não</span></li>
<li><span class="lideranca">Oposição</span><span class="voto sim">Sim</span></li></ul></div>
<a class="toggleOrientacaoLiderancas" href="#">Orientação das Lideranças</a></div>
<h3 class="headSessao-1">Votos</h3><div id="accordion"><div class="partidosContainer"><div class="partido"><h4></h4><div class="titulares"><ul>
<li><span class="nome">Ana Oposição</span> <span class="nomePartido">(PL-SP)</span><span class="votou">-votou<span class="voto sim">Sim</span></span></li>
<li><span class="nome">Bruno Governo</span> <span class="nomePartido">(PT-BA)</span><span class="votou">-votou<span class="voto nao">Não</span></span></li>
<li><span class="nome">Carla Federada</span> <span class="nomePartido">(PCdoB-PE)</span><span class="votou">-votou<span class="voto nao">Não</span></span></li>
<li><span class="nome">Diego Bloco</span> <span class="nomePartido">(MDB-RS)</span></li>
<li><span class="nome">Elisa Presidente</span> <span class="nomePartido">(Republican-PB)</span><span class="votou">-votou<span class="voto">Art. 17</span></span></li>
</ul></div></div></div></div>"""


def test_portal_de_votacoes_nominal_com_voto_a_voto():
    """Página "Votação Nominal e Simbólica" do portal (03/12/2026, PL 4675/2025): a nominal sai lá antes da API,
    com placar, voto de cada deputado e orientações. Entra como nominal provisória completa ("PT-"); a nominal
    provisória da tramitação com o mesmo placar não é repetida; some quando a oficial sai."""
    import json as _json
    from datetime import date as _date, datetime as _dt
    import portal_votacoes as pv
    import simbolicas_provisorias as sp
    from db import agenda, plenario_pautas, votacoes
    dia, pid = _date(2026, 12, 3), 2562481
    sessao = _PORTAL_SESSAO.replace("{corpo}", "")
    votacao = _PORTAL_SESSAO.replace("{corpo}", _PORTAL_VOTACAO)
    itens = pv.ler_itens(sessao)
    assert [(i["item"], i["nominal"], i["sigla"], i["numero"], i["ano"]) for i in itens] == \
        [(14051, False, "PL", 4675, 2025), (14049, True, "PL", 4675, 2025), (14048, False, "PL", 4675, 2025)]
    v = pv.ler_votacao(votacao)
    assert v["dia"] == dia and (v["placar"]["sim"], v["placar"]["nao"]) == (1, 2)
    assert v["orientacoes"] == [("PL", "Sim"), ("Governo", "Não"), ("Oposição", "Sim")]
    assert [(x["nome"], x["uf"], x["voto"]) for x in v["votos"]][-1] == ("Elisa Presidente", "PB", "Art. 17")
    assert len(v["votos"]) == 4                         # quem não votou fica de fora

    pedidos = []

    def baixar(reuniao, item=None):
        pedidos.append((reuniao, item))
        if reuniao != 85631:
            return ""
        return votacao if item == 14049 else sessao
    with engine.begin() as c:
        c.execute(agenda.insert().values(origem="camara", chave="E85631", data="2026-12-03", hora="11:00",
                                         titulo="Sessão", colegiado="PLEN"))
        c.execute(plenario_pautas.insert().values(evento_id=85631, data="2026-12-03", titulo="Sessão", itens=_json.dumps(
            [{"id_principal": str(pid), "projeto": "PL 4675/2025", "ementa": "Mercados digitais."}])))
    pv.ATIVO = True
    try:
        assert pv.atualizar(dia, dia, baixar_=baixar) == 1
        assert (85631, 14049) in pedidos and (85631, 14051) not in pedidos   # só as nominais são abertas
        vt = _q("SELECT id, qtd_sim, qtd_nao, aprovacao, proposicao_id, sigla_materia, numero_materia, descricao_votacao "
                "FROM votacoes WHERE id LIKE 'PT-%'")
        assert len(vt) == 1 and vt[0][0] == "PT-85631-14049" and tuple(vt[0][1:3]) == (1, 2)
        assert vt[0][3] in (0, False) and vt[0][4] == pid and (vt[0][5], vt[0][6]) == ("PL", 4675)
        assert "adiamento da votação" in vt[0][7].lower()
        assert {r[0]: r[1] for r in _q("SELECT codigo_deputado, voto FROM votos WHERE votacao_id='PT-85631-14049'")} == \
            {101: "SIM", 102: "NÃO", 103: "NÃO", 105: "ART. 17"}
        assert len(_q("SELECT * FROM orientacoes WHERE votacao_id='PT-85631-14049'")) == 3
        lista = metrics.lista_votacoes(metrics.Filtros(dia, dia, opostas=False), simbolicas=True)
        assert any(x["id"] == "PT-85631-14049" and x.get("provisoria") for x in lista)
        assert pv.atualizar(dia, dia, baixar_=baixar) == 0                       # nada mudou
        # a tramitação traz a mesma nominal (mesmo placar): não vira outra provisória
        trams = {pid: [{"dataHora": "2026-12-03T11:00", "sequencia": 1, "siglaOrgao": "PLEN",
                        "despacho": "Votação do Requerimento do Dep. X, que solicita adiamento da votação por uma sessão."},
                       {"dataHora": "2026-12-03T11:00", "sequencia": 2, "siglaOrgao": "PLEN",
                        "despacho": "Rejeitado o Requerimento. Sim: 1; Não: 2; Total: 4."}]}
        sp.atualizar(dia, dia, ler=lambda p, i, f: trams.get(p, []), baixar_ws=None, listar_reqs=lambda i, f: [])
        assert not _q("SELECT id FROM votacoes_simbolicas WHERE id LIKE 'TRAM-N%'")
        with engine.begin() as c:   # a Câmara publicou a nominal oficial: a do portal sai
            c.execute(votacoes.insert().values(id="2562481-77", ano=2026, data=_dt(2026, 12, 3, 16, 40), qtd_sim=1,
                                               qtd_nao=2, proposicao_id=pid))
        assert pv.atualizar(dia, dia, baixar_=baixar) == 1
        assert not _q("SELECT id FROM votacoes WHERE id LIKE 'PT-%'")
        assert not _q("SELECT * FROM votos WHERE votacao_id='PT-85631-14049'")
    finally:
        pv.ATIVO = False
        with engine.begin() as c:
            c.execute(text("DELETE FROM agenda WHERE chave = 'E85631'"))
            c.execute(text("DELETE FROM plenario_pautas WHERE evento_id = 85631"))
            c.execute(text("DELETE FROM votacoes WHERE id IN ('2562481-77') OR id LIKE 'PT-%'"))
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE proposicao_id = 2562481"))


def test_pdf_em_lote_sem_votacoes_repetidas():
    """Casos do Resumo de Plenário de 1 a 4/12/2026: urgência dos apensados gravada em cada PL, decisão do REQ
    repetida no REQ e na matéria principal, provisória ao lado da oficial — cada votação sai uma vez só."""
    from datetime import datetime as _dt
    import lote_pdf

    def vt(id_, quando, txt, simb=True, sim=None, nao=None):
        return {"votacao": {"id": id_, "data": quando, "descricao_votacao": txt}, "simbolica": simb,
                "contagem": {"SIM": sim, "NÃO": nao, "ABSTENÇÃO": 0, "OBSTRUÇÃO": 0, "OUTROS": 0}}

    def mat(ident, *vs):
        return {"ident": ident, "votacoes": list(vs)}

    urg_3538 = "Aprovado o requerimento nº 3538/2025, Do Sr. Rodrigo Gambale, que solicita urgência (art. 155)."
    unan = "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)"
    h11, h1804 = _dt(2026, 12, 3, 11, 0), _dt(2026, 12, 2, 18, 4)
    ds = [
        mat("PEC 34/2024",
            vt("TRAM-1", _dt(2026, 12, 4, 10, 0), "Aprovado o Requerimento nº 4.611/2026, dos Senhores Líderes "
               "(REQ 4611/2026)"),
            vt("2458742-9", _dt(2026, 12, 4, 12, 0), "Aprovado: PEC - 2º TURNO", simb=False, sim=409, nao=0)),
        mat("REQ 4611/2026", vt("TRAM-2", _dt(2026, 12, 4, 10, 0),
                                "Aprovado o Requerimento nº 4.611/2026, dos Senhores Líderes")),
        mat("REQ 4612/2026", vt("TRAM-3", h11, unan)),
        mat("REQ 4437/2026", vt("TRAM-4", h11, unan)),
        mat("PL 4754/2024", vt("TRAM-5", h11, unan + " (REQ 4437/2026)")),
        mat("PLP 321/2026", vt("TRAM-6", h11, unan + " (REQ 4612/2026)")),
        mat("PL 5756/2026",
            vt("TRAM-7", _dt(2026, 12, 2, 13, 55), "Aprovado o requerimento nº 4607/2026, Da Sra"),
            vt("TRAM-8", _dt(2026, 12, 2, 13, 55), "Aprovado o requerimento nº 4607/2026, Da Sra"),
            vt("2655695-3", _dt(2026, 12, 2, 21, 11), "Aprovado o requerimento nº 4607/2026, Da Sra. Soraya "
               "Santos, que solicita urgência (art. 155) para o PL 5756/2026.")),
        mat("PL 6200/2025", vt("2593299-5", h1804, urg_3538)),
        mat("PL 6646/2025", vt("2599023-5", h1804, urg_3538)),
        mat("PL 2240/2019", vt("2197769-5", h1804, urg_3538)),
        mat("PL 3965/2024",       # quatro "Rejeitado o Requerimento." oficiais: votações distintas, ficam todas
            vt("2462635-1", _dt(2026, 12, 3, 17, 46), "Rejeitado o Requerimento."),
            vt("2462635-2", _dt(2026, 12, 3, 17, 53), "Rejeitado o Requerimento."),
            vt("2462635-3", _dt(2026, 12, 3, 17, 53), "Rejeitado o Requerimento.")),
        mat("PL 2653/2026", vt("2629121-1", _dt(2026, 12, 3, 17, 53), "Rejeitado o Requerimento.")),
    ]
    out = lote_pdf.sem_repeticoes(ds)
    idents = [d["ident"] for d in out]
    # o REQ some quando a decisão já está na matéria principal; a urgência dos apensados fica num PL só
    assert "REQ 4611/2026" not in idents and "PEC 34/2024" in idents
    assert "REQ 4437/2026" not in idents and "PL 4754/2024" in idents
    assert "REQ 4612/2026" not in idents and "PLP 321/2026" in idents
    assert [d for d in out if d["ident"] == "PL 6200/2025"][0]["votacoes"][0]["votacao"]["tambem_em"] == \
        ["PL 6646/2025", "PL 2240/2019"]
    assert "PL 6646/2025" not in idents and "PL 2240/2019" not in idents
    pl5756 = next(d for d in out if d["ident"] == "PL 5756/2026")
    assert [x["votacao"]["id"] for x in pl5756["votacoes"]] == ["2655695-3"]       # provisórias saem
    assert len(next(d for d in out if d["ident"] == "PL 3965/2024")["votacoes"]) == 3
    assert "PL 2653/2026" in idents                    # texto genérico no mesmo minuto não junta matérias
    pec = next(d for d in out if d["ident"] == "PEC 34/2024")
    assert len(pec["votacoes"]) == 2 and pec["votacoes"][0]["votacao"]["tambem_em"] == ["REQ 4611/2026"]
    total = sum(len(d["votacoes"]) for d in out)
    assert total == 2 + 1 + 1 + 1 + 1 + 3 + 1           # PEC, PL 4754, PLP 321, PL 5756, PL 6200, PL 3965, PL 2653


def test_em_votacao_nao_mostra_o_req_de_urgencia_nas_votacoes_de_merito():
    """PL 4675/2025, 03/12/2026: emendas e redação final vinham com "Em votação: REQ 4612/2025 — Requer regime de
    urgência..." (o objeto que a Câmara liga às simbólicas). No mérito, essa ementa não aparece."""
    import metrics
    import proposicao_pdf
    eta = "REQ 4612/2025 — Requer regime de urgência para apreciação do Projeto de Lei nº 4.675, de 2025"
    for descr, tipo in (("Rejeitada a Emenda de Plenário nº 21.", "Emenda"),
                        ("Aprovada a Redação Final assinada pelo relator.", "Redação final"),
                        ("Aprovado o Projeto de Lei nº 2.653, de 2026.", "Texto principal")):
        v = {"descricao_votacao": descr, "etapa": eta}
        v["tipo_etapa"] = metrics.tipo_etapa(v)
        assert v["tipo_etapa"] == tipo and proposicao_pdf._em_votacao(v) is None
    v = {"descricao_votacao": "Rejeitado o Requerimento.", "etapa": eta}
    v["tipo_etapa"] = metrics.tipo_etapa(v)
    assert v["tipo_etapa"] == "Urgência" and proposicao_pdf._em_votacao(v) == eta     # a urgência em si: fica


def test_pdf_em_lote_tem_sumario_das_proposicoes():
    """O Resumo de Plenário abre com o sumário: proposição, datas em que foi votada e resultado, com link."""
    from datetime import datetime as _dt
    import io as _io
    from pypdf import PdfReader
    import proposicao_pdf
    import sintese_pdf

    def vt(i, q, txt, tipo, aprov, simb=True):
        return {"votacao": {"id": i, "data": q, "descricao_votacao": txt, "tipo_etapa": tipo, "aprovacao": aprov},
                "simbolica": simb, "orientacoes": [], "placar": [], "traidores": [], "gov": None, "opo": None,
                "contagem": {"SIM": None, "NÃO": None, "ABSTENÇÃO": None, "OBSTRUÇÃO": 0, "OUTROS": 0}}
    lista = [
        {"ident": "PL 4675/2025", "proc": None, "ementa": "Mercados digitais.", "autores": [], "historico": [],
         "pid": None, "votacoes": [vt("a", _dt(2026, 12, 3, 13, 58), "Rejeitado o Requerimento.", "Urgência", False),
                                   vt("b", _dt(2026, 12, 3, 17, 20), "Aprovada a Redação Final", "Redação final", True)]},
        {"ident": "PL 5756/2026", "proc": None, "ementa": "Internet nas escolas.", "autores": [], "historico": [],
         "pid": None, "votacoes": [vt("c", _dt(2026, 12, 2, 21, 11), "Aprovado o requerimento", "Urgência", True)]},
    ]
    linhas = sintese_pdf.sumario_linhas(lista)
    assert [(r["ident"], r["datas"], r["resultado"]) for r in linhas] == [
        ("PL 4675/2025", "03/12", "Aprovada (simbólica)"), ("PL 5756/2026", "02/12", "Urgência aprovada")]
    for pdf in (proposicao_pdf.gerar_varios(lista, titulo="Resumo de Plenário"), sintese_pdf.gerar_varios(lista)):
        r = PdfReader(_io.BytesIO(pdf))
        txt = r.pages[0].extract_text()
        assert "Sumário" in txt and "Urgência aprovada" in txt and "Aprovada (simbólica)" in txt
        links = [a.get_object() for a in (r.pages[0].get("/Annots") or [])]
        assert sum(1 for a in links if a.get("/Subtype") == "/Link") == 2      # cada proposição leva até ela


def test_recarga_do_ano_nao_apaga_provisorias_do_dia_mais_recente():
    """Deploy de 04/12/2026: a coleta completa recarregou o ano e apagou as provisórias da PEC 34/2024 (portal e
    tramitação); por uns minutos, até a atualização ao vivo regravar, a PEC sumia do Resumo de Plenário. A recarga
    só apaga provisórias de dias que o arquivo oficial já cobre."""
    from datetime import datetime as _dt
    import collector
    from db import engine, votacoes, votacoes_simbolicas, votos
    ano = 2031
    with engine.begin() as c:
        c.execute(votacoes.insert(), [
            {"id": "PT-900-1", "ano": ano, "data": _dt(ano, 12, 4, 12, 0), "descricao_votacao": "2º turno"},
            {"id": "PT-900-0", "ano": ano, "data": _dt(ano, 12, 1, 12, 0), "descricao_votacao": "velha"},
            {"id": "OFIC-ANTIGA", "ano": ano, "data": _dt(ano, 11, 1, 12, 0), "descricao_votacao": "some"}])
        c.execute(votos.insert(), [{"votacao_id": "PT-900-1", "codigo_deputado": 1, "nome": "A", "voto": "SIM"}])
        c.execute(votacoes_simbolicas.insert(), [
            {"id": "TRAM-hoje", "ano": ano, "data": _dt(ano, 12, 4, 10, 0), "proposicao_id": 2458742,
             "sigla_materia": "PEC", "descricao_votacao": "Aprovada a Redação Final"},
            {"id": "TRAM-velha", "ano": ano, "data": _dt(ano, 12, 2, 10, 0), "proposicao_id": 2458742,
             "sigla_materia": "PEC", "descricao_votacao": "x"}])
    lv = [{"id": "777-1", "dataHoraRegistro": f"{ano}-12-03T18:00:00", "siglaOrgao": "PLEN", "descricao": "Aprovado"},
          {"id": "777-2", "dataHoraRegistro": f"{ano}-12-03T19:00:00", "siglaOrgao": "PLEN",
           "descricao": "Aprovado o Requerimento."}]
    lvotos = [{"idVotacao": "777-1", "deputado_id": "1", "deputado_nome": "A", "voto": "Sim",
               "deputado_siglaPartido": "PL", "deputado_siglaUf": "DF"}]
    lprops = [{"idVotacao": "777-2", "proposicao_id": "777", "proposicao_siglaTipo": "PL",
               "proposicao_numero": "1", "proposicao_ano": str(ano)}]
    try:
        with engine.begin() as c:
            collector.gravar_votacoes_ano(c, ano, lv, lvotos, [], lprops, [])
        ids = {r[0] for r in _q(f"SELECT id FROM votacoes WHERE ano = {ano}")}
        assert ids == {"777-1", "PT-900-1"}               # a de hoje fica; a velha e a antiga oficial saem
        assert _q("SELECT COUNT(*) FROM votos WHERE votacao_id = 'PT-900-1'")[0][0] == 1
        simb = {r[0] for r in _q(f"SELECT id FROM votacoes_simbolicas WHERE ano = {ano}")}
        assert "TRAM-hoje" in simb and "TRAM-velha" not in simb
    finally:
        with engine.begin() as c:
            for t in ("votacoes", "votacoes_simbolicas"):
                c.execute(text(f"DELETE FROM {t} WHERE ano = {ano}"))
            c.execute(text("DELETE FROM votos WHERE votacao_id IN ('PT-900-1', '777-1')"))


def test_provisorias_nao_somem_quando_a_api_falha():
    """O Resumo de Plenário mudava de tamanho a cada geração: na atualização ao vivo, a tramitação que a API da
    Câmara não devolvia (erro, tempo esgotado) apagava as provisórias da matéria. Agora elas ficam."""
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    import lote_pdf
    from db import plenario_pautas, votacoes_simbolicas
    dia = _date(2032, 12, 2)
    with engine.begin() as c:
        c.execute(votacoes_simbolicas.insert().values(
            id="TRAM-555001-3212021000", ano=2032, data=_dt(2032, 12, 2, 10, 0), proposicao_id=555001,
            sigla_materia="PL", numero_materia=1, ano_materia=2032, descricao_votacao="Aprovado o Projeto",
            aprovacao=True, etapa=sp.ETAPA))
    def ler(pid, ini, fim):
        raise TimeoutError("API da Câmara fora do ar")
    try:
        orig = sp._itens_pauta
        sp._itens_pauta = lambda c, i, f: [(555001, "PL 1/2032", "Teste")]
        sp.atualizar(dia, dia, ler=ler, baixar_ws=None, listar_reqs=None, buscar=lambda *a: [])
        assert _q("SELECT id FROM votacoes_simbolicas WHERE id = 'TRAM-555001-3212021000'")   # continua lá
    finally:
        sp._itens_pauta = orig
        with engine.begin() as c:
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE id LIKE 'TRAM-555001%'"))
    ds = [{"ident": "PL 1", "votacoes": [{"votacao": {"id": "TRAM-1"}}, {"votacao": {"id": "2458742-9"}}]},
          {"ident": "PL 2", "votacoes": [{"votacao": {"id": "PT-9-1"}}]}]
    assert lote_pdf.provisorias(ds) == 2


def test_urgencia_so_do_lado_do_req_nao_some():
    """02/12/2026: a Câmara gravou várias urgências só no REQ (REQ 4537/2026, "Aprovado, por unanimidade, o
    Requerimento de Urgência"), sem cópia na matéria. Elas ficam; a do REQ 3538/2025, repetida em cada PL, não."""
    from datetime import datetime as _dt
    import collector
    from db import votacoes_simbolicas
    q = _dt(2033, 12, 2, 19, 27)
    simb = {
        "2660013-7": {"id": "2660013-7", "ano": 2033, "data": q, "proposicao_id": 2660013, "sigla_materia": "REQ",
                      "numero_materia": 4537, "ano_materia": 2033,
                      "descricao_votacao": "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)."},
        "2552505-8": {"id": "2552505-8", "ano": 2033, "data": q, "proposicao_id": 2552505, "sigla_materia": "REQ",
                      "numero_materia": 3538, "ano_materia": 2033,
                      "descricao_votacao": "Aprovado por unanimidade o Requerimento de Urgência (art. 155 do RICD)."},
        "2593299-18": {"id": "2593299-18", "ano": 2033, "data": q, "proposicao_id": 2593299, "sigla_materia": "PL",
                       "numero_materia": 6200, "ano_materia": 2025,
                       "descricao_votacao": "Aprovado o requerimento nº 3538/2033, Do Sr. Rodrigo Gambale, que "
                                            "solicita urgência (art. 155) para o PL 5875/2013."},
    }
    orig = collector._materia_da_simbolica
    collector._materia_da_simbolica = lambda c, s, buscar_api=True: None
    try:
        with engine.begin() as c:
            collector._gravar_simbolicas(c, 2033, simb, parcial=True)
        ids = {r[0] for r in _q("SELECT id FROM votacoes_simbolicas WHERE ano = 2033")}
        assert ids == {"2660013-7", "2593299-18"}
    finally:
        collector._materia_da_simbolica = orig
        with engine.begin() as c:
            c.execute(text("DELETE FROM votacoes_simbolicas WHERE ano = 2033"))
    import sintese_pdf
    vs = [{"votacao": {"tipo_etapa": "Urgência", "aprovacao": True}, "simbolica": True}]
    b = sintese_pdf.balanco([{"votacoes": vs}])
    assert b["urgencias"] == 1 and b["outras"] == 0


def test_sumario_ementa_inteira_e_cor_do_resultado():
    import sintese_pdf
    longa = "Altera a Lei nº 12.529, de 30 de novembro de 2011, " * 6
    def vt(tipo, aprov, simb):
        return {"votacao": {"tipo_etapa": tipo, "aprovacao": aprov, "data": "2026-12-02T18:00:00"}, "simbolica": simb}
    lista = [{"ident": "PL 1", "ementa": longa, "votacoes": [vt("Texto principal", True, False)]},
             {"ident": "PL 2", "ementa": "x", "votacoes": [vt("Redação final", True, True)]},
             {"ident": "PL 3", "ementa": "y", "votacoes": [vt("Urgência", True, True)]}]
    ls = sintese_pdf.sumario_linhas(lista)
    assert ls[0]["ementa"] == " ".join(longa.split()) and "…" not in ls[0]["ementa"]      # não corta
    assert [r["tipo"] for r in ls] == ["nominal", "simbolica", "urgencia"]


def test_requerimentos_da_materia_ganham_o_objeto_da_tramitacao():
    """PL 2653/2026, 03/12/2026: a Câmara publicou três "Rejeitado o Requerimento." ligados ao REQ de urgência, e
    o relatório dizia "Urgência rejeitada" três vezes. A tramitação mostra que foram votação nominal do adiamento,
    adiamento da discussão e adiamento da votação."""
    from datetime import date as _date, datetime as _dt
    import simbolicas_provisorias as sp
    import proposicao_pdf
    from db import votacoes_simbolicas
    pid, dia = 2629121, _date(2034, 12, 3)
    eta = "REQ 3404/2034 — Requer a urgência do PL 2653/2034"
    ofs = [(f"{pid}-{i}", _dt(2034, 12, 3, 17, m), txt, ap) for i, m, txt, ap in (
        (1, 30, "Rejeitado o Requerimento.", False), (2, 31, "Rejeitado o Requerimento.", False),
        (3, 39, "Rejeitado o Requerimento.", False), (4, 45, "Aprovado o Projeto de Lei nº 2.653, de 2034.", True))]
    with engine.begin() as c:
        c.execute(votacoes_simbolicas.insert(), [
            {"id": i, "ano": 2034, "data": q, "proposicao_id": pid, "sigla_materia": "PL", "numero_materia": 2653,
             "ano_materia": 2034, "descricao_votacao": t, "aprovacao": a, "etapa": eta} for i, q, t, a in ofs])
    h = "2034-12-03T11:00"
    trams = [{"dataHora": h, "siglaOrgao": "PLEN", "sequencia": n, "despacho": d} for n, d in enumerate((
        "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita votação nominal para o Requerimento de "
        "adiamento da discussão.", "Rejeitado o Requerimento.",
        "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da discussão por uma sessão.",
        "Rejeitado o Requerimento.",
        "Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da votação por uma sessão.",
        "Rejeitado o Requerimento.", "Aprovado o Projeto de Lei nº 2.653, de 2034."), 1)]
    orig = sp._itens_pauta
    sp._itens_pauta = lambda c, i, f: [(pid, "PL 2653/2034", "Prêmio às jogadoras")]
    try:
        sp.atualizar(dia, dia, ler=lambda p, i, f: trams if p == pid else [], baixar_ws=None, listar_reqs=None,
                     buscar=lambda *a: [])
        assert not _q("SELECT id FROM votacoes_simbolicas WHERE id LIKE 'TRAM-%'")     # tudo já é oficial
        d = proposicao_pdf.dados(pid, f"{pid}-4", buscar=False)
        rot = [(x["votacao"]["tipo_etapa"], x["votacao"].get("rotulo")) for x in d["votacoes"]]
        assert rot[0] == ("Adiamento", "Requerimento de votação nominal para o Requerimento de adiamento da discussão")
        assert rot[1] == ("Adiamento", "Requerimento de adiamento da discussão por uma sessão")
        assert rot[2] == ("Adiamento", "Requerimento de adiamento da votação por uma sessão")
        assert rot[3][0] == "Texto principal"
        assert d["votacoes"][0]["votacao"]["complemento"] == "Autoria: Dep. Sóstenes Cavalcante"
    finally:
        sp._itens_pauta = orig
        with engine.begin() as c:
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))
            c.execute(text(f"DELETE FROM votacoes_objeto WHERE votacao_id LIKE '{pid}-%'"))


def test_texto_base_nominal_com_ressalva_e_subemenda_substitutiva():
    """Semana de 1 a 4/12/2026: o card "aprovadas em votação nominal" dava 1. O substitutivo do PLP 150/2022
    ("..., ressalvado o destaque", 396 × 41) saía como Destaque, e a subemenda substitutiva do PL 4675/2025
    (311 × 160) não contava como texto-base; as duas caíam na redação final simbólica."""
    import metrics
    import sintese_pdf
    def vt(txt, aprov, simb):
        v = {"descricao_votacao": txt, "aprovacao": aprov}
        v["tipo_etapa"] = metrics.tipo_etapa(v)
        return {"votacao": v, "simbolica": simb}
    plp150 = [vt("Aprovado o Substitutivo ao Projeto de Lei Complementar nº 150, de 2022, adotado pelo relator, "
                 "ressalvado o destaque. Sim: 396; Não: 41", True, False),
              vt("Mantido o texto.", None, True), vt("Aprovada a Redação Final assinada pelo relator.", True, True)]
    pl4675 = [vt("Rejeitado o Requerimento.", False, True),
              vt("Aprovada a Subemenda Substitutiva ao Projeto de Lei nº 4.675, de 2025, adotada pelo relator, "
                 "ressalvados os destaques. Sim: 311; Não: 160", True, False),
              vt("Rejeitada a Emenda de Plenário nº 21.", False, True),
              vt("Aprovada a Redação Final assinada pelo relator.", True, True)]
    assert plp150[0]["votacao"]["tipo_etapa"] == "Substitutivo"
    assert pl4675[1]["votacao"]["tipo_etapa"] == "Subemenda"
    b = sintese_pdf.balanco([{"votacoes": plp150}, {"votacoes": pl4675}])
    assert b["apr_nominal"] == 2 and b["apr_simbolica"] == 0
    assert metrics.tipo_etapa({"descricao_votacao": "Rejeitada a Subemenda nº 2."}) == "Subemenda"
    assert sintese_pdf.texto_base([vt("Rejeitada a Subemenda nº 2.", False, True)]) is None   # não substitutiva


def test_cards_nominais_aprovadas_e_outras():
    """Card de proposições aprovadas em votação nominal (texto-base) e card das outras votações nominais
    (requerimentos, destaques, emendas, 2º turno...)."""
    import sintese_pdf
    def vt(tipo, aprov, simb):
        return {"votacao": {"tipo_etapa": tipo, "aprovacao": aprov, "descricao_votacao": "Subemenda Substitutiva"},
                "simbolica": simb}
    lista = [{"votacoes": [vt("Adiamento", False, False), vt("Subemenda", True, False), vt("Redação final", True, True)]},
             {"votacoes": [vt("Urgência", True, False)]},                                   # REQ 4599 nominal
             {"votacoes": [vt("1º turno", True, False), vt("2º turno", True, False)]},       # PEC: 1 + 1 outra
             {"votacoes": [vt("Texto principal", False, False)]}]                            # rejeitada nominal
    b = sintese_pdf.balanco(lista)
    assert b["apr_nominal"] == 2 and b["vot_nominais"] == 6
    assert b["outras_nominais"] == 4          # adiamento, urgência, 2º turno, texto rejeitado


def test_relatorio_em_lote_lento_mostra_espera_e_depois_o_pdf():
    """04/12/2026: com muitas matérias o relatório passava de um minuto e o navegador desistia (499). Agora o
    pedido devolve uma página que se recarrega sozinha até o PDF ficar pronto."""
    import time as _t
    import app as app_mod
    import lote_pdf
    orig_g, orig_e = lote_pdf.gerar, app_mod.RELATORIO_ESPERA
    def lento(f, busca="", modo="completo"):
        _t.sleep(0.6)
        return b"%PDF-teste", 3, 3
    lote_pdf.gerar, app_mod.RELATORIO_ESPERA = lento, 0.05
    try:
        cli = _cliente()
        url = "/votacoes/relatorio.pdf?inicio=2031-01-01&fim=2031-01-02&modo=completo"
        r = cli.get(url)
        assert r.status_code == 200 and "Gerando o Resumo de Plenário" in r.get_data(as_text=True)
        assert 'http-equiv=refresh' in r.get_data(as_text=True)
        _t.sleep(0.8)
        r = cli.get(url)
        assert r.status_code == 200 and r.data.startswith(b"%PDF")
    finally:
        lote_pdf.gerar, app_mod.RELATORIO_ESPERA = orig_g, orig_e
        app_mod._relatorios.clear()


def test_cards_outras_votacoes_nominais_e_urgencia_do_req_nos_apensados():
    """Card "outras votações nominais": nominais que não são da proposição em si. E a urgência do REQ 4599/2026,
    nominal no REQ e repetida nos apensados, fica só no REQ."""
    from datetime import datetime as _dt
    import lote_pdf
    import sintese_pdf
    def vt(tipo, aprov, simb, txt="x", q=_dt(2026, 12, 2, 19, 29), i=None):
        return {"votacao": {"id": i or f"{tipo}{q}{txt}", "tipo_etapa": tipo, "aprovacao": aprov,
                            "descricao_votacao": txt, "data": q}, "simbolica": simb,
                "contagem": {"SIM": 397, "NÃO": 28}}
    lista = [{"votacoes": [vt("1º turno", True, False), vt("2º turno", True, False)]},       # PEC: da proposição
             {"votacoes": [vt("Adiamento", False, False), vt("Subemenda", True, False, "Subemenda Substitutiva"),
                           vt("Redação final", True, True)]},
             {"votacoes": [vt("Urgência", True, False)]}]
    b = sintese_pdf.balanco(lista)
    assert b["nominais_acessorias"] == 2                     # adiamento + urgência
    ds = [{"ident": "REQ 4599/2026", "votacoes": [vt("Urgência", True, False, "Aprovado o Requerimento de "
                                                   "Urgência (Art. 155 do RICD). Sim: 397; Não: 28", i="2661311-7")]},
          {"ident": "PL 2509/2022", "votacoes": [vt("Urgência", True, True, "Aprovado o requerimento nº 4599/2026, "
                                                  "Da Sra. Tabata Amaral, que solicita urgência", _dt(2026, 12, 2, 19, 41), "2335147-26")]},
          {"ident": "PL 71/2023", "votacoes": [vt("Urgência", True, True, "Aprovado o requerimento nº 4599/2026, "
                                                "Da Sra. Tabata Amaral, que solicita urgência", _dt(2026, 12, 2, 19, 41), "2345748-22")]}]
    out = lote_pdf.sem_repeticoes(ds)
    assert [d["ident"] for d in out] == ["REQ 4599/2026"]
    assert out[0]["votacoes"][0]["votacao"]["tambem_em"] == ["PL 2509/2022", "PL 71/2023"]


def test_dedup_provisorias_da_pec_e_urgencia_do_req_na_materia():
    """PEC 34/2024: o portal gravou 409 e 395 (lidos antes de fechar) e a oficial saiu com 465 e 448; a
    provisória sai. PLP 321/2026: "(REQ 4612/2026)" pela tramitação às 11:00 e a oficial no REQ 4612 às 13:37:
    fica só no REQ."""
    from datetime import datetime as _dt
    import lote_pdf
    def vt(i, tipo, q, txt="x", simb=False, sim=1, nao=0):
        return {"votacao": {"id": i, "tipo_etapa": tipo, "data": q, "descricao_votacao": txt, "aprovacao": True},
                "simbolica": simb, "contagem": {"SIM": sim, "NÃO": nao}}
    d4 = _dt(2034, 12, 4, 12, 0)
    pec = {"ident": "PEC 34/2024", "votacoes": [
        vt("PT-1-2", "2º turno", d4, sim=409), vt("PT-1-3", "1º turno", d4, sim=395, nao=2),
        vt("2458742-130", "1º turno", _dt(2034, 12, 4, 11, 55), sim=448, nao=3),
        vt("2458742-137", "2º turno", _dt(2034, 12, 4, 12, 43), sim=465)]}
    unan = "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)"
    req = {"ident": "REQ 4612/2034", "votacoes": [vt("2661809-7", "Urgência", _dt(2034, 12, 3, 13, 37), unan, True)]}
    plp = {"ident": "PLP 321/2034", "votacoes": [vt("TRAM-9", "Urgência", _dt(2034, 12, 3, 11, 0),
                                                  unan + " (REQ 4612/2034)", True)]}
    out = lote_pdf.sem_repeticoes([pec, req, plp])
    assert [d["ident"] for d in out] == ["PEC 34/2024", "REQ 4612/2034"]
    assert [x["votacao"]["id"] for x in out[0]["votacoes"]] == ["2458742-130", "2458742-137"]
    assert out[1]["votacoes"][0]["votacao"]["tambem_em"] == ["PLP 321/2034"]


# ---------------- semana real: 1 a 4/12/2026 (Dados Abertos da Câmara) ----------------
# Os ids, horários e o jeito de gravar são os publicados pela Câmara (inclusive as cópias da urgência em cada
# apensado e o mesmo requerimento gravado no REQ). O ano vai para 2036 para não cruzar com outros testes.
# Gabarito: 32 proposições — 02/12: 23 (7 de mérito + 16 urgências), 03/12: 8, 04/12: 1.

_SEMANA_PROC = {   # id -> (sigla, número, ano)
    2405324: ("PL", 5621, 2023), 2642095: ("PL", 4909, 2026), 2628054: ("PL", 2632, 2026),
    2336566: ("PL", 2726, 2022), 2341099: ("PLP", 150, 2022), 2643736: ("PL", 5072, 2026),
    2636164: ("PL", 3402, 2026), 2633467: ("REQ", 3561, 2026), 2655695: ("PL", 5756, 2026),
    2661567: ("REQ", 4607, 2026), 2661313: ("REQ", 4600, 2026), 2345748: ("PL", 71, 2023),
    2377756: ("PL", 3889, 2023), 2335147: ("PL", 2509, 2022), 2661311: ("REQ", 4599, 2026),
    2285209: ("PL", 2005, 2021), 2212206: ("PL", 4101, 2019), 2209855: ("PL", 3777, 2019),
    2660246: ("REQ", 4558, 2026), 2660013: ("REQ", 4537, 2026), 2659669: ("REQ", 4531, 2026),
    2659058: ("REQ", 4517, 2026), 2658903: ("REQ", 4513, 2026), 2640723: ("PL", 4048, 2026),
    2655431: ("REQ", 4487, 2026), 2593009: ("PL", 2263, 2026), 2654481: ("REQ", 4475, 2026),
    2652982: ("REQ", 4439, 2026), 2652980: ("REQ", 4438, 2026), 2652526: ("REQ", 4427, 2026),
    2605328: ("PL", 808, 2026), 2602830: ("PL", 525, 2026), 2607841: ("REQ", 1366, 2026),
    2593299: ("PL", 6200, 2025), 2599023: ("PL", 6646, 2025), 2197769: ("PL", 2240, 2019),
    2461408: ("PL", 3847, 2024), 2552505: ("REQ", 3538, 2025),
    2661809: ("REQ", 4612, 2026), 2660334: ("REQ", 4559, 2026), 2652979: ("REQ", 4437, 2026),
    2448532: ("PL", 2826, 2024), 110593: ("PL", 724, 2003), 2562481: ("PL", 4675, 2025),
    2629121: ("PL", 2653, 2026), 2462635: ("PL", 3965, 2024), 2458742: ("PEC", 34, 2024),
    2661740: ("REQ", 4611, 2026), 2660024: ("PLP", 321, 2026),
}

_URG = "Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)."
_REJ = "Rejeitado o Requerimento."


def _req_copia(n, autor, alvo):
    return f"Aprovado o requerimento nº {n}, {autor}, que solicita urgência (art. 155) para o {alvo}."


# (id, "dd hh:mm:ss", descrição, aprovação, placar (sim, não) se nominal)
_SEMANA_VOT = [
    # ---- 02/12
    ("2552505-8", "02 18:04:25", _URG, 1, None),
    *[(f"{p}-18", "02 18:04:26", _req_copia("3538/2025", "Do Sr. Rodrigo Gambale", "PL 5875/2013"), 1, None)
      for p in (2593299, 2599023, 2197769, 2461408)],
    ("2636164-37", "02 18:33:41", "Aprovado o Substitutivo ao Projeto de Lei nº 3.402, de 2026, adotado pelo relator "
                                  "da Comissão de Ciência, Tecnologia e Inovação.", 1, (295, 114)),
    ("2636164-40", "02 18:34:58", "Aprovada a Redação Final assinada pelo relator, Dep. André Figueiredo (PDT-CE).", 1, None),
    ("2643736-22", "02 18:58:51", "Aprovado o Substitutivo ao Projeto de Lei nº 5.072, de 2026, adotado pela relatora "
                                  "da Comissão de Viação e Transportes.", 1, None),
    ("2643736-25", "02 18:59:49", "Aprovada a Redação Final assinada pela relatora, Dep. Lídice da Mata (PSB/BA).", 1, None),
    ("2607841-7", "02 18:59:54", _URG, 1, None),
    *[(f"{p}-17", "02 18:59:54", _req_copia("1366/2026", "Da Sra. Renilce Nicodemos", "PL 6052/2025"), 1, None)
      for p in (2605328, 2602830)],
    ("2652526-7", "02 19:00:36", _URG, 1, None),
    ("2652980-7", "02 19:02:14", _URG, 1, None),
    ("2652982-7", "02 19:02:54", "Aprovado o Requerimento de Urgência (Art. 155 do RICD).", 1, None),
    ("2654481-8", "02 19:08:02", _URG, 1, None),
    ("2593009-17", "02 19:08:02", _req_copia("4475/2026", "Do Sr. Fulano", "PL 2263/2026"), 1, None),
    ("2655431-8", "02 19:10:34", _URG, 1, None),
    ("2640723-15", "02 19:10:34", _req_copia("4487/2026", "Do Sr. Delegado Palumbo e outros", "PL 562/2026"), 1, None),
    ("2658903-7", "02 19:12:10", _URG, 1, None),
    ("2659058-7", "02 19:13:12", "Aprovado o Requerimento de Urgência (Art. 155 do RICD).", 1, None),
    ("2659669-7", "02 19:24:44", "Aprovado o Requerimento de Urgência (Art. 155 do RICD). Sim: 268; Não: 119; "
                                 "Total: 387.", 1, (268, 119)),
    ("2660013-7", "02 19:27:49", _URG, 1, None),
    ("2660246-7", "02 19:29:12", "Aprovado o Requerimento de Urgência (Art. 155 do RICD).", 1, None),
    *[(f"{p}-18", "02 19:29:12", _req_copia("4558/2026", "Dos Srs. Lucas Redecker e Adolfo Viana", "PL 2231/2019"), 1, None)
      for p in (2285209, 2212206, 2209855)],
    ("2661311-7", "02 19:41:32", "Aprovado o Requerimento de Urgência (Art. 155 do RICD). Sim: 397; Não: 28; "
                                 "Abstenção: 1; Total: 426.", 1, (397, 28)),
    *[(f"{p}-22", "02 19:41:32", _req_copia("4599/2026", "Da Sra. Tabata Amaral", "PL 4309/2021"), 1, None)
      for p in (2345748, 2377756, 2335147)],
    ("2341099-75", "02 20:18:24", "Aprovado o Substitutivo ao Projeto de Lei Complementar nº 150, de 2022, adotado "
                                  "pelo relator, ressalvado o destaque. Sim: 396; Não: 41; Total: 437.", 1, (396, 41)),
    ("2341099-79", "02 20:33:53", "Mantido o texto. Sim: 289; Não: 128.", None, (289, 128)),
    ("2341099-81", "02 20:34:31", "Aprovada a Redação Final assinada pelo relator, Dep. Rodrigo Rollemberg (PSB/DF).", 1, None),
    ("2336566-74", "02 20:44:15", "Aprovada a Subemenda Substitutiva adotada pela relatora da Comissão de Saúde, "
                                  "ressalvado o destaque.", 1, None),
    ("2336566-77", "02 20:46:43", "Suprimido o texto.", None, None),
    ("2336566-79", "02 20:47:10", "Aprovada a Redação Final assinada pela relatora, Dep. Jandira Feghali (PCdoB-RJ).", 1, None),
    ("2661567-7", "02 21:05:02", _URG, 1, None),
    ("2628054-44", "02 21:05:25", "Aprovado o Substitutivo ao Projeto de Lei nº 2.632, de 2026, adotado pela "
                                  "relatora da Comissão de Defesa dos Direitos da Mulher.", 1, None),
    ("2628054-47", "02 21:06:34", "Aprovada a Redação Final assinada pela relatora, Dep. Greyce Elias (PL-MG).", 1, None),
    ("2661313-7", "02 21:07:04", "Aprovado o Requerimento de Urgência (Art. 155 do RICD).", 1, None),
    ("2655695-11", "02 21:11:54", _req_copia("4607/2026", "Da Sra. Soraya Santos", "PL 5756/2026"), 1, None),
    ("2633467-12", "02 21:22:25", "Aprovado o Requerimento de Urgência (Art. 155 do RICD).", 1, None),
    ("2642095-29", "02 21:39:53", "Aprovado o Projeto de Lei nº 4.909, de 2026.", 1, None),
    ("2642095-31", "02 21:40:46", "Aprovada a Emenda de Redação nº1.", 1, None),
    ("2642095-33", "02 21:41:20", "Aprovada a Redação Final assinada pela relatora, Dep. Amanda Gentil (PP-MA).", 1, None),
    ("2405324-63", "02 21:56:48", "Aprovado o Substitutivo ao Projeto de Lei nº 5.621, de 2023, adotado pela "
                                  "relatora da Comissão de Constituição e Justiça e de Cidadania.", 1, None),
    ("2405324-66", "02 21:57:26", "Aprovada a Redação Final assinada pela relatora, Dep. Denise Pessôa (PT/RS).", 1, None),
    # ---- 03/12
    ("2652979-7", "03 13:34:06", _URG, 1, None),
    ("2660334-7", "03 13:36:34", _URG, 1, None),
    ("2661809-7", "03 13:37:34", _URG, 1, None),
    ("2448532-39", "03 13:40:23", "Aprovado o Substitutivo ao Projeto de Lei nº 2.826, de 2024, da Comissão de "
                                  "Constituição e Justiça e de Cidadania.", 1, None),
    ("110593-119", "03 13:56:37", "Aprovada a Subemenda Substitutiva ao Projeto de Lei nº 8.841, de 2017, adotada "
                                  "pelo relator da Comissão de Constituição e Justiça e de Cidadania.", 1, None),
    ("110593-121", "03 13:57:44", "Aprovada a Redação Final assinada pela relator, Dep. Tião Medeiros (PP-PR).", 1, None),
    ("2562481-25", "03 13:58:20", _REJ, 0, None), ("2562481-27", "03 13:59:22", _REJ, 0, None),
    ("2562481-42", "03 16:20:13", "Rejeitado o Requerimento. Sim: 166; Não: 277; Abstenção: 2; Total: 445.", 0, (166, 277)),
    ("2562481-46", "03 16:59:51", "Aprovada a Subemenda Substitutiva ao Projeto de Lei nº 4.675, de 2025, adotada "
                                  "pelo relator, ressalvados os destaques. Sim: 311; Não: 160", 1, (311, 160)),
    *[(f"2562481-{n}", f"03 17:{m}", f"Rejeitada a Emenda de Plenário nº {e}.", 0, None)
      for n, m, e in ((50, "01:29", 21), (52, "04:46", 26), (55, "07:14", 29), (60, "11:31", 12), (63, "15:37", 24))],
    ("2562481-66", "03 17:18:40", "Mantido o texto.", None, None),
    ("2562481-68", "03 17:20:20", "Aprovada a Redação Final assinada pelo relator, Dep. Aliel Machado (PV-PR).", 1, None),
    ("2629121-19", "03 17:30:14", _REJ, 0, None), ("2629121-21", "03 17:31:42", _REJ, 0, None),
    ("2629121-26", "03 17:39:26", _REJ, 0, None),
    ("2629121-27", "03 17:45:04", "Aprovado o Projeto de Lei nº 2.653, de 2026.", 1, None),
    *[(f"2462635-{n}", f"03 17:{m}", _REJ, 0, None) for n, m in ((57, "46:49"), (59, "47:15"), (62, "53:01"), (65, "53:36"))],
    ("2462635-67", "03 17:57:54", "Aprovado o Substitutivo ao Projeto de Lei nº 3.965, de 2024, da Comissão de Educação.", 1, None),
    ("2462635-70", "03 17:58:20", "Aprovada a Redação Final assinada pela relatora, Dep. Dandara (PT-MG).", 1, None),
    # ---- 04/12
    ("2458742-123", "04 11:21:37", _REJ, 0, None), ("2458742-125", "04 11:21:52", _REJ, 0, None),
    ("2458742-128", "04 11:22:50", _REJ, 0, None),
    ("2458742-130", "04 11:55:48", "Aprovado, em primeiro turno, o Substitutivo à Proposta de Emenda à Constituição nº "
                                   "34, de 2024. Sim: 448; Não: 3; Total: 451.", 1, (448, 3)),
    ("2661740-5", "04 11:56:33", "Aprovado o Requerimento nº 4.611/2026, dos Senhores Líderes, que solicita a quebra "
                                 "de interstício para apreciação do segundo turno da PEC 34, de 2024.", 1, None),
    ("2458742-136", "04 11:57:40", "Aprovado o Requerimento nº 4.611/2026, dos Senhores Líderes, que solicita a quebra "
                                   "de interstício para apreciação do segundo turno da PEC 34, de 2024.", 1, None),
    ("2458742-137", "04 12:43:43", "Aprovada, em segundo turno, a Proposta de Emenda à Constituição nº 34, de 2024. "
                                   "Sim: 465; Não: 0; Total: 465.", 1, (465, 0)),
    ("2458742-139", "04 12:44:18", "Aprovada a Redação Final assinada pela relatora, Dep. Amanda Gentil (PP-MA).", 1, None),
]


def test_semana_real_32_proposicoes_sem_repeticao():
    """O Resumo de Plenário de 1 a 4/12 tem de dar o que a Câmara registrou: 32 proposições, 23 em 02/12, 8 em
    03/12 e 1 em 04/12 — com as cópias da urgência nos apensados, o REQ repetido na matéria e os registros
    provisórios (portal e tramitação) que ficaram ao lado dos oficiais."""
    from datetime import date as _date, datetime as _dt
    import collector
    import lote_pdf
    import metrics
    import proposicao_pdf
    import sintese_pdf
    from db import processos, votacoes, votacoes_simbolicas, votos
    A = 2036
    lv, lvotos, lprops = [], [], []
    for vid, quando, desc, aprov, placar in _SEMANA_VOT:
        dia, hora = quando.split(" ")
        lv.append({"id": vid, "dataHoraRegistro": f"{A}-12-{dia}T{hora}", "siglaOrgao": "PLEN", "descricao": desc,
                   "aprovacao": "" if aprov is None else str(aprov),
                   "votosSim": str(placar[0]) if placar else "0", "votosNao": str(placar[1]) if placar else "0"})
        pid = int(vid.split("-")[0])
        sg, n, a = _SEMANA_PROC[pid]
        lprops.append({"idVotacao": vid, "proposicao_id": str(pid), "proposicao_siglaTipo": sg,
                       "proposicao_numero": str(n), "proposicao_ano": str(a)})
        if placar:
            lvotos.append({"idVotacao": vid, "deputado_id": "1", "deputado_nome": "A", "voto": "Sim",
                           "deputado_siglaPartido": "PL", "deputado_siglaUf": "DF"})
    try:
        with engine.begin() as c:
            c.execute(processos.insert(), [{"id": pid, "sigla": sg, "numero": str(n), "ano": a,
                                            "identificacao": f"{sg} {n}/{a}", "ementa": f"Ementa de {sg} {n}/{a}"}
                                           for pid, (sg, n, a) in _SEMANA_PROC.items()
                                           if not c.execute(text(f"SELECT 1 FROM processos WHERE id = {pid}")).first()])
            collector.gravar_votacoes_ano(c, A, lv, lvotos, [], lprops, [], parcial=True)
            # provisórias que ficaram ao lado das oficiais: placar do portal lido antes de fechar e urgência
            # pela tramitação na matéria principal
            c.execute(votacoes.insert(), [
                {"id": "PT-9001-2", "ano": A, "data": _dt(A, 12, 4, 12, 0), "proposicao_id": 2458742,
                 "sigla_materia": "PEC", "numero_materia": 34, "ano_materia": 2024, "qtd_sim": 409, "qtd_nao": 0,
                 "descricao_votacao": "Aprovado: PROPOSTA DE EMENDA À CONSTITUIÇÃO - 2º TURNO (painel do Plenário)"},
                {"id": "PT-9001-3", "ano": A, "data": _dt(A, 12, 4, 12, 1), "proposicao_id": 2458742,
                 "sigla_materia": "PEC", "numero_materia": 34, "ano_materia": 2024, "qtd_sim": 395, "qtd_nao": 2,
                 "descricao_votacao": "Aprovado: SUBSTITUTIVO OFERECIDO PELA COMISSÃO ESPECIAL - 1º TURNO "
                                      "(painel do Plenário)"}])
            c.execute(votos.insert(), [{"votacao_id": "PT-9001-2", "codigo_deputado": 1, "nome": "A", "voto": "SIM"},
                                       {"votacao_id": "PT-9001-3", "codigo_deputado": 1, "nome": "A", "voto": "SIM"}])
            c.execute(votacoes_simbolicas.insert(), [
                {"id": f"TRAM-{pid}-3612031100", "ano": A, "data": _dt(A, 12, 3, 11, 0), "proposicao_id": pid,
                 "sigla_materia": sg, "numero_materia": n, "ano_materia": a, "aprovacao": True,
                 "descricao_votacao": f"{_URG[:-1]} ({req})"}
                for pid, sg, n, a, req in ((2660024, "PLP", 321, 2026, "REQ 4612/2026"),)])
        f = metrics.Filtros(_date(A, 12, 1), _date(A, 12, 4), opostas=False)
        ds = []
        for pid, vid in lote_pdf.materias(f):
            d = proposicao_pdf.dados(pid, vid, inicio=f.inicio, fim=f.fim, buscar=False)
            if d and d["votacoes"]:
                ds.append(d)
        ds = lote_pdf.sem_repeticoes(ds)
        idents = sorted(d["ident"] for d in ds)
        assert len(ds) == 32, idents
        assert dict(sintese_pdf.por_dia(ds)) == {_date(A, 12, 2): 23, _date(A, 12, 3): 8, _date(A, 12, 4): 1}
        # cada votação oficial aparece uma vez só
        ids = [x["votacao"]["id"] for d in ds for x in d["votacoes"]]
        assert len(ids) == len(set(ids))
        assert not [i for i in ids if i.startswith(("PT-", "TRAM-"))]          # provisórias com oficial saíram
        pec = next(d for d in ds if d["ident"].startswith("PEC 34"))
        nominais = sorted((x["contagem"]["SIM"], x["contagem"]["NÃO"]) for x in pec["votacoes"] if not x.get("simbolica"))
        assert len(nominais) == 2
        assert "PLP 321/2026" not in idents and "REQ 4611/2026" not in idents and "REQ 3538/2025" not in idents
        b = sintese_pdf.balanco(ds)
        assert b["apr_nominal"] == 4               # PEC 34, PL 4675, PLP 150, PL 3402
        assert b["nominais_acessorias"] == 4       # REQ 4599, REQ 4531, adiamento do PL 4675, destaque do PLP 150
    finally:
        with engine.begin() as c:
            c.execute(text(f"DELETE FROM votos WHERE votacao_id IN (SELECT id FROM votacoes WHERE ano = {A})"))
            c.execute(text(f"DELETE FROM votacoes WHERE ano = {A}"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE ano = {A}"))


def test_meu_pdf_proposicoes_por_situacao():
    """Notificações do Meu Parlamentar: imprimir em PDF as proposições do parlamentar numa situação
    ("Pronta para Pauta") ou em todas, agrupadas; com ou sem coautorias; só as em tramitação."""
    import io as _io
    from pypdf import PdfReader
    import meu
    from db import autorias, processos
    from sqlalchemy import insert as ins
    linhas = [(7800001, "PL 10/2026", "Pronta para Pauta", True, True, "2026-11-01"),
              (7800002, "PL 11/2026", "Pronta para Pauta", False, True, "2026-10-01"),
              (7800003, "PL 12/2026", "Aguardando Parecer", True, True, "2026-09-01"),
              (7800004, "PL 13/2026", "Pronta para Pauta", True, False, "2026-08-01"),   # arquivada: fora
              (7800005, "REQ 50/2026", "Pronta para Pauta", True, True, "2026-11-20")]
    try:
        with engine.begin() as c:
            for pid, ident, sit, princ, tram, ds in linhas:
                c.execute(ins(processos).values(id=pid, identificacao=ident, sigla=ident.split()[0], situacao=sit,
                                                tramitando=tram, data_situacao=ds, ementa=f"Ementa do {ident}",
                                                regime="Ordinário (Art. 151, III, RICD)", orgao="PLEN"))
                c.execute(ins(autorias).values(processo_id=pid, codigo_deputado=101, principal=princ))
        assert ("Pronta para Pauta", 3) in meu.situacoes_do_parlamentar(101)
        assert sorted(r["identificacao"] for r in meu.proposicoes_situacao(101, "Pronta para Pauta", False)) == \
            ["PL 10/2026", "REQ 50/2026"]
        cli = _cliente()
        r = cli.get("/meu/101/situacao.pdf?situacao=Pronta+para+Pauta&coautoria=1&coautoria=0")
        assert r.status_code == 200 and r.data[:4] == b"%PDF"
        txt = "".join(p.extract_text() for p in PdfReader(_io.BytesIO(r.data)).pages)
        assert "PL 10/2026" in txt and "PL 11/2026" in txt and "PL 12/2026" not in txt and "PL 13/2026" not in txt
        assert "REQ 50/2026" in txt
        assert txt.index("PL 11/2026") < txt.index("PL 10/2026")        # parada há mais tempo primeiro
        r = cli.get("/meu/101/situacao.pdf?coautoria=0")                 # todas, só autoria
        txt = "".join(p.extract_text() for p in PdfReader(_io.BytesIO(r.data)).pages)
        assert "Aguardando Parecer" in txt and "PL 12/2026" in txt and "PL 11/2026" not in txt
        html = cli.get("/meu/101?secao=notificacoes").get_data(as_text=True)
        assert "Imprimir proposições por situação" in html and "Pronta para Pauta (3)" in html
        assert "PL — Projeto de Lei (3)" in html and "REQ — Requerimento (1)" in html
        r = cli.get("/meu/101/situacao.pdf?tipo=REQ&coautoria=1")                       # filtro por tipo
        txt = "".join(p.extract_text() for p in PdfReader(_io.BytesIO(r.data)).pages)
        assert "REQ 50/2026" in txt and "PL 10/2026" not in txt
        assert sorted(r["identificacao"] for r in meu.proposicoes_situacao(101, "Pronta para Pauta", True, "pl")) == \
            ["PL 10/2026", "PL 11/2026"]
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM autorias WHERE processo_id BETWEEN 7800001 AND 7800005"))
            c.execute(text("DELETE FROM processos WHERE id BETWEEN 7800001 AND 7800005"))


def test_portal_urgencia_nominal_sem_repetir_na_tramitacao():
    """08/12/2026: urgência do PL 6155/2026 (REQ 4638/2026) votada nominalmente (Sim 318 × Não 153). O painel do
    portal lista "REQ Nº 4638/2026 - URGÊNCIA PARA APRECIAÇÃO DO PL Nº 6.155/2026 (Nominal)"; a tramitação do PL
    repete três vezes "Aprovado o requerimento nº 4638/2026, dos Srs. ...". Deve sobrar uma votação só, nominal,
    ligada ao PL, com o placar do painel."""
    import json as _json
    from datetime import date as _date
    import portal_votacoes as pv
    import simbolicas_provisorias as sp
    from db import agenda, plenario_pautas
    dia, pid = _date(2026, 12, 8), 2662639
    sessao = _PORTAL_SESSAO.replace("85631", "85671").replace("03/12/2026", "08/12/2026").replace(
        '<option value="14051">PL   Nº 4675/2025 - DTQ 9 - PL - EMENDA DE PLENÁRIO Nº 26 (Simbólica)</option>\n'
        '<option value="14049" selected="selected">PL   Nº 4675/2025 - REQUERIMENTO DE ADIAMENTO DA VOTAÇÃO (Nominal)</option>\n'
        '<option value="14048">PL   Nº 4675/2025 - REQUERIMENTO DE RETIRADA DE PAUTA (Simbólica)</option>',
        '<option value="14059">REQ  Nº 4638/2026 - URGÊNCIA PARA APRECIAÇÃO DO PL Nº 6.155/2026 (Nominal)</option>')
    corpo = (_PORTAL_VOTACAO.replace('class="sim"><span class="label">Sim</span><span class="qtd">1',
                                     'class="sim"><span class="label">Sim</span><span class="qtd">318')
             .replace('class="nao"><span class="label">Não</span><span class="qtd">2',
                      'class="nao"><span class="label">Não</span><span class="qtd">153')
             .replace('class="abstencao"><span class="label">Abstenção</span><span class="qtd">0',
                      'class="abstencao"><span class="label">Abstenção</span><span class="qtd">4'))
    votacao = sessao.replace("{corpo}", corpo)
    sessao = sessao.replace("{corpo}", "")

    def baixar(reuniao, item=None):
        return "" if reuniao != 85671 else (votacao if item == 14059 else sessao)
    desp = ("Aprovado o requerimento nº 4638/2026, Dos Srs. Paulo Pimenta e Rodrigo Gambale, que solicitam "
            "urgência para apreciação do PL 6155/2026, nos termos do art. 155 do RICD.")
    trams = {pid: [{"dataHora": f"2026-12-08T{h}", "sequencia": s, "siglaOrgao": "PLEN", "despacho": desp}
                   for s, h in ((10, "13:55"), (12, "19:42"), (14, "19:46"))]}
    with engine.begin() as c:
        c.execute(agenda.insert().values(origem="camara", chave="E85671", data="2026-12-08", hora="13:55",
                                         titulo="Sessão", colegiado="PLEN"))
        c.execute(plenario_pautas.insert().values(evento_id=85671, data="2026-12-08", titulo="Sessão", itens=_json.dumps(
            [{"id_principal": str(pid), "projeto": "PL 6155/2026", "ementa": "CIDE-Digital."}])))
    pv.ATIVO = True
    try:
        assert pv.atualizar(dia, dia, baixar_=baixar, buscar=lambda *a: []) == 1
        vt = _q("SELECT id, qtd_sim, qtd_nao, qtd_abstencao, proposicao_id, descricao_votacao FROM votacoes "
                "WHERE id LIKE 'PT-%'")
        assert len(vt) == 1 and tuple(vt[0][1:5]) == (318, 153, 4, pid)
        assert "Urgência para apreciação do PL nº 6.155/2026 (REQ 4638/2026)" in vt[0][5]
        det = metrics.detalhe_votacao(vt[0][0])
        assert (det["contagem"]["SIM"], det["contagem"]["NÃO"]) == (318, 153)   # não a contagem dos 4 nomes achados
        sp.atualizar(dia, dia, ler=lambda p, i, f: trams.get(p, []), baixar_ws=None, listar_reqs=lambda i, f: [])
        assert not _q(f"SELECT id FROM votacoes_simbolicas WHERE proposicao_id = {pid}")   # nem simbólica repetida
        # sem a nominal do portal, a tramitação repetida vira uma provisória só, com o texto inteiro
        with engine.begin() as c:
            c.execute(text("DELETE FROM votos WHERE votacao_id LIKE 'PT-%'"))
            c.execute(text("DELETE FROM votacoes WHERE id LIKE 'PT-%'"))
        sp.atualizar(dia, dia, ler=lambda p, i, f: trams.get(p, []), baixar_ws=None, listar_reqs=lambda i, f: [])
        r = _q(f"SELECT descricao_votacao FROM votacoes_simbolicas WHERE proposicao_id = {pid}")
        assert len(r) == 1 and "Paulo Pimenta e Rodrigo Gambale" in r[0][0]
    finally:
        pv.ATIVO = False
        with engine.begin() as c:
            c.execute(text("DELETE FROM agenda WHERE chave = 'E85671'"))
            c.execute(text("DELETE FROM plenario_pautas WHERE evento_id = 85671"))
            c.execute(text("DELETE FROM votos WHERE votacao_id LIKE 'PT-%'"))
            c.execute(text("DELETE FROM votacoes WHERE id LIKE 'PT-%'"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))


def test_simbolicas_que_repetem_a_urgencia_nominal_saem():
    """08/12/2026: a Câmara publicou a urgência do PL 6155/2026 nominal (2662802-8, Sim 318 × Não 153) e também
    "2662639-11"/"2662639-13", o despacho "Aprovado o requerimento nº 4638/2026..." sem votos. Fica só a nominal;
    uma simbólica de outro requerimento (retirada de pauta) no mesmo dia continua."""
    from datetime import datetime as _dt
    import collector
    import simbolicas_provisorias as sp
    pid = 2662639
    desp = "Aprovado o requerimento nº 4638/2026, Dos Srs. Paulo Pimenta e Rodrigo Gambale, que solicita urgência"
    vts = [{"id": "2662802-8", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:42:28", "aprovacao": "1",
            "votosSim": "318", "votosNao": "153", "votosOutros": "4",
            "descricao": "Aprovado o Requerimento de Urgência (Art. 155 do RICD). Sim: 318; Não: 153; Abstenção: 4"},
           {"id": f"{pid}-11", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:42:51", "aprovacao": "1",
            "descricao": desp},
           {"id": f"{pid}-13", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:46:52", "aprovacao": "1",
            "descricao": desp},
           {"id": f"{pid}-15", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T20:10:00", "aprovacao": "0",
            "descricao": "Rejeitado o Requerimento de retirada de pauta."}]
    votos_ = [{"idVotacao": "2662802-8", "voto": "Sim", "deputado_id": "101", "deputado_nome": "Ana",
               "deputado_siglaPartido": "PL", "deputado_siglaUf": "SP"}]
    props = [{"idVotacao": "2662802-8", "proposicao_id": str(pid), "proposicao_titulo": "PL 6155/2026",
              "proposicao_ementa": "CIDE-Digital."}]
    try:
        with engine.begin() as c:
            collector.gravar_votacoes_ano(c, 2026, vts, votos_, [], props, parcial=True)
        assert {r[0] for r in _q(f"SELECT id FROM votacoes_simbolicas WHERE id LIKE '{pid}-%'")} == {f"{pid}-15"}
        assert _q("SELECT qtd_sim FROM votacoes WHERE id = '2662802-8'")[0][0] == 318
        # a provisória da tramitação (mesmo texto, hora da abertura da sessão) também não volta
        with engine.begin() as c:
            c.execute(text("INSERT INTO votacoes_simbolicas (id, ano, data, proposicao_id, descricao_votacao, aprovacao) "
                           f"VALUES ('TRAM-{pid}-x', 2026, '2026-12-08 13:55:00', {pid}, :d, 1)"), {"d": desp})
            assert sp.remover_ecos(c, _dt(2026, 12, 8), _dt(2026, 12, 9)) == 1
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM votos WHERE votacao_id = '2662802-8'"))
            c.execute(text("DELETE FROM votacoes WHERE id = '2662802-8'"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))



def test_provisoria_guardada_sai_quando_a_oficial_simbolica_chega():
    """REQ 4527/2026 (08/12/2026): provisória da tramitação às 13:55 guardada numa atualização em que a lista
    de requerimentos falhou; a oficial 2659341-7 saiu às 19:54. Fica só a oficial."""
    from datetime import date as _date
    import simbolicas_provisorias as sp
    pid, dia = 2659341, _date(2026, 12, 8)

    def falha(i, f):
        raise RuntimeError("API fora")
    try:
        with engine.begin() as c:
            c.execute(text("INSERT INTO votacoes_simbolicas (id, ano, data, proposicao_id, descricao_votacao, aprovacao) "
                           "VALUES (:i, 2026, :d, :p, :t, 1)"),
                      [{"i": f"TRAM-{pid}-R59341-12080", "d": "2026-12-08 13:55:00", "p": pid,
                        "t": "Aprovado o Requerimento de Urgência (Art. 155 do RICD)"},
                       {"i": f"TRAM-{pid}-R59341-12081", "d": "2026-12-08 13:55:00", "p": pid,
                        "t": "Rejeitado o Requerimento — Requerimento do Dep. X, que solicita a retirada de pauta"},
                       {"i": f"{pid}-7", "d": "2026-12-08 19:54:29", "p": pid,
                        "t": "Aprovado o Requerimento de Urgência (Art. 155 do RICD)."}])
        sp.atualizar(dia, dia, ler=lambda p, i, f: [], baixar_ws=None, listar_reqs=falha)
        assert sorted(r[0] for r in _q(f"SELECT id FROM votacoes_simbolicas WHERE proposicao_id = {pid}")) == \
            [f"{pid}-7", f"TRAM-{pid}-R59341-12081"]   # a de outro requerimento fica
        with engine.begin() as c:   # e também sem falha nenhuma, só pela limpeza depois de gravar
            c.execute(text("INSERT INTO votacoes_simbolicas (id, ano, data, proposicao_id, descricao_votacao, aprovacao) "
                           f"VALUES ('TRAM-{pid}-R59341-12082', 2026, '2026-12-08 13:55:00', {pid}, "
                           "'Aprovado, por unanimidade, o Requerimento de Urgência (Art. 155 do RICD)', 1)"))
            from datetime import datetime as _dt
            assert sp.remover_ecos(c, _dt(2026, 12, 8), _dt(2026, 12, 9)) == 1
    finally:
        with engine.begin() as c:
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))


def test_consolidacao_sem_proposicao_mantem_materia_da_nominal(monkeypatch):
    """09/12/2026: a consolidação pelo arquivo anual trouxe a nominal 2662802-8 (urgência do PL 6155/2026) sem
    linha em votacoesProposicoes — virou "Votação 2662802-8" e a simbólica 2662639-11 (mesmo REQ 4638/2026)
    ficou como outra votação. A matéria já gravada fica, e a simbólica que repete a nominal sai."""
    import collector
    pid = 2662639
    desp = "Aprovado o requerimento nº 4638/2026, Dos Srs. Paulo Pimenta e Rodrigo Gambale, que solicita urgência"
    nom = {"id": "2662802-8", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:42:28", "aprovacao": "1",
           "votosSim": "318", "votosNao": "153", "votosOutros": "4",
           "descricao": "Aprovado o Requerimento de Urgência (Art. 155 do RICD). Sim: 318; Não: 153; Abstenção: 4"}
    simb = [{"id": f"{pid}-11", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:42:51", "aprovacao": "1",
             "descricao": desp},
            {"id": f"{pid}-13", "siglaOrgao": "PLEN", "dataHoraRegistro": "2026-12-08T19:46:52", "aprovacao": "1",
             "descricao": desp}]
    votos_ = [{"idVotacao": "2662802-8", "voto": "Sim", "deputado_id": "101", "deputado_nome": "Ana",
               "deputado_siglaPartido": "PL", "deputado_siglaUf": "SP"}]
    props = [{"idVotacao": "2662802-8", "proposicao_id": str(pid), "proposicao_titulo": "PL 6155/2026",
              "proposicao_ementa": "CIDE-Digital."}]
    try:
        with engine.begin() as c:   # ao vivo, pela API: com a matéria
            collector.gravar_votacoes_ano(c, 2026, [nom], votos_, [], props, parcial=True)
        with engine.begin() as c:   # consolidação: votação e votos, sem proposição; simbólicas do mesmo REQ
            collector.gravar_votacoes_ano(c, 2026, [nom] + simb, votos_, [], [], parcial=True)
        assert _q("SELECT sigla_materia, numero_materia, proposicao_id FROM votacoes WHERE id = '2662802-8'")[0] == \
            ("PL", 6155, pid)
        assert _q(f"SELECT id FROM votacoes_simbolicas WHERE id LIKE '{pid}-%'") == []
    finally:
        with engine.begin() as c:
            c.execute(text("DELETE FROM votos WHERE votacao_id = '2662802-8'"))
            c.execute(text("DELETE FROM votacoes WHERE id = '2662802-8'"))
            c.execute(text(f"DELETE FROM votacoes_simbolicas WHERE proposicao_id = {pid}"))

    # banco sem a matéria: a consolidação busca na API as votações recentes sem proposição no arquivo
    def api(caminho):
        assert caminho == "/votacoes/2662802-8"
        return {"dados": {"proposicoesAfetadas": [{"id": pid, "siglaTipo": "PL", "numero": 6155, "ano": 2026,
                                                   "ementa": "CIDE-Digital."}],
                          "objetosPossiveis": [{"id": 2662802, "siglaTipo": "REQ", "numero": 4638, "ano": 2026,
                                                "ementa": "Requer urgência."}]}}
    monkeypatch.setattr(collector, "get_json", api)
    linhas = {"votacoes": [nom], "votacoesProposicoes": [], "votacoesObjetos": []}
    assert collector._props_faltantes_api(linhas) == 1
    assert {r["proposicao_titulo"] for r in linhas["votacoesProposicoes"]} == {"PL 6155/2026", "REQ 4638/2026"}
