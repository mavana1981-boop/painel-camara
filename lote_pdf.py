"""PDF das matérias que aparecem nos filtros da aba Votações (completo ou sintético), num arquivo só.

Cada matéria entra com as votações do período escolhido (nominais e simbólicas), uma abaixo da outra
(sem página própria, para economizar papel), com marcador no sumário lateral do leitor de PDF.

Sem limite fixo de matérias: entram todas as dos filtros. Só se a montagem passar de PRAZO_TOTAL segundos
(período enorme) o arquivo para ali e avisa quantas ficaram de fora — o pedido precisa caber no tempo do servidor.

A mesma votação não aparece duas vezes (ver `sem_repeticoes`).
"""
import os
import re
import time

import metrics
import proposicao_pdf
import sintese_pdf
from db import engine, sem_acento

LIMITE = int(os.environ.get("PDF_LOTE_LIMITE", "0") or 0)   # 0 = sem limite de matérias por arquivo
# segundos gastos, no total, buscando nº/autoria dos destaques no serviço antigo da Câmara. 0 = não busca: no
# lote vale o que já está guardado (a tela de cada votação busca e guarda). Em 04/12/2026 o serviço respondia
# 404 para quase tudo e cada relatório perdia 30 s nisso.
PRAZO_BUSCA = int(os.environ.get("PDF_LOTE_PRAZO_BUSCA", "0"))
PRAZO_TOTAL = int(os.environ.get("PDF_LOTE_PRAZO", "200"))  # segundos montando as matérias (timeout do gunicorn: 300)


def _busca_sql(busca, p):
    if not busca:
        return ""
    partes = []
    for i, t in enumerate(busca.replace("/", " ").split()):
        k = f"b{i}"
        p[k] = f"%{t.lower()}%"
        partes.append(f"(LOWER(COALESCE(vt.descricao_materia,'')) LIKE :{k} "
                      f"OR LOWER(COALESCE(vt.descricao_votacao,'')) LIKE :{k} "
                      f"OR LOWER(COALESCE(vt.sigla_materia,'')) LIKE :{k} "
                      f"OR CAST(vt.numero_materia AS VARCHAR(12)) LIKE :{k} "
                      f"OR CAST(vt.ano_materia AS VARCHAR(6)) LIKE :{k})")
    return " AND " + " AND ".join(partes)


def simbolicas(f, busca=""):
    """Votações simbólicas do Plenário que batem com os filtros (mesmos critérios da lista de votações)."""
    base = metrics.Filtros(f.inicio, f.fim, "", "", f.sigla, opostas=False)
    where, p = base.where_votacoes()
    sql = metrics.text(f"""SELECT vt.id, vt.data, vt.sigla_materia, vt.numero_materia, vt.ano_materia,
                                  vt.proposicao_id
                           FROM votacoes_simbolicas vt WHERE {where}{_busca_sql(busca, p)}
                           ORDER BY vt.data DESC LIMIT 2000""")
    with engine.connect() as c:
        return [dict(r) for r in c.execute(sql, p).mappings()]


def materias(f, busca=""):
    """[(pid, vid)] das matérias com votação nos filtros, da votação mais recente para a mais antiga."""
    vots = metrics.lista_votacoes(f, busca, limite=2000) + simbolicas(f, busca)
    vots.sort(key=lambda v: str(v.get("data") or ""), reverse=True)
    vistos, saida = set(), []
    for v in vots:
        k = metrics.chave_proposicao(v)
        if k in vistos or k[0] == "v":
            continue
        vistos.add(k)
        saida.append((v.get("proposicao_id"), v["id"]))
    return saida


# ---------------- sem repetições ----------------
# A mesma votação chega ao relatório por mais de um caminho:
# - a Câmara grava a urgência de "PL X e seus apensados" uma vez em cada apensado (REQ 3538/2025 em 25 PLs);
# - a decisão de um requerimento achada na tramitação entra no próprio REQ e na matéria principal
#   ("... (REQ 4437/2026)" no PL 4754/2024 e o mesmo texto no REQ 4437/2026);
# - a provisória da tramitação continua ao lado da oficial já publicada, às vezes em dobro
#   ("Aprovado o requerimento nº 4607/2026, Da Sra" às 13:55, duas vezes, e a oficial às 21:11).

_SUFIXO_REQ = re.compile(r"\s*\(\s*(req\s*n?o?\s*[\d.]+\s*/\s*\d{4})\s*\)\s*$")
_ESPECIFICO = re.compile(r"\d[\d.]*\s*/\s*\d{4}|\bn[o]\s*\d")   # cita nº de requerimento/matéria


def _txt(s):
    s = " ".join(sem_acento(s or "").lower().replace("nº", "no").replace("n°", "no").split())
    return s.rstrip(" .;")


def _req(ident):
    m = re.match(r"\s*REQ\s+([\d.]+)\s*/\s*(\d{4})", ident or "", re.I)
    return f"req{m.group(1).replace('.', '')}/{m.group(2)}" if m else None


def _assinatura(x, d):
    """(texto do resultado sem o sufixo "(REQ n/aaaa)", requerimento votado ou None)."""
    t = _txt(x["votacao"].get("descricao_votacao"))
    m = _SUFIXO_REQ.search(t)
    req = None
    if m:
        req = re.sub(r"[\s.]|no", "", m.group(1))
        t = t[:m.start()].rstrip(" .;")
    return t, req or _req(d.get("ident"))


def _minuto(v):
    q = proposicao_pdf._quando(v.get("data"))
    return q.replace(second=0, microsecond=0) if q else None


def _provisoria(v):
    return str(v.get("id") or "").startswith("TRAM-")


def _chave(x, d):
    """Identidade da votação entre matérias diferentes, ou None quando o texto é genérico demais
    ("Rejeitado o Requerimento.") para afirmar que é a mesma."""
    v = x["votacao"]
    t, req = _assinatura(x, d)
    if not t or not (req or _ESPECIFICO.search(t)):
        return None
    c = x.get("contagem") or {}
    placar = None if x.get("simbolica") else (c.get("SIM"), c.get("NÃO"))
    return (_minuto(v), bool(x.get("simbolica")), placar, t, req)


def _eh_req(d):
    return bool(_req(d.get("ident")))


def sem_repeticoes(ds):
    """Tira do lote as votações repetidas. Fica a ocorrência da matéria principal (não-REQ, a primeira da
    lista); nas outras ela sai e a que ficou anota "também registrada em". Matéria que fica sem nenhuma
    votação sai do arquivo. Devolve a nova lista."""
    # 1) dentro da matéria: provisória que repete uma oficial do mesmo dia, ou outra provisória igual
    for d in ds:
        oficiais = [(_quando_dia(x), _assinatura(x, d)[0]) for x in d["votacoes"] if not _provisoria(x["votacao"])]
        fica, vistas = [], set()
        for x in d["votacoes"]:
            if _provisoria(x["votacao"]):
                dia, t = _quando_dia(x), _assinatura(x, d)[0]
                if len(t) >= 20 and any(o_dia == dia and (o.startswith(t) or t.startswith(o)) and len(o) >= 20
                                        for o_dia, o in oficiais):
                    continue
                k = (_minuto(x["votacao"]), t)
                if k in vistas:
                    continue
                vistas.add(k)
            fica.append(x)
        d["votacoes"] = fica

    # 1b) nominal provisória (painel do portal "PT-", SitCamaraWS "WS-", tramitação "TRAM-N") quando a oficial
    #     nominal do mesmo dia e da mesma etapa já saiu: o placar do portal pode ter sido lido antes de a
    #     votação fechar (PEC 34/2024 em 04/12/2026: 409 e 395 no portal, 465 e 448 na oficial)
    for d in ds:
        ofi = {(_quando_dia(x), x["votacao"].get("tipo_etapa")) for x in d["votacoes"]
               if not x.get("simbolica") and not _prov_nominal(x["votacao"])}
        d["votacoes"] = [x for x in d["votacoes"] if not (
            not x.get("simbolica") and _prov_nominal(x["votacao"])
            and (_quando_dia(x), x["votacao"].get("tipo_etapa")) in ofi)]

    # 2) entre matérias: a mesma votação (mesmo id, ou mesmo minuto + resultado + requerimento)
    ordem = sorted(range(len(ds)), key=lambda i: (_eh_req(ds[i]), i))    # matéria principal antes do REQ
    dona = {}
    for i in ordem:
        d = ds[i]
        fica = []
        for x in d["votacoes"]:
            ks = [("id", x["votacao"].get("id"))]
            k = _chave(x, d)
            if k:
                ks.append(k)
            achou = next((dona[k] for k in ks if k in dona), None)
            if achou is not None:
                tamb = achou["votacao"].setdefault("tambem_em", [])
                if d["ident"] not in tamb:
                    tamb.append(d["ident"])
                continue
            for k in ks:
                dona[k] = x
            fica.append(x)
        d["votacoes"] = fica
    # 3) urgência votada no próprio REQ (às vezes nominal: REQ 4599/2026, 397 × 28) e repetida pela Câmara nos
    #    apensados como "Aprovado o requerimento nº 4599/2026..." (PL 2509/2022, PL 71/2023, PL 3889/2023)
    reqs = {}
    for d in ds:
        r = _req(d.get("ident"))
        if r and d["votacoes"]:
            reqs[r] = d
    if reqs:
        for d in ds:
            if _req(d.get("ident")):
                continue
            fica = []
            for x in d["votacoes"]:
                m = _CITA_REQ.search(_txt(x["votacao"].get("descricao_votacao")))
                num, ano = ((m.group(1) or m.group(3)), (m.group(2) or m.group(4))) if m else (None, None)
                alvo = reqs.get(f"req{num.replace('.', '')}/{ano}") if m else None
                if alvo and any(_quando_dia(y) == _quando_dia(x) for y in alvo["votacoes"]):
                    v0 = alvo["votacoes"][0]["votacao"]
                    tamb = v0.setdefault("tambem_em", [])
                    for ident in [d["ident"], *(x["votacao"].get("tambem_em") or [])]:
                        if ident not in tamb:
                            tamb.append(ident)
                    continue
                fica.append(x)
            d["votacoes"] = fica
    return [d for d in ds if d["votacoes"]]


_CITA_REQ = re.compile(r"requerimento\s+n[o.]*\s*([\d.]+)\s*/\s*(\d{4})|\(\s*req\s+n?o?\s*([\d.]+)\s*/\s*(\d{4})\s*\)")


def _prov_nominal(v):
    i = str(v.get("id") or "")
    return i.startswith(("PT-", "WS-", "TRAM-N"))


def provisorias(ds):
    """Quantas votações do lote ainda são provisórias (portal "PT-", SitCamaraWS "WS-", tramitação "TRAM-")."""
    return sum(1 for d in ds for x in d["votacoes"]
               if str(x["votacao"].get("id") or "").startswith(("PT-", "WS-", "TRAM-")))


def _quando_dia(x):
    q = proposicao_pdf._quando(x["votacao"].get("data"))
    return q.date() if q else None


def gerar(f, busca="", modo="completo"):
    """(pdf, total de matérias encontradas, matérias no arquivo)."""
    lista = materias(f, busca)
    t0, ds, lidas = time.monotonic(), [], 0
    for pid, vid in (lista[:LIMITE] if LIMITE else lista):
        if time.monotonic() - t0 > PRAZO_TOTAL:
            break
        lidas += 1
        d = proposicao_pdf.dados(pid, vid, inicio=f.inicio, fim=f.fim, buscar=time.monotonic() - t0 < PRAZO_BUSCA)
        if d and d["votacoes"]:
            ds.append(d)
    ds = sem_repeticoes(ds)
    if not ds:
        return None, len(lista), 0
    avisos = []
    if lidas < len(lista):
        avisos.append(f"Este arquivo traz as {lidas} matérias com votação mais recente, de {len(lista)} encontradas "
                      f"nos filtros (o período é grande demais para um arquivo só). Para imprimir as demais, diminua "
                      f"o período ou escolha um tipo de matéria.")
    prov = provisorias(ds)
    if prov:
        total = sum(len(d["votacoes"]) for d in ds)
        avisos.append(f"Atenção: {prov} das {total} votações deste arquivo ainda são registros provisórios (painel do "
                      f"Plenário ou tramitação), porque a Câmara ainda não as publicou nos Dados Abertos. Até lá, "
                      f"placares e o número de matérias podem mudar de uma geração para outra.")
    aviso = " ".join(avisos) or None
    # uma matéria abaixo da outra (sem página própria para cada uma)
    if modo == "sintetico":
        return sintese_pdf.gerar_varios(ds, aviso=aviso, inicio=f.inicio, fim=f.fim), len(lista), len(ds)
    ini, fim = f.inicio, f.fim
    if not (ini or fim):
        datas = [proposicao_pdf._quando(x["votacao"].get("data")) for d in ds for x in d["votacoes"]]
        datas = [x.date() for x in datas if x]
        ini, fim = (min(datas), max(datas)) if datas else (None, None)
    periodo = sintese_pdf.intervalo_extenso(ini, fim)
    return proposicao_pdf.gerar_varios(ds, titulo="Resumo de Plenário", sub=periodo.lower(),
                                       aviso=aviso), len(lista), len(ds)
