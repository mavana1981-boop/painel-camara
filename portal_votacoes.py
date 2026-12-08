"""Votações nominais pelo painel do Plenário no portal da Câmara (página "Votação Nominal e Simbólica").

    https://www.camara.leg.br/presenca-comissoes/votacao-portal?reuniao=<id do evento>&itemVotacao=<item>

A página sai logo depois de cada votação — antes da API /votacoes dos Dados Abertos, que às vezes leva horas —
e já traz o placar, o voto de cada deputado e as orientações das lideranças. Sem `itemVotacao`, ela lista no
seletor todas as votações da sessão ("PL Nº 4675/2025 - SUBEMENDA SUBSTITUTIVA (Nominal)").

Na atualização ao vivo de Votações, o painel lê essa página para as sessões do Plenário do período e grava cada
votação nominal como provisória completa em `votacoes` (id "PT-<reunião>-<item>"), com votos e orientações,
igual às da API. As do período são refeitas a cada atualização; uma nominal oficial do mesmo dia com o mesmo
placar faz a provisória sumir. As simbólicas da página não trazem resultado e ficam com a tramitação.

O deputado é achado no cadastro pelo nome e UF (a página não traz o id).
"""
import html
import logging
import os
import re
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select

from db import (agenda, deputados, engine, norm_nome, orientacoes, orientacoes_partido, plenario_pautas,
                sem_acento, votacoes, votos)

log = logging.getLogger("portal_votacoes")

ATIVO = os.environ.get("VOTACOES_PORTAL", "1") != "0"
URL = os.environ.get("VOTACOES_PORTAL_URL", "https://www.camara.leg.br/presenca-comissoes/votacao-portal")
PREFIXO = "PT-"
PRAZO = 20
ETAPA = ("Votação nominal — painel do Plenário (portal da Câmara). Registro provisório: sai quando a Câmara "
         "publicar a votação nos Dados Abertos")

_OPCAO = re.compile(r'<option[^>]*value="(\d+)"[^>]*>(.*?)</option>', re.S | re.I)
_PLACAR_LI = re.compile(r'<li[^>]*class="\s*(quorum|sim|nao|abstencao|obstrucao|votoPresidente|totalVotantes)\b'
                        r'[^"]*"[^>]*>.*?<span[^>]*class="qtd"[^>]*>\s*(\d+)', re.S)
_ORI = re.compile(r'<span[^>]*class="lideranca"[^>]*>(.*?)</span>\s*(?:<span[^>]*class="voto[^"]*"[^>]*>(.*?)</span>)?',
                  re.S)
_LI = re.compile(r"<li[^>]*>(.*?)</li>", re.S)
_NOME = re.compile(r'<span[^>]*class="nome"[^>]*>(.*?)</span>', re.S)
_PARTIDO = re.compile(r'<span[^>]*class="nomePartido"[^>]*>(.*?)</span>', re.S)
_VOTO = re.compile(r'<span[^>]*class="voto\b[^"]*"[^>]*>(.*?)</span>', re.S)
_DATA = re.compile(r"Data/Local:.*?(\d{2}/\d{2}/\d{4})", re.S)
_MATERIA = re.compile(r"^\s*([A-Z]{2,6})\s+N[ºo°]?\s*(\d+)\s*/\s*(\d{4})\s*-\s*(.*?)\s*\((Nominal|Simb[óo]lica)\)\s*$",
                      re.I)


def _txt(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def baixar(reuniao, item=None):
    import requests
    params = {"reuniao": reuniao}
    if item is not None:
        params["itemVotacao"] = item
    r = requests.get(URL, params=params, timeout=PRAZO, headers={"User-Agent": "painel-camara-oposicao/1.0"})
    r.raise_for_status()
    return r.text


def ler_itens(pagina):
    """Votações da sessão no seletor: [{item, titulo, nominal, sigla, numero, ano, objeto}]."""
    m = re.search(r'<select[^>]*id="dropDownReunioes"[^>]*>(.*?)</select>', pagina or "", re.S)
    out = []
    for val, rot in _OPCAO.findall(m.group(1) if m else ""):
        t = _txt(rot)
        mm = _MATERIA.match(t)
        out.append({"item": int(val), "titulo": t,
                    "nominal": bool(mm and mm.group(5).lower() == "nominal") or t.lower().endswith("(nominal)"),
                    "sigla": mm.group(1).upper() if mm else None, "numero": int(mm.group(2)) if mm else None,
                    "ano": int(mm.group(3)) if mm else None, "objeto": mm.group(4) if mm else t})
    return out


def ler_votacao(pagina):
    """Página de uma votação → {dia, placar: {sim, nao, ...}, orientacoes: [(bancada, voto)],
    votos: [{nome, partido, uf, voto}]} (votos só de quem votou)."""
    pagina = pagina or ""
    placar = {k: int(v) for k, v in _PLACAR_LI.findall(pagina)}
    m = _DATA.search(pagina)
    dia = datetime.strptime(m.group(1), "%d/%m/%Y").date() if m else None
    ori = []
    o = re.search(r'class="painelOrientacaoLiderancas[^"]*"(.*?)class="toggleOrientacaoLiderancas', pagina, re.S)
    for lid, voto in _ORI.findall(o.group(1) if o else ""):
        lid, voto = _txt(lid), _txt(voto)
        if lid and voto:
            ori.append((lid, voto))
    vs = []
    a = pagina.find('id="accordion"')
    for li in _LI.findall(pagina[a:] if a >= 0 else ""):
        n, p, v = _NOME.search(li), _PARTIDO.search(li), _VOTO.search(li)
        if not n or not v or not _txt(v.group(1)):
            continue
        part, uf = "", ""
        pm = re.match(r"\(?\s*(.*?)\s*-\s*([A-Z]{2})\s*\)?$", _txt(p.group(1)) if p else "")
        if pm:
            part, uf = pm.group(1), pm.group(2)
        vs.append({"nome": _txt(n.group(1)), "partido": part, "uf": uf, "voto": _txt(v.group(1))})
    return {"dia": dia, "placar": placar, "orientacoes": ori, "votos": vs}


def _eventos(conn, inicio, fim):
    """Ids das sessões do Plenário do período (agenda coletada e pautas do Minha Pauta), da véspera em diante."""
    ini, fim_s = (inicio - timedelta(days=1)).isoformat(), fim.isoformat()
    ids = set()
    for (ch,) in conn.execute(select(agenda.c.chave).where(agenda.c.colegiado == "PLEN", agenda.c.data >= ini,
                                                           agenda.c.data <= fim_s)):
        if ch and ch.startswith("E") and ch[1:].isdigit():
            ids.add(int(ch[1:]))
    for (ev,) in conn.execute(select(plenario_pautas.c.evento_id).where(plenario_pautas.c.data >= ini,
                                                                       plenario_pautas.c.data <= fim_s)):
        ids.add(int(ev))
    return sorted(ids)


def _cadastro(conn):
    por_nome_uf, por_nome = {}, {}
    for cod, nome, uf in conn.execute(select(deputados.c.codigo, deputados.c.nome, deputados.c.uf)):
        k = norm_nome(nome)
        por_nome_uf[(k, uf)] = cod
        por_nome.setdefault(k, []).append(cod)
    return por_nome_uf, por_nome


def _codigo(cad, nome, uf):
    por_nome_uf, por_nome = cad
    k = norm_nome(nome)
    if (k, uf) in por_nome_uf:
        return por_nome_uf[(k, uf)]
    c = por_nome.get(k) or []
    if len(c) == 1:
        return c[0]
    # grafia diferente entre o painel e o cadastro ("Delegado Fulano" × "Fulano"): mesma UF e um nome contém o
    # outro, desde que só um deputado da UF case — senão o voto ficava de fora e o placar saía menor
    if not k or not uf:
        return None
    achados = {cod for (n, u), cod in por_nome_uf.items()
               if u == uf and n and (f" {k} " in f" {n} " or f" {n} " in f" {k} ")}
    return achados.pop() if len(achados) == 1 else None


def _aprovado(sigla, placar):
    sim, nao = placar.get("sim", 0), placar.get("nao", 0)
    if sigla == "PEC":
        return sim >= 308
    if sigla == "PLP":
        return sim >= 257
    return sim > nao


def _oficial_igual(conn, dia, sim, nao):
    a = datetime.combine(dia, datetime.min.time())
    q = select(votacoes.c.id).where(votacoes.c.data >= a, votacoes.c.data < a + timedelta(days=1),
                                    votacoes.c.qtd_sim == sim, votacoes.c.qtd_nao == nao,
                                    ~votacoes.c.id.startswith(PREFIXO), ~votacoes.c.id.startswith("WS-"))
    return conn.execute(q).first() is not None


_REQ_DESC = re.compile(r"\(REQ (\d+)/(\d{4})\)")


def reqs_do_portal(conn, inicio, fim):
    """Nominais do portal do período: ({(dia, nº do REQ, ano do REQ)}, {(dia, proposicao_id, urgência?)}).
    A tramitação da matéria repete a decisão ("Aprovado o Requerimento nº 4638/2026...") sem o placar."""
    a = datetime.combine(inicio, datetime.min.time())
    b = datetime.combine(fim + timedelta(days=1), datetime.min.time())
    reqs, mats = set(), set()
    for d, pid, desc in conn.execute(select(votacoes.c.data, votacoes.c.proposicao_id, votacoes.c.descricao_votacao)
                                     .where(votacoes.c.id.startswith(PREFIXO), votacoes.c.data >= a,
                                            votacoes.c.data < b)):
        if not d:
            continue
        for n, ano in _REQ_DESC.findall(desc or ""):
            reqs.add((d.date(), int(n), int(ano)))
        if pid:
            mats.add((d.date(), int(pid), "urgenc" in sem_acento(desc or "").lower()))
    return reqs, mats


def _objeto_legivel(objeto):
    """'URGÊNCIA PARA APRECIAÇÃO DO PL Nº 6.155/2026' -> 'Urgência para apreciação do PL nº 6.155/2026'."""
    objeto = (objeto or "").strip()
    letras = [ch for ch in objeto if ch.isalpha() and ch not in "ºª"]
    if letras and all(ch.isupper() for ch in letras):
        objeto = objeto.lower()
        objeto = re.sub(r"\b(pl|plp|pec|pdl|mpv|req|prc|plv|dtq|emc|emp|sbe|ssp)\b", lambda m: m.group(1).upper(),
                        objeto)
        objeto = objeto[:1].upper() + objeto[1:]
    return objeto


def placares_do_portal(conn, inicio, fim):
    """{(dia, sim, não)} das nominais do portal gravadas no período (a tramitação não as repete)."""
    a = datetime.combine(inicio, datetime.min.time())
    b = datetime.combine(fim + timedelta(days=1), datetime.min.time())
    return {(d.date(), s, n) for d, s, n in conn.execute(
        select(votacoes.c.data, votacoes.c.qtd_sim, votacoes.c.qtd_nao)
        .where(votacoes.c.id.startswith(PREFIXO), votacoes.c.data >= a, votacoes.c.data < b)) if d}


def _apagar(conn, a, b):
    ids = {r[0] for r in conn.execute(select(votacoes.c.id).where(votacoes.c.id.startswith(PREFIXO),
                                                                   votacoes.c.data >= a, votacoes.c.data < b))}
    if ids:
        for t in (votos, orientacoes, orientacoes_partido):
            conn.execute(delete(t).where(t.c.votacao_id.in_(list(ids))))
        conn.execute(delete(votacoes).where(votacoes.c.id.in_(list(ids))))
    return ids


def atualizar(inicio: date, fim: date, baixar_=None, buscar=None) -> int:
    """Refaz as nominais do portal do período. Devolve quantas entraram, saíram ou mudaram."""
    if not ATIVO:
        return 0
    baixar_ = baixar_ or baixar
    import collector
    import simbolicas_provisorias as sp
    if buscar is None:
        buscar = sp._buscar_proposicao
    with engine.connect() as c:
        eventos = _eventos(c, inicio, fim)
        pauta = sp._itens_pauta(c, inicio, fim)
        cad = _cadastro(c)
    novas, lidas = {}, 0
    for ev in eventos:
        try:
            itens = [i for i in ler_itens(baixar_(ev)) if i["nominal"]]
        except Exception as e:
            log.warning("portal de votações, sessão %s: %s", ev, e)
            continue
        for ordem, it in enumerate(itens):
            try:
                v = ler_votacao(baixar_(ev, it["item"]))
            except Exception as e:
                log.warning("portal de votações, sessão %s item %s: %s", ev, it["item"], e)
                continue
            lidas += 1
            if not v["dia"] or not v["votos"] or not (inicio <= v["dia"] <= fim):
                continue
            novas[f"{PREFIXO}{ev}-{it['item']}"[:30]] = (it, v, ordem)
    a = datetime.combine(inicio, datetime.min.time())
    b = datetime.combine(fim + timedelta(days=1), datetime.min.time())
    gravadas = set()
    with engine.begin() as c:
        antes = _apagar(c, a, b)
        for vid, (it, v, ordem) in novas.items():
            p = v["placar"]
            if _oficial_igual(c, v["dia"], p.get("sim", 0), p.get("nao", 0)):
                continue
            pid, projeto, ementa = None, it["titulo"], ""
            mat = None
            if it["sigla"] == "REQ":
                # requerimento (urgência, adiamento...): a votação fica na matéria citada ("URGÊNCIA PARA
                # APRECIAÇÃO DO PL Nº 6.155/2026"), igual às oficiais e às provisórias da tramitação
                citada = sp.materia_da_ementa(it["objeto"])
                if citada:
                    mat = sp._resolver_materia(c, citada, pauta, buscar)
            if not mat and it["sigla"]:
                mat = sp._resolver_materia(c, (it["sigla"], it["numero"], it["ano"]), pauta, buscar)
            if mat:
                pid, projeto, ementa = mat
            linhas_votos = []
            for x in v["votos"]:
                cod = _codigo(cad, x["nome"], x["uf"])
                if cod:
                    linhas_votos.append({"idVotacao": vid, "voto": x["voto"], "deputado_id": str(cod),
                                         "deputado_nome": x["nome"], "deputado_siglaPartido": x["partido"],
                                         "deputado_siglaUf": x["uf"]})
            if not linhas_votos:   # ninguém achado no cadastro: sem voto a voto viraria simbólica
                continue
            # sem hora na página: ordem do seletor, para a lista sair na sequência da sessão
            dt = datetime.combine(v["dia"], datetime.min.time()) + timedelta(hours=12, minutes=ordem)
            obj = _objeto_legivel(it["objeto"])
            if it["sigla"] == "REQ" and it["numero"]:
                obj = f"{obj} (REQ {it['numero']}/{it['ano']})"
            aprov = _aprovado(it["sigla"], p)
            vot = {"id": vid, "siglaOrgao": "PLEN", "dataHoraRegistro": dt.isoformat(), "data": v["dia"].isoformat(),
                   "aprovacao": "1" if aprov else "0", "votosSim": str(p.get("sim", 0)),
                   "votosNao": str(p.get("nao", 0)),
                   "votosOutros": str(max(0, p.get("totalVotantes", 0) - p.get("sim", 0) - p.get("nao", 0))),
                   "descricao": f"{'Aprovado' if aprov else 'Rejeitado'}: {obj} (painel do Plenário)",
                   "ultimaAberturaVotacao_descricao": f"{obj} — {ETAPA}"[:600], "ultimaApresentacaoProposicao_descricao": "",
                   "ultimaApresentacaoProposicao_idProposicao": str(pid or "")}
            linhas_ori = [{"idVotacao": vid, "siglaBancada": bnc, "orientacao": o} for bnc, o in v["orientacoes"]]
            props = ([{"idVotacao": vid, "proposicao_id": str(pid), "proposicao_titulo": projeto,
                       "proposicao_ementa": ementa}] if pid else [])
            collector.gravar_votacoes_ano(c, v["dia"].year, [vot], linhas_votos, linhas_ori, props, parcial=True)
            if "abstencao" in p:   # placar do painel: vale mais que a contagem dos votos achados no cadastro
                c.execute(votacoes.update().where(votacoes.c.id == vid).values(qtd_abstencao=p["abstencao"]))
            gravadas.add(vid)
    if gravadas or antes:
        log.info("portal %s a %s: %d nominal(is) provisória(s) com voto a voto (%d sessão(ões), %d lida(s))",
                 inicio, fim, len(gravadas), len(eventos), lidas)
    return len(antes ^ gravadas)
