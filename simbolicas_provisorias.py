"""Votações simbólicas provisórias, achadas na tramitação das matérias da pauta.

A Câmara costuma demorar a publicar as votações simbólicas no endpoint /votacoes dos Dados Abertos, mas a Mesa
registra o resultado ("Aprovado o Projeto...", "Rejeitada a Emenda...") na tramitação da proposição bem antes.
Na atualização ao vivo de Votações, o painel lê a tramitação (órgão PLEN) das matérias das pautas do período
vindas do Minha Pauta e grava cada decisão como uma votação simbólica provisória (id "TRAM-...").

- Votação nominal (despacho com placar "Sim: X; Não: Y") também entra, como nominal provisória (id "TRAM-N..."),
  com o placar da tramitação: a API /votacoes às vezes leva horas para publicar a nominal com os votos.
- Nominal provisória com voto a voto: o serviço antigo da Câmara (SitCamaraWS, ObterVotacaoProposicao) publica
  votos e orientações logo depois da votação. Achando lá a mesma votação (dia + placar), ela é gravada como
  nominal completa em `votacoes` (id "WS-..."), igual às da API; sem ela, fica a "TRAM-N..." só com o placar.
  As "WS-" do período também são refeitas a cada atualização e somem quando a votação oficial sai.
- Uma decisão que já tem votação oficial da mesma matéria com resultado parecido não vira provisória.
- As provisórias do período são refeitas a cada atualização: quando a votação oficial sai, a provisória some.
- A coleta diária substitui todas as simbólicas do ano e também as apaga.
- Matérias: as das pautas do Minha Pauta e, além delas, os requerimentos de Plenário do período (urgência,
  retirada de pauta, adiamento, preferência...), achados na lista de proposições com tramitação no período. A
  decisão do requerimento ("Aprovado, por unanimidade, o Requerimento de Urgência") fica ligada à matéria
  principal citada na ementa ("urgência para o PL 5875/2013"), igual às votações oficiais, e a tramitação dessa
  matéria também é lida (pega o mérito votado no mesmo dia, mesmo fora da pauta).
- Extrapauta sem requerimento no período e fora do Minha Pauta continua sem cobertura.
"""
import json
import logging
import os
import re
from datetime import date, datetime, timedelta

from sqlalchemy import delete, or_, select

import xml.etree.ElementTree as ET

from db import (engine, orientacoes, orientacoes_partido, plenario_pautas, sem_acento, votacoes,
                votacoes_simbolicas, votos)

log = logging.getLogger("simbolicas_provisorias")

ATIVO = os.environ.get("SIMBOLICAS_TRAMITACAO", "1") != "0"
PREFIXO = "TRAM-"
ETAPA = "Registro provisório, pela tramitação — aguardando a Câmara publicar a votação nos Dados Abertos"
PREFIXO_NOMINAL = PREFIXO + "N"
PREFIXO_WS = "WS-"   # nominal provisória com voto a voto (serviço antigo), gravada em `votacoes`
WS_ATIVO = os.environ.get("VOTOS_SITCAMARAWS", "1") != "0"
ETAPA_NOMINAL = ("Votação nominal — placar pela tramitação: Sim {sim} × Não {nao}. Registro provisório: votos por "
                 "deputado e orientações saem quando a Câmara publicar a votação nos Dados Abertos")
_ETAPA_PLACAR = re.compile(r"Sim (\d+) × Não (\d+)")
MAX_ITENS = int(os.environ.get("SIMBOLICAS_TRAMITACAO_MAX", "200"))
REQ_ATIVO = os.environ.get("SIMBOLICAS_REQUERIMENTOS", "1") != "0"
MAX_REQ = int(os.environ.get("SIMBOLICAS_REQUERIMENTOS_MAX", "150"))
# requerimentos votados no Plenário (os de comissão — audiência, moção, informação — ficam de fora)
_REQ_PLENARIO = re.compile(r"urgenc|ordem do dia|retirada d[ae] pauta|retirad[ao] de pauta|adiamento|preferencia|"
                           r"encerramento d[ae] discuss|votacao (?:nominal|em globo|por )|destaque|quebra de intersticio")
# matéria citada na ementa do requerimento: "urgência para o PL 5.875/2013", "o 5875/2013", "PLP nº 42, de 2023"
_MAT_EMENTA = re.compile(r"\b(?:(PLP|PLN|PEC|PDL|MPV|PRC|PL)\s*)?(?:n[ºo°.]*\s*)?(\d[\d.]{0,7})\s*(?:/|,?\s*de\s+)(\d{4})\b",
                         re.I)
_TIPOS_SEM_SIGLA = ("PL", "PLP", "PEC", "PDL", "MPV", "PRC")

_OBJETO = (r"(?:(?:o|a|os|as)\s+)?(?:projeto|proposta|parecer|substitutivo|redacao final|emendas?|pec|mensagem|"
           r"medida provisoria|texto|materia|subemendas?|em (?:primeiro|segundo|turno)|projeto de decreto)")
_QUALIF = r"\s*(?:,?\s*(?:por unanimidade|por acordo|simbolicamente|em globo)\s*,?)?\s+"
_APROV = re.compile(r"^\s*aprovad[oa]s?" + _QUALIF + _OBJETO)
_REJEIT = re.compile(r"^\s*rejeitad[oa]s?" + _QUALIF + _OBJETO)
# na tramitação do próprio requerimento a decisão é sobre ele ("Aprovado, por unanimidade, o Requerimento...")
_OBJETO_REQ = r"(?:(?:o|a|os|as)\s+)?requerimentos?"
_APROV_REQ = re.compile(r"^\s*aprovad[oa]s?" + _QUALIF + _OBJETO_REQ)
_REJEIT_REQ = re.compile(r"^\s*rejeitad[oa]s?" + _QUALIF + _OBJETO_REQ)
# despacho de votação nominal traz o placar ("Sim: 353; Não: 128; Total: 486")
_PLACAR = re.compile(r"\bsim:?\s*(\d+)\W{0,6}\s*nao:?\s*(\d+)")
_PROJ = re.compile(r"^\s*([A-Z]{2,6})\s+(\d+)\s*/\s*(\d{4})")


def _plano(s):
    return " ".join(sem_acento(s or "").lower().split())


_ABREV = re.compile(r"\b(?:srs?|sras?|deps?|dr|dra|exmos?|ilmos?|n|nºs?)\.$", re.I)


def _frases(desp):
    """Frases do despacho, sem cortar em abreviação ("Dos Srs. Paulo Pimenta...", "Dep. Fulano")."""
    out = []
    for f in re.split(r"(?<=[.;])\s+(?=[A-ZÀ-Ý])", desp or ""):
        f = f.strip()
        if not f:
            continue
        if out and _ABREV.search(out[-1]):
            out[-1] = f"{out[-1]} {f}"
        else:
            out.append(f)
    return out


# requerimento numerado citado na decisão ("Aprovado o Requerimento nº 4638/2026, dos Srs. ...")
_REQ_NUM = re.compile(r"\brequerimentos?\s+(?:de\s+urg\w+\s+)?n[ºo°.]*\s*(\d[\d.]*)\s*/\s*(\d{4})", re.I)


def req_da_decisao(texto):
    """(nº, ano) do requerimento citado no texto da decisão, ou None."""
    m = _REQ_NUM.search(texto or "")
    return (int(m.group(1).replace(".", "")), int(m.group(2))) if m else None


def _repetida(d, vistas, pid):
    """A tramitação às vezes repete o mesmo despacho (PL 6155/2026 em 08/12/2026: três "Aprovado o requerimento
    nº 4638/2026" para uma votação só). Um requerimento numerado é decidido uma vez por dia: as cópias saem."""
    r = req_da_decisao(d["texto"])
    if not r:
        return False
    k = (pid, d["data"].date(), r)
    if k in vistas:
        return True
    vistas.add(k)
    return False


def _no_portal(d, pid, portal_reqs, portal_mats):
    """A decisão (sem placar na tramitação) é a nominal já gravada pelo painel do portal, com voto a voto."""
    dia = d["data"].date()
    r = req_da_decisao(d["texto"])
    if r and (dia, *r) in portal_reqs:
        return True
    # "Aprovado, por unanimidade, o Requerimento de Urgência" sem número: urgência nominal da matéria no dia
    return (not r and not d.get("placar") and "urgenc" in _plano(d["texto"])
            and (dia, pid, True) in portal_mats)


_VOTACAO_DO_REQ = re.compile(r"^\s*vota[cç][aã]o d[oe]s? requerimentos?\b", re.I)


def decisoes_na_tramitacao(trams, inicio: date, fim: date, requerimento=False, requerimentos_da_materia=False):
    """Tramitações (API v2) → decisões do Plenário entre inicio e fim: [{data, texto, aprovacao}].
    requerimento=True: tramitação de um REQ — vale a decisão sobre o próprio requerimento.
    requerimentos_da_materia=True: na tramitação da matéria, também as decisões sobre requerimentos
    votados nela (retirada de pauta, adiamento, votação nominal...), que em geral não têm REQ numerado:
    "Rejeitado o Requerimento." vem logo depois de "Votação do Requerimento do Dep. X, que solicita...",
    que entra no texto. Essas vêm marcadas com sobre_requerimento=True."""
    aprov, rejeit = (_APROV_REQ, _REJEIT_REQ) if requerimento else (_APROV, _REJEIT)
    out, contexto = [], ""
    for t in sorted((t for t in trams or [] if isinstance(t, dict)),
                    key=lambda t: (t.get("dataHora") or "", int(t.get("sequencia") or 0))):
        if (t.get("siglaOrgao") or "").strip().upper() != "PLEN":
            continue
        try:
            dh = datetime.fromisoformat((t.get("dataHora") or "")[:19])
        except ValueError:
            continue
        if not inicio <= dh.date() <= fim:
            continue
        desp = re.sub(r"\s+", " ", t.get("despacho") or "")
        if requerimentos_da_materia and _VOTACAO_DO_REQ.match(desp):
            contexto = re.sub(r"^\s*vota[cç][aã]o d[oe]s?\s+", "", desp, flags=re.I).strip().rstrip(".")
            contexto = contexto[:1].upper() + contexto[1:]
            continue
        frases = _frases(desp)

        def _tipo(f):
            pf = _plano(f)
            if aprov.match(pf) or rejeit.match(pf):
                return "materia"
            if requerimentos_da_materia and (_APROV_REQ.match(pf) or _REJEIT_REQ.match(pf)):
                return "req"
            return None
        idx = [i for i, f in enumerate(frases) if _tipo(f)]
        for k, i in enumerate(idx):
            p = _plano(frases[i])
            # placar da decisão: na própria frase ou nas seguintes, até a próxima decisão
            resto = " ".join(_plano(f) for f in frases[i:idx[k + 1] if k + 1 < len(idx) else len(frases)])
            m = _PLACAR.search(resto)
            texto = frases[i]
            if m:   # tira o placar do texto da decisão, se vier na mesma frase
                texto = re.split(r"\s*\bSim\s*:", texto)[0]
            texto = texto.strip().rstrip(".;,")
            sobre_req = _tipo(frases[i]) == "req"
            if sobre_req:
                if contexto:
                    texto = f"{texto} — {contexto}"
                contexto = ""
            d = {"data": dh, "texto": texto[:600],
                 "aprovacao": bool(aprov.match(p) or (sobre_req and _APROV_REQ.match(p))),
                 "placar": (int(m.group(1)), int(m.group(2))) if m else None}
            if sobre_req:
                d["sobre_requerimento"] = True
            out.append(d)
    return out


def _itens_pauta(conn, inicio, fim):
    """Matérias (id, "PL 1/2026", ementa) das pautas do Minha Pauta do período (e da véspera: sessão que vira o dia)."""
    q = select(plenario_pautas.c.itens).where(plenario_pautas.c.data >= (inicio - timedelta(days=1)).isoformat(),
                                              plenario_pautas.c.data <= fim.isoformat())
    vistos, out = set(), []
    for (itens,) in conn.execute(q):
        for i in json.loads(itens or "[]"):
            pid = str(i.get("id_principal") or "")
            if pid.isdigit() and pid not in vistos:
                vistos.add(pid)
                out.append((int(pid), i.get("projeto_original") or i.get("projeto") or "", i.get("ementa") or ""))
    return out[:MAX_ITENS]


def _oficiais(conn, inicio, fim):
    """{proposicao_id: [(resultado normalizado, data)]} das votações oficiais (nominais e simbólicas) do período."""
    a = datetime.combine(inicio - timedelta(days=1), datetime.min.time())   # a sessão pode virar o dia
    b = datetime.combine(fim + timedelta(days=2), datetime.min.time())
    out = {}
    for t in (votacoes, votacoes_simbolicas):
        q = select(t.c.proposicao_id, t.c.descricao_votacao, t.c.data, t.c.id).where(
            t.c.data >= a, t.c.data < b, t.c.proposicao_id.is_not(None))
        q = q.where(~t.c.id.startswith(PREFIXO if t is votacoes_simbolicas else PREFIXO_WS))
        if t is votacoes:
            q = q.where(~t.c.id.startswith("PT-"))   # nominais do portal: comparadas pelo placar
        for pid, desc, dt, vid in conn.execute(q):
            out.setdefault(pid, []).append((_plano(desc), dt, vid, t is votacoes_simbolicas))
    for lst in out.values():   # em ordem cronológica: a k-ésima decisão da tramitação casa com a k-ésima oficial
        lst.sort(key=lambda x: (x[1] is None, x[1] or datetime.min))
    return out


_PEDIDO = re.compile(r"^requerimento\s+(?:d[oa]s?\s+)?(?:(?:dep|deputad[oa])\.?\s+)?(.+?),?\s+que\s+(?:solicita|requer)\s+"
                     r"(.+)$", re.I)


def objeto_do_pedido(texto):
    """'Rejeitado o Requerimento — Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da
    discussão por uma sessão' -> 'Requerimento de adiamento da discussão por uma sessão — autoria: Dep.
    Sóstenes Cavalcante' (objeto da votação, no formato de objeto_votacao.descrever). None se não houver pedido."""
    if " — " not in (texto or ""):
        return None
    ctx = texto.split(" — ", 1)[1].strip().rstrip(".")
    m = _PEDIDO.match(ctx)
    if not m:
        return ctx[:300] or None
    autor, pedido = m.group(1).strip(), m.group(2).strip().rstrip(".")
    pedido = re.sub(r"^(?:a|o|as|os)\s+", "", pedido, flags=re.I)
    return f"Requerimento de {pedido} — autoria: Dep. {autor}"[:300]


def _chave(txt):
    """Texto da decisão para comparar: sem pontuação nem "por unanimidade" ("Aprovado, por unanimidade, o
    Requerimento de Urgência" × oficial "Aprovado o Requerimento.")."""
    t = re.sub(r"[^\w\s]", " ", _plano(txt))
    t = re.sub(r"\b(?:por unanimidade|por acordo|simbolicamente|em globo)\b", " ", t)
    return " ".join(t.split())


def _ja_oficial(d, oficiais):
    """Já existe votação oficial da matéria com o mesmo resultado. (A hora não serve para comparar: na
    tramitação do Plenário todas as entradas levam a hora de abertura da sessão.)
    Cada oficial cobre uma decisão só (é retirada da lista): três "Rejeitado o Requerimento" no dia e uma
    oficial publicada → as outras duas continuam provisórias."""
    p = _chave(d["texto"])[:22]
    for k, of in enumerate(oficiais):
        o = of[0]
        if o and (_chave(o).startswith(p) or p.startswith(_chave(o)[:22])):
            if isinstance(oficiais, list):
                oficiais.pop(k)
            return of     # (texto, data, id, simbólica?) da oficial que cobre a decisão
    return None


def _listar_requerimentos(inicio, fim):
    """REQs com tramitação no período (API /proposicoes)."""
    from collector import paginado
    return paginado(f"/proposicoes?siglaTipo=REQ&dataInicio={inicio.isoformat()}&dataFim={fim.isoformat()}"
                    f"&itens=100&ordem=DESC&ordenarPor=id", limite_paginas=10)


def _buscar_proposicao(sigla, numero, ano):
    """[(id, sigla, ementa)] na API, para achar a matéria citada na ementa do requerimento."""
    from collector import get_json
    q = f"/proposicoes?numero={numero}&ano={ano}&itens=50" + (f"&siglaTipo={sigla}" if sigla else "")
    return [(int(x["id"]), (x.get("siglaTipo") or "").upper(), x.get("ementa") or "")
            for x in ((get_json(q) or {}).get("dados") or []) if str(x.get("id") or "").isdigit()]


def materia_da_ementa(ementa):
    """("PL", 5875, 2013) citada na ementa do requerimento (sigla None se a ementa não diz), ou None."""
    m = _MAT_EMENTA.search(ementa or "")
    if not m:
        return None
    num = m.group(2).replace(".", "")
    return ((m.group(1) or "").upper() or None, int(num), int(m.group(3))) if num.isdigit() else None


def _resolver_materia(conn, mat, pauta, buscar):
    """Matéria (sigla, número, ano) → (id, "PL 5875/2013", ementa): pauta, cadastro e, por último, a API."""
    sigla, num, ano = mat
    for pid, projeto, ementa in pauta:
        m = _PROJ.match(projeto or "")
        if m and int(m.group(2)) == num and int(m.group(3)) == ano and (not sigla or m.group(1) == sigla):
            return pid, projeto, ementa
    from db import processos
    q = select(processos.c.id, processos.c.sigla, processos.c.ementa).where(
        processos.c.numero.in_([str(num), f"{num:,}".replace(",", ".")]), processos.c.ano == ano)
    achados = [(r[0], (r[1] or "").upper(), r[2] or "") for r in conn.execute(q)]
    if not achados and buscar:
        try:
            achados = buscar(sigla, num, ano)
        except Exception as e:
            log.warning("matéria %s/%s do requerimento: %s", num, ano, e)
            achados = []
    for s in ([sigla] if sigla else _TIPOS_SEM_SIGLA):
        for pid, sg, em in achados:
            if sg == s:
                return pid, f"{sg} {num}/{ano}", em
    return None


def _requerimentos(conn, inicio, fim, pauta, listar, buscar):
    """Requerimentos de Plenário do período: [(req_id, "REQ 3538/2025", ementa, matéria ou None)]."""
    try:
        reqs = listar(inicio, fim) or []
    except Exception as e:
        log.warning("requerimentos de %s a %s: %s", inicio, fim, e)
        return None      # falhou: as provisórias vindas de requerimentos ficam como estavam
    out = []
    for r in reqs:
        ementa = r.get("ementa") or ""
        if not str(r.get("id") or "").isdigit() or not _REQ_PLENARIO.search(_plano(ementa)):
            continue
        mat = materia_da_ementa(ementa)
        out.append((int(r["id"]), f"REQ {r.get('numero')}/{r.get('ano')}", ementa,
                    _resolver_materia(conn, mat, pauta, buscar) if mat else None))
        if len(out) >= MAX_REQ:
            break
    return out


def _attrs(el):
    return {k.strip().lower(): (v or "").strip() for k, v in el.attrib.items()}


def _tag(el):
    return el.tag.rsplit("}", 1)[-1].lower()


def votacao_no_ws(conteudo, dia: date, placar):
    """Do XML do ObterVotacaoProposicao, a votação do dia com o placar (sim, não) do Resumo:
    {hora, resumo, objeto, votos: [{id, nome, partido, uf, voto}], orientacoes: [(bancada, voto)]} ou None."""
    try:
        raiz = ET.fromstring(conteudo)
    except ET.ParseError:
        return None
    for el in raiz.iter():
        if _tag(el) != "votacao":
            continue
        a = _attrs(el)
        try:
            if datetime.strptime(a.get("data", ""), "%d/%m/%Y").date() != dia:
                continue
        except ValueError:
            continue
        m = _PLACAR.search(_plano(a.get("resumo")))
        if not m or (int(m.group(1)), int(m.group(2))) != tuple(placar):
            continue
        vs, oris = [], []
        for x in el.iter():
            t, b = _tag(x), _attrs(x)
            if t == "deputado" and b.get("idecadastro", "").isdigit():
                voto = b.get("voto", "")
                if voto and voto != "-":
                    vs.append({"id": b["idecadastro"], "nome": b.get("nome", ""), "partido": b.get("partido", ""),
                               "uf": b.get("uf", ""), "voto": voto})
            elif "sigla" in b and "orientacao" in b and b["orientacao"]:
                oris.append((b["sigla"], b["orientacao"]))
        if vs:
            return {"hora": a.get("hora", ""), "resumo": a.get("resumo", ""), "objeto": a.get("objvotacao", ""),
                    "votos": vs, "orientacoes": oris}
    return None


def _baixar_ws(sigla, numero, ano):
    import objeto_votacao
    return objeto_votacao._baixar(sigla, numero, ano)


def _linhas_ws(vid, pid, projeto, ementa, d, w):
    """Votação do serviço antigo → linhas no formato dos arquivos (para collector.gravar_votacoes_ano)."""
    hm = re.match(r"(\d{1,2}):(\d{2})", w["hora"] or "")
    dt = d["data"].replace(hour=int(hm.group(1)), minute=int(hm.group(2))) if hm else d["data"]
    sim = sum(1 for x in w["votos"] if _plano(x["voto"]) == "sim")
    nao = sum(1 for x in w["votos"] if _plano(x["voto"]) == "nao")
    vot = {"id": vid, "siglaOrgao": "PLEN", "dataHoraRegistro": dt.isoformat(), "data": dt.date().isoformat(),
           "aprovacao": "1" if d["aprovacao"] else "0", "votosSim": str(sim), "votosNao": str(nao),
           "votosOutros": str(len(w["votos"]) - sim - nao), "descricao": w["resumo"] or d["texto"],
           "ultimaAberturaVotacao_descricao": w["objeto"], "ultimaApresentacaoProposicao_descricao": "",
           "ultimaApresentacaoProposicao_idProposicao": str(pid)}
    linhas_votos = [{"idVotacao": vid, "voto": x["voto"], "deputado_id": x["id"], "deputado_nome": x["nome"],
                     "deputado_siglaPartido": x["partido"], "deputado_siglaUf": x["uf"]} for x in w["votos"]]
    linhas_ori = [{"idVotacao": vid, "siglaBancada": b, "orientacao": o} for b, o in w["orientacoes"]]
    props = [{"idVotacao": vid, "proposicao_id": str(pid), "proposicao_titulo": projeto,
              "proposicao_ementa": ementa}]
    return [vot], linhas_votos, linhas_ori, props


def _apagar_ws(conn, a, b):
    ids = select(votacoes.c.id).where(votacoes.c.id.startswith(PREFIXO_WS), votacoes.c.data >= a,
                                      votacoes.c.data < b)
    antes = {r[0] for r in conn.execute(ids)}
    if antes:
        for t in (votos, orientacoes, orientacoes_partido):
            conn.execute(delete(t).where(t.c.votacao_id.in_(list(antes))))
        conn.execute(delete(votacoes).where(votacoes.c.id.in_(list(antes))))
    return antes


def atualizar(inicio: date, fim: date, ler=None, baixar_ws=None, listar_reqs=None, buscar=None) -> int:
    """Refaz as simbólicas provisórias do período. Devolve quantas entraram, saíram ou mudaram."""
    if not ATIVO:
        return 0
    if ler is None:
        from clipping_auto import _ler_tramitacoes as ler
    if listar_reqs is None and REQ_ATIVO:
        listar_reqs = _listar_requerimentos
    if buscar is None:
        buscar = _buscar_proposicao
    if baixar_ws is None and WS_ATIVO:
        baixar_ws = _baixar_ws
    nominais_ws = {}   # vid -> linhas para gravar_votacoes_ano
    with engine.connect() as c:
        itens = _itens_pauta(c, inicio, fim)
        oficiais = _oficiais(c, inicio, fim)
        try:   # nominais já gravadas pelo painel do portal (com voto a voto): a tramitação não as repete
            import portal_votacoes
            do_portal = portal_votacoes.placares_do_portal(c, inicio, fim)
            portal_reqs, portal_mats = portal_votacoes.reqs_do_portal(c, inicio, fim)
        except Exception:
            do_portal, portal_reqs, portal_mats = set(), set(), set()
        reqs = _requerimentos(c, inicio, fim, itens, listar_reqs, buscar) if listar_reqs else []
    reqs_falhou = reqs is None
    reqs = reqs or []
    falhou = set()   # matérias cuja tramitação não veio: as provisórias delas ficam como estavam
    novas = {}
    objetos = {}     # id da simbólica oficial -> o requerimento que de fato foi votado (da tramitação)
    decididos_por_req = {}   # pid -> [(dia, aprovação)] já vindos da tramitação do REQ numerado
    vistas = set()           # (pid, dia, REQ nº) já decididos: o mesmo despacho repetido na tramitação
    # matéria principal de requerimento votado no período: o mérito pode ter sido votado no mesmo dia, fora da pauta
    vistos = {pid for pid, _, _ in itens}
    for _, _, _, mat in reqs:
        if mat and mat[0] not in vistos:
            vistos.add(mat[0])
            itens.append(mat)
    for rid, req, rementa, mat in reqs:
        try:
            trams = ler(rid, inicio.isoformat(), fim.isoformat())
        except Exception as e:
            log.warning("tramitação de %s (%s): %s", req, rid, e)
            falhou.add((mat or (rid,))[0])
            continue
        pid, projeto, ementa = mat or (rid, req, rementa)
        m = _PROJ.match(projeto or "")
        rm = re.match(r"REQ (\d+)/(\d{4})", req or "")
        num_req = (int(rm.group(1)), int(rm.group(2))) if rm else None
        for n, d in enumerate(decisoes_na_tramitacao(trams, inicio, fim, requerimento=True)):
            if num_req and not req_da_decisao(d["texto"]):
                d = dict(d, texto_req=num_req)
            r_d = req_da_decisao(d["texto"]) or d.get("texto_req")
            if r_d and (d["data"].date(), *r_d) in portal_reqs:   # a nominal do painel do portal já é esta
                vistas.add((pid, d["data"].date(), r_d))
                continue
            if r_d:
                if (pid, d["data"].date(), r_d) in vistas:
                    continue
                vistas.add((pid, d["data"].date(), r_d))
            if _ja_oficial(d, oficiais.setdefault(pid, [])):
                continue
            # a Câmara publicou a votação no próprio REQ (REQ 4612/2026 em 03/12/2026): não vira provisória na matéria
            if rid != pid and _ja_oficial(d, oficiais.setdefault(rid, [])):
                decididos_por_req.setdefault(pid, []).append((d["data"].date(), d["aprovacao"]))
                continue
            if d["placar"] and (d["data"].date(), *d["placar"]) in do_portal:
                continue
            decididos_por_req.setdefault(pid, []).append((d["data"].date(), d["aprovacao"]))
            pre = PREFIXO_NOMINAL if d["placar"] else PREFIXO
            vid = f"{pre}{pid}-R{rid % 100000}-{d['data']:%m%d}{n}"[:30]
            texto = d["texto"] if mat is None else f"{d['texto']} ({req})"
            etapa = ETAPA_NOMINAL.format(sim=d["placar"][0], nao=d["placar"][1]) if d["placar"] else ETAPA
            novas[vid] = {"id": vid, "ano": d["data"].year, "data": d["data"], "proposicao_id": pid,
                          "sigla_materia": m.group(1) if m else None,
                          "numero_materia": int(m.group(2)) if m else None,
                          "ano_materia": int(m.group(3)) if m else None,
                          "descricao_materia": ementa or None, "descricao_votacao": texto[:600],
                          "aprovacao": d["aprovacao"], "etapa": etapa}
    for pid, projeto, ementa in itens:
        try:
            trams = ler(pid, inicio.isoformat(), fim.isoformat())
        except Exception as e:
            log.warning("tramitação de %s (%s): %s", projeto, pid, e)
            falhou.add(pid)
            continue
        m = _PROJ.match(projeto or "")
        for n, d in enumerate(decisoes_na_tramitacao(trams, inicio, fim, requerimentos_da_materia=True)):
            if not d["placar"] and _no_portal(d, pid, portal_reqs, portal_mats):
                continue
            if d.get("sobre_requerimento"):
                ja = decididos_por_req.get(pid) or []
                chave = (d["data"].date(), d["aprovacao"])
                if chave in ja:   # o mesmo requerimento já entrou pela tramitação do REQ
                    ja.remove(chave)
                    continue
            if _repetida(d, vistas, pid):
                continue
            of = _ja_oficial(d, oficiais.setdefault(pid, []))
            if of:
                # a oficial "Rejeitado o Requerimento." vem ligada ao REQ de urgência; a tramitação diz qual
                # requerimento foi (adiamento, retirada de pauta, votação nominal...): PL 2653/2026, 03/12/2026
                obj = objeto_do_pedido(d["texto"]) if d.get("sobre_requerimento") and len(of) > 3 and of[3] else None
                if obj:
                    objetos[of[2]] = obj
                continue
            if d["placar"] and (d["data"].date(), *d["placar"]) in do_portal:
                continue
            if d["placar"] and m and baixar_ws:   # voto a voto no serviço antigo da Câmara
                try:
                    w = votacao_no_ws(baixar_ws(m.group(1), int(m.group(2)), int(m.group(3))),
                                      d["data"].date(), d["placar"])
                except Exception as e:
                    log.warning("SitCamaraWS %s: %s", projeto, e)
                    w = None
                if w:
                    vid = f"{PREFIXO_WS}{pid}-{d['data']:%y%m%d%H%M}{n}"[:30]
                    nominais_ws[vid] = _linhas_ws(vid, pid, projeto, ementa, d, w)
                    continue
            pre = PREFIXO_NOMINAL if d["placar"] else PREFIXO
            vid = f"{pre}{pid}-{d['data']:%y%m%d%H%M}{n}"[:30]
            etapa = ETAPA_NOMINAL.format(sim=d["placar"][0], nao=d["placar"][1]) if d["placar"] else ETAPA
            novas[vid] = {"id": vid, "ano": d["data"].year, "data": d["data"], "proposicao_id": pid,
                          "sigla_materia": m.group(1) if m else None,
                          "numero_materia": int(m.group(2)) if m else None,
                          "ano_materia": int(m.group(3)) if m else None,
                          "descricao_materia": ementa or None, "descricao_votacao": d["texto"],
                          "aprovacao": d["aprovacao"], "etapa": etapa}
    a = datetime.combine(inicio, datetime.min.time())
    b = datetime.combine(fim + timedelta(days=1), datetime.min.time())
    with engine.begin() as c:
        filtro = (votacoes_simbolicas.c.id.startswith(PREFIXO), votacoes_simbolicas.c.data >= a,
                  votacoes_simbolicas.c.data < b)
        # uma leitura que falhou na API da Câmara não pode apagar o que já se sabia (o relatório mudava de
        # tamanho a cada geração conforme a API respondia ou não)
        if falhou:
            filtro += (or_(votacoes_simbolicas.c.proposicao_id.is_(None),
                           votacoes_simbolicas.c.proposicao_id.notin_(sorted(falhou))),)
        if reqs_falhou:
            filtro += (~votacoes_simbolicas.c.id.contains("-R"),)
        antes = {r[0]: (r[1], r[2]) for r in c.execute(
            select(votacoes_simbolicas.c.id, votacoes_simbolicas.c.descricao_votacao,
                   votacoes_simbolicas.c.aprovacao).where(*filtro))}
        c.execute(delete(votacoes_simbolicas).where(*filtro))
        if novas:
            if falhou or reqs_falhou:   # o que ficou guardado não entra de novo em dobro
                guardadas = {r[0] for r in c.execute(select(votacoes_simbolicas.c.id).where(
                    votacoes_simbolicas.c.id.startswith(PREFIXO), votacoes_simbolicas.c.data >= a,
                    votacoes_simbolicas.c.data < b))}
                novas = {k: v for k, v in novas.items() if k not in guardadas}
            ids = list(novas)   # uma provisória fora da janela com o mesmo id (não deveria acontecer)
            c.execute(delete(votacoes_simbolicas).where(votacoes_simbolicas.c.id.in_(ids)))
            c.execute(votacoes_simbolicas.insert(), list(novas.values()))
        if objetos:
            from db import votacoes_objeto
            c.execute(delete(votacoes_objeto).where(votacoes_objeto.c.votacao_id.in_(list(objetos))))
            c.execute(votacoes_objeto.insert(), [{"votacao_id": k, "objeto": v, "buscado_em": datetime.now()}
                                                 for k, v in objetos.items()])
        ws_antes = _apagar_ws(c, a, b)
        if nominais_ws:
            import collector
            for vid, (lv, lvo, lor, lpr) in nominais_ws.items():
                collector.gravar_votacoes_ano(c, int(lv[0]["data"][:4]), lv, lvo, lor, lpr, parcial=True)
        if falhou or reqs_falhou:
            _guardadas_ja_publicadas(c, a, b, set(novas), oficiais)
        remover_ecos(c, a, b)
    depois = {k: (v["descricao_votacao"], v["aprovacao"]) for k, v in novas.items()}
    mudou = len(set(antes) ^ set(depois)) + len(ws_antes ^ set(nominais_ws)) + sum(1 for k in set(antes) & set(depois) if antes[k] != depois[k])
    if novas or antes or nominais_ws or ws_antes:
        log.info("provisórias %s a %s: %d pela tramitação, %d nominais com voto a voto (de %d matérias da pauta "
                 "e %d requerimentos)", inicio, fim, len(novas), len(nominais_ws), len(itens), len(reqs))
    return mudou


def placar_da_etapa(etapa):
    """(sim, não) gravados na etapa de uma nominal provisória, ou None."""
    m = _ETAPA_PLACAR.search(etapa or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


_SOBRE_REQ = re.compile(r"^\s*(?:aprovad[oa]s?|rejeitad[oa]s?)" + _QUALIF + _OBJETO_REQ + r"|regime de tramitacao")


def remover_ecos(conn, inicio: datetime, fim: datetime) -> int:
    """Apaga as simbólicas (oficiais ou provisórias) que só repetem uma votação de requerimento.

    08/12/2026, PL 6155/2026: a urgência (REQ 4638/2026) foi nominal (Sim 318 × Não 153, votação 2662802-8), mas
    a Câmara publicou também "2662639-11" e "2662639-13" — o despacho "Aprovado o requerimento nº 4638/2026..."
    duas vezes, sem votos — e a tramitação traz o mesmo texto três vezes. Na mesma matéria e no mesmo dia:
    - simbólica sobre requerimento de urgência com o mesmo resultado de uma nominal de urgência é a própria
      nominal: sai;
    - o mesmo requerimento numerado repetido: fica só a primeira.
    Devolve quantas saíram."""
    def dia_pid(d, pid):
        return (d.date(), int(pid)) if d and pid else None

    nominais = {}
    for vid, d, pid, desc, aprov in conn.execute(
            select(votacoes.c.id, votacoes.c.data, votacoes.c.proposicao_id, votacoes.c.descricao_votacao,
                   votacoes.c.aprovacao).where(votacoes.c.data >= inicio, votacoes.c.data < fim)):
        p = _plano(desc)
        if "requerimento" not in p:
            continue
        pref = str(vid).split("-")[0]
        for alvo in {pid, int(pref) if pref.isdigit() else None}:
            k = dia_pid(d, alvo)
            if k:
                nominais.setdefault(k, []).append({"id": vid, "aprov": aprov, "urg": "urgenc" in p, "req": None})
    simb = conn.execute(select(votacoes_simbolicas.c.id, votacoes_simbolicas.c.data,
                               votacoes_simbolicas.c.proposicao_id, votacoes_simbolicas.c.descricao_votacao,
                               votacoes_simbolicas.c.aprovacao)
                        .where(votacoes_simbolicas.c.data >= inicio, votacoes_simbolicas.c.data < fim)
                        .order_by(votacoes_simbolicas.c.data, votacoes_simbolicas.c.id)).all()
    sai, vistos = [], set()
    for vid, d, pid, desc, aprov in simb:
        k = dia_pid(d, pid)
        p = _plano(desc)
        if not k or not _SOBRE_REQ.search(p):
            continue
        regime = "regime de tramitacao" in p
        req = req_da_decisao(desc) or (lambda m: (int(m.group(1)), int(m.group(2))) if m else None)(
            re.search(r"\bREQ\s+(\d+)/(\d{4})", desc or ""))
        if req and (k, req, regime) in vistos:
            sai.append(vid)
            continue
        urg = "urgenc" in p or regime
        # só urgência: dois requerimentos diferentes (retirada de pauta, adiamento) no mesmo dia são comuns
        par = None if not urg else next((n for n in nominais.get(k, ()) if (n["req"] in (None, req) or regime)
                    and (regime or n["aprov"] is None or aprov is None or bool(n["aprov"]) == bool(aprov))
                    and n["urg"] == urg), None)
        if req:
            vistos.add((k, req, regime))
        if par:
            if req and not regime:
                par["req"] = req
            sai.append(vid)
    sai += _provisorias_iguais_a_oficial(conn, inicio, fim, set(sai))
    if sai:
        conn.execute(delete(votacoes_objeto_tab()).where(votacoes_objeto_tab().c.votacao_id.in_(sai)))
        conn.execute(delete(votacoes_simbolicas).where(votacoes_simbolicas.c.id.in_(sai)))
        log.info("simbólicas que repetiam votação de requerimento: %d removida(s) (%s)", len(sai), ", ".join(sai[:10]))
    return len(sai)


def votacoes_objeto_tab():
    from db import votacoes_objeto
    return votacoes_objeto



def _guardadas_ja_publicadas(conn, a, b, refeitas, oficiais):
    """Provisórias guardadas porque a leitura falhou nesta atualização (lista de requerimentos ou tramitação)
    não eram comparadas com as oficiais: REQ 4527/2026 em 08/12/2026 ficou com "Aprovado o Requerimento de
    Urgência" às 13:55 pela tramitação e a oficial 2659341-7 às 19:54. Confere cada uma com as oficiais que
    sobraram (as que nenhuma decisão refeita usou) e apaga a que já saiu."""
    sai = []
    for vid, pid, desc in conn.execute(
            select(votacoes_simbolicas.c.id, votacoes_simbolicas.c.proposicao_id,
                   votacoes_simbolicas.c.descricao_votacao)
            .where(votacoes_simbolicas.c.id.startswith(PREFIXO), votacoes_simbolicas.c.data >= a,
                   votacoes_simbolicas.c.data < b)
            .order_by(votacoes_simbolicas.c.data, votacoes_simbolicas.c.id)):
        if vid in refeitas or not pid:
            continue
        if _ja_oficial({"texto": desc or ""}, oficiais.setdefault(pid, [])):
            sai.append(vid)
    if sai:
        conn.execute(delete(votacoes_simbolicas).where(votacoes_simbolicas.c.id.in_(sai)))
        log.info("provisórias guardadas que a Câmara já publicou: %s", ", ".join(sai[:10]))
    return sai


def _provisorias_iguais_a_oficial(conn, inicio, fim, ja_saem):
    """Provisória da tramitação ("TRAM-") com o MESMO texto de uma votação oficial da mesma matéria, no mesmo dia
    e com o mesmo resultado: é ela, já publicada (REQ 4527/2026, 08/12/2026: "Aprovado o Requerimento de Urgência
    (Art. 155 do RICD)" às 13:55 pela tramitação e a oficial 2659341-7 às 19:54). Texto inteiro igual — não o
    começo, como em _ja_oficial —, para não juntar "Rejeitado o Requerimento — <retirada de pauta>" com outro
    "Rejeitado o Requerimento." do dia. Cada oficial cobre uma provisória."""
    oficiais = {}
    for t in (votacoes_simbolicas, votacoes):
        q = select(t.c.id, t.c.data, t.c.proposicao_id, t.c.descricao_votacao, t.c.aprovacao).where(
            t.c.data >= inicio, t.c.data < fim, ~t.c.id.startswith(PREFIXO), ~t.c.id.startswith(PREFIXO_WS),
            ~t.c.id.startswith("PT-"))
        for vid, d, pid, desc, aprov in conn.execute(q):
            if not d:
                continue
            chave = _chave(re.split(r"\s*\bSim\s*:", desc or "")[0])
            pref = str(vid).split("-")[0]
            for alvo in {pid, int(pref) if pref.isdigit() else None}:
                if alvo and chave:
                    oficiais.setdefault((d.date(), int(alvo)), []).append({"id": vid, "chave": chave, "aprov": aprov})
    usadas, sai = set(), []
    for vid, d, pid, desc, aprov in conn.execute(
            select(votacoes_simbolicas.c.id, votacoes_simbolicas.c.data, votacoes_simbolicas.c.proposicao_id,
                   votacoes_simbolicas.c.descricao_votacao, votacoes_simbolicas.c.aprovacao)
            .where(votacoes_simbolicas.c.id.startswith(PREFIXO), votacoes_simbolicas.c.data >= inicio,
                   votacoes_simbolicas.c.data < fim)
            .order_by(votacoes_simbolicas.c.data, votacoes_simbolicas.c.id)):
        if vid in ja_saem or not d or not pid:
            continue
        chave = _chave(re.sub(r"\s*\((?:REQ|PL|PLP|PEC|MPV|PDL|MSC)\s+\d+/\d{4}\)\s*$", "", desc or ""))
        for of in oficiais.get((d.date(), int(pid)), ()):
            if of["id"] in usadas or of["chave"] != chave:
                continue
            if aprov is not None and of["aprov"] is not None and bool(aprov) != bool(of["aprov"]):
                continue
            usadas.add(of["id"])
            sai.append(vid)
            break
    return sai
