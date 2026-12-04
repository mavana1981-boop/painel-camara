"""Relatório SINTÉTICO de uma proposição: uma página com o resumo das votações no Plenário.

Usa os mesmos dados do relatório completo (proposicao_pdf.dados): ficha curta (autoria, relator, objeto),
o resultado do texto-base com as orientações, um quadro com todas as votações nominais (rótulos curtos,
resultado e placar), como votaram PL, Novo e PT no texto-base e o saldo dos destaques.
"""
import io
import re
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (CondPageBreak, Flowable, HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from agenda_pdf import _imagens_logos, _p
from db import sem_acento

AZUL = colors.HexColor("#1b3350")
CINZA = colors.HexColor("#5f6b76")
ZEBRA = colors.HexColor("#eef3f8")
MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
         "outubro", "novembro", "dezembro")
EXTENSO = {1: "uma", 2: "duas", 3: "três", 4: "quatro", 5: "cinco", 6: "seis", 7: "sete", 8: "oito",
           9: "nove", 10: "dez"}
EXTENSO_M = {**EXTENSO, 1: "um", 2: "dois"}
BANCADAS = ("PL", "NOVO", "PT")
LIDERANCAS = ("Governo", "Oposição", "Minoria", "PL")


def _quando(d):
    if isinstance(d, datetime):
        return d
    try:
        return datetime.fromisoformat(str(d)[:19]) if d else None
    except ValueError:
        return None


def _plano(s):
    return " ".join(sem_acento(s or "").lower().split())


def _agora_br():
    from agenda_pdf import agora_brasilia
    return agora_brasilia()


# ---------------- textos ----------------

def datas_extenso(datas):
    """[23/11, 24/11/2026] -> '23 E 24 DE NOVEMBRO DE 2026' (maiúsculas, como no cabeçalho)."""
    dias = sorted({d.date() for d in datas if d})
    if not dias:
        return ""
    if len(dias) > 4:
        a, b = dias[0], dias[-1]
        return f"de {a.day:02d}/{a.month:02d}/{a.year} a {b.day:02d}/{b.month:02d}/{b.year}".upper()
    grupos = []          # [(ano, mes, [dias])]
    for d in dias:
        if grupos and grupos[-1][:2] == (d.year, d.month):
            grupos[-1][2].append(d.day)
        else:
            grupos.append((d.year, d.month, [d.day]))

    def junta(xs):
        xs = [str(x) for x in xs]
        return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " e " + xs[-1]
    partes = []
    for i, (ano, mes, ds) in enumerate(grupos):
        fim_do_ano = i == len(grupos) - 1 or grupos[i + 1][0] != ano
        partes.append(f"{junta(ds)} de {MESES[mes - 1]}" + (f" de {ano}" if fim_do_ano else ""))
    return junta(partes).upper()


PARTIDOS = {"AVANTE": "Avante", "UNIÃO": "União", "UNIAO": "União", "NOVO": "Novo", "REPUBLICANOS": "Republicanos",
            "PODE": "Podemos", "PODEMOS": "Podemos", "CIDADANIA": "Cidadania", "SOLIDARIEDADE": "Solidariedade",
            "REDE": "Rede", "MISSÃO": "Missão"}


def partido(sig):
    return PARTIDOS.get((sig or "").upper(), sig or "")


def _sigla_autor(a):
    a = re.sub(r"^Federação\s+", "", a or "").strip()
    return partido(a)


def _curto_alvo(alvo):
    """'Emenda de Plenário nº 23' -> 'Emenda 23'; 'Art. 6º-F do projeto...' -> 'Art. 6º-F'; texto longo -> None."""
    a = (alvo or "").strip()
    m = re.match(r"(?:emenda|subemenda)(?:\s+de\s+plen[áa]rio|\s+aglutinativa|\s+de\s+comiss[ãa]o)?\s*n?[º°o.]*\s*(\d+)",
                 a, re.I)
    if m:
        return f"{'Subemenda' if a.lower().startswith('sub') else 'Emenda'} {m.group(1)}"
    m = re.match(r"(art\.?\s*\d+[º°o]?(?:-[A-Z])?)", a, re.I)
    if m:
        art = re.sub(r"^art\.?\s*", "Art. ", m.group(1), flags=re.I)
        return re.sub(r"-([a-z])$", lambda x: "-" + x.group(1).upper(), art)
    return None


def eh_destaque(v):
    return bool(v.get("dtq_numero") or v.get("dtq_autoria")) or v.get("tipo_etapa") == "Destaque"


def rotulo_curto(v):
    tipo = v.get("tipo_etapa") or ""
    rot = v.get("rotulo") or tipo or "Votação"
    if eh_destaque(v):
        partes = [f"Destaque {v['dtq_numero']}" if v.get("dtq_numero") else None,
                  _sigla_autor(v.get("dtq_autoria")) or None, _curto_alvo(v.get("dtq_objeto"))]
        partes = [p for p in partes if p]
        if not v.get("dtq_numero"):
            dt = _quando(v.get("data"))
            partes.insert(0, f"Destaque das {dt:%Hh%M}" if dt else "Destaque")
        return " · ".join(partes)
    if tipo == "Urgência":
        return "Urgência"
    if tipo == "Texto principal":
        return "Texto-base"
    m = re.match(r"requerimento\s+de\s+(.+)$", rot, re.I)
    if m:
        r = m.group(1)
        return r[:1].upper() + r[1:]
    if rot.lower().startswith("requerimento n") and tipo and tipo != "Requerimento":
        return tipo
    if rot.lower().startswith("requerimento n"):
        return re.sub(r"\s*\(.*\)$", "", rot)
    return rot


_FEM = {"urgencia", "retirada", "preferencia", "votacao", "emenda", "emendas", "redacao", "proposta",
        "subemenda", "subemendas", "materia", "admissibilidade", "quebra", "inversao", "dispensa", "prorrogacao"}


def resultado_curto(v):
    descr = _plano(v.get("descricao_votacao"))
    aprov = v.get("aprovacao")
    aprov = None if aprov is None else bool(aprov)
    if eh_destaque(v):
        if "mantid" in descr:
            return "Texto mantido"
        if re.search(r"(suprimid|retirad)[oa]s?\b", descr):
            return "Texto suprimido"
        if "emenda" in descr or "emenda" in _plano(v.get("dtq_objeto")):
            if "rejeitad" in descr or aprov is False:
                return "Emenda rejeitada"
            if "aprovad" in descr or aprov is True:
                return "Emenda aprovada"
        return "Aprovado" if aprov else "Rejeitado" if aprov is False else "—"
    if aprov is None:
        return "—"
    palavra = _plano(rotulo_curto(v)).replace("-", " ").split(" ")[0]
    fem = palavra in _FEM
    plural = palavra.endswith("s") and palavra not in ("pais",)
    base = "Aprovad" if aprov else "Rejeitad"
    return base + ("a" if fem else "o") + ("s" if plural else "")


def _voto(t):
    t = (t or "").upper()
    return {"SIM": "Sim", "NÃO": "Não", "NAO": "Não", "OBSTRUÇÃO": "obstrução", "LIBERADO": "liberou", "LIVRE": "liberou",
            "ABSTENÇÃO": "abstenção"}.get(t, t.capitalize())


_MERITO_SUBST = ("1º turno", "Substitutivo", "Subemenda", "Emenda aglutinativa", "Parecer")


def _substitutiva(x):
    """Subemenda/emenda aglutinativa só é texto-base quando substitutiva (PL 4675/2025: "Subemenda Substitutiva")."""
    t = x["votacao"].get("tipo_etapa")
    if t in ("Subemenda", "Emenda aglutinativa"):
        return "substitutiv" in _plano(x["votacao"].get("descricao_votacao"))
    return t in _MERITO_SUBST


def texto_base(vots):
    """A votação do texto principal, ou None. Se o texto-base foi votado nominal e simbolicamente (registro
    provisório e oficial, por exemplo), vale a nominal."""
    for grupo in ([x for x in vots if x["votacao"].get("tipo_etapa") == "Texto principal"],
                  [x for x in vots if _substitutiva(x)]):
        if grupo:
            return next((x for x in grupo if not x.get("simbolica")), grupo[0])
    return None


def frase_resultado(x):
    v, c = x["votacao"], x["contagem"]
    aprov = v.get("aprovacao")
    verbo = "aprovou" if aprov else "rejeitou" if aprov is not None and not aprov else "votou"
    if x.get("simbolica"):
        txt = f"A Câmara {verbo} o texto-base em <b>votação simbólica</b>"
        if "ressalvad" in _plano(v.get("descricao_votacao")):
            txt += ", ressalvados os destaques"
        return txt + "."
    txt = f"A Câmara {verbo} o texto-base por <b>{c['SIM']} voto{'s' if c['SIM'] != 1 else ''} a {c['NÃO']}</b>"
    ab = c.get("ABSTENÇÃO") or 0
    txt += f", com {ab} abstenç{'ão' if ab == 1 else 'ões'}" if ab else ""
    if "ressalvad" in _plano(v.get("descricao_votacao")):
        txt += ", ressalvados os destaques"
    txt += "."
    oris = {o["lideranca"]: o["voto"] for o in x.get("orientacoes") or []}
    grupos = {}
    for lid in LIDERANCAS:
        if oris.get(lid):
            grupos.setdefault(_voto(oris[lid]), []).append(lid)
    for voto, lids in grupos.items():
        quem = lids[0] if len(lids) == 1 else ", ".join(lids[:-1]) + " e " + lids[-1]
        if voto == "liberou":
            txt += f" {quem} liberou a bancada." if len(lids) == 1 else f" {quem} liberaram as bancadas."
        elif voto == "obstrução":
            txt += f" {quem} {'orientou' if len(lids) == 1 else 'orientaram'} obstrução."
        else:
            txt += f" {quem} {'orientou' if len(lids) == 1 else 'orientaram'} {voto}."
    return txt


def frase_bancadas(x):
    pl = {p["partido"].upper(): p for p in x.get("placar") or [] if p.get("partido")}
    frases = []
    for sig in BANCADAS:
        p = pl.get(sig)
        if not p:
            continue
        nome = partido(sig)
        art = "No"
        s, n = p.get("SIM") or 0, p.get("NÃO") or 0
        if not s and not n:
            continue
        if s and n:
            maior, menor = (("Não", n), ("Sim", s)) if n >= s else (("Sim", s), ("Não", n))
            frases.append(f"{art} {nome}, {maior[1]} votaram {maior[0]} e {menor[1]} votaram {menor[0]}.")
        else:
            lado, qt, outro = ("Sim", s, "Não") if s else ("Não", n, "Sim")
            if qt <= 10:      # bancada pequena e unida
                frases.append(f"O {nome} teve {qt} voto{'s' if qt != 1 else ''} {lado}.")
                continue
            frases.append(f"{art} {nome}, foram {qt} voto{'s' if qt != 1 else ''} {lado} e nenhum voto {outro}.")
    return " ".join(frases)


def _pelo(autor):
    a = autor or ""
    return ("pela " if re.match(r"(Federação|Bancada|Minoria|Oposição|Liderança|Maioria)\b", a)
            else "pelo ") + a


def frase_destaques(vots):
    dts = [x["votacao"] for x in vots if eh_destaque(x["votacao"])]
    if not dts:
        return ""
    nominais = not any(x.get("simbolica") for x in vots if eh_destaque(x["votacao"]))
    modo, modo1 = (" votados nominalmente", " votado nominalmente") if nominais else ("", "")
    por = {}
    for v in dts:
        por.setdefault(resultado_curto(v), []).append(v)
    frases, usados = [], 0
    for res, verbo in (("Emenda rejeitada", "rejeitada"), ("Emenda aprovada", "aprovada")):
        lst = por.pop(res, [])
        if not lst:
            continue
        usados += len(lst)
        autores = sorted({v.get("dtq_autoria") for v in lst if v.get("dtq_autoria")})
        if len(lst) == 1:
            frases.append(f"A emenda destacada {_pelo(autores[0]) if autores else ''}".rstrip() + f" foi {verbo}.")
        elif len(autores) == 1 and all(v.get("dtq_autoria") for v in lst):
            frases.append(f"As {EXTENSO.get(len(lst), len(lst))} emendas destacadas {_pelo(autores[0])} "
                          f"foram {verbo}s.")
        else:
            quem = f" ({', '.join(_sigla_autor(a) for a in autores)})" if autores else ""
            frases.append(f"{len(lst)} emendas destacadas{quem} foram {verbo}s.")
    sup = por.pop("Texto suprimido", [])
    if sup:
        usados += len(sup)
        frases.append(f"Em {EXTENSO_M.get(len(sup), len(sup))} destaque{'s' if len(sup) > 1 else ''}, "
                      f"o texto foi suprimido.")
    mant = por.pop("Texto mantido", [])
    if mant:
        n = len(mant)
        if usados:
            frases.append(f"No outro destaque{modo1}, o texto foi mantido." if n == 1 else
                          f"Nos outros {EXTENSO_M.get(n, n)} destaques{modo}, o texto foi mantido.")
        else:
            frases.append(f"No destaque{modo1}, o texto foi mantido." if n == 1 else
                          f"Nos {EXTENSO_M.get(n, n)} destaques{modo}, o texto foi mantido.")
    resto = sum(len(x) for x in por.values())
    if resto:
        frases.append(f"Outro{'s' if resto > 1 else ''} {resto} destaque{'s' if resto > 1 else ''} "
                      f"teve{'ram' if resto > 1 else ''} outro desfecho (ver relatório completo).")
    return " ".join(frases)


def titulo_quadro(vots):
    s = sum(1 for x in vots if x.get("simbolica"))
    n = len(vots) - s
    partes = []
    if n:
        partes.append(f"{n} votaç{'ão nominal' if n == 1 else 'ões nominais'}")
    if s:
        partes.append(f"{s} {'simbólica' if s == 1 else 'simbólicas'}" if n else
                      f"{s} votaç{'ão simbólica' if s == 1 else 'ões simbólicas'}")
    return " e ".join(partes)


def _autoria(d):
    pr = d.get("proc") or {}
    princ = [a for a in d.get("autores") or [] if a.get("principal")] or (d.get("autores") or [])[:1]
    if princ:
        a = princ[0]
        suf = "-".join(x for x in (partido(a.get("partido")), a.get("uf")) if x)
        txt = f"Dep. {a['nome']}" + (f" ({suf})" if suf else "")
        outros = len(d.get("autores") or []) - 1
        return txt + (f" e mais {outros}" if outros > 0 else "")
    aut = (pr.get("autoria") or "").strip()
    m = re.match(r"(Senado Federal|Poder Executivo|Comissão.+?|Mesa.+?)\s+-\s+(.+)$", aut)
    return f"{m.group(1)} ({m.group(2)})" if m else aut


def _relator(d):
    pr = d.get("proc") or {}
    if not pr.get("relator_nome"):
        return ""
    suf = "-".join(x for x in (partido(pr.get("relator_partido")), pr.get("relator_uf")) if x)
    return f"Dep. {pr['relator_nome']}" + (f" ({suf})" if suf else "")


# ---------------- PDF ----------------

def _estilos(compacto=False):
    ss = dict(fontName="Helvetica", textColor=colors.HexColor("#1d2329"))
    st = {
        "kicker": ParagraphStyle("k", fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=CINZA),
        "titulo": ParagraphStyle("t", fontName="Helvetica-Bold", fontSize=30, leading=34, textColor=AZUL,
                                 spaceBefore=6),
        "sub": ParagraphStyle("s", fontName="Helvetica", fontSize=15, leading=19, textColor=AZUL, spaceBefore=2),
        "corpo": ParagraphStyle("c", fontSize=10.5, leading=14.5, **ss),
        "sec": ParagraphStyle("h", fontName="Helvetica-Bold", fontSize=13, leading=16, textColor=AZUL,
                              spaceBefore=4, spaceAfter=5),
        "cel": ParagraphStyle("cel", fontSize=9.5, leading=12, **ss),
        "celb": ParagraphStyle("celb", fontName="Helvetica-Bold", fontSize=9.5, leading=12,
                               textColor=colors.HexColor("#1d2329")),
        "cab": ParagraphStyle("cab", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=colors.white),
        "fonte": ParagraphStyle("f", fontName="Helvetica", fontSize=7.5, leading=10, textColor=CINZA),
    }
    st["num"] = ParagraphStyle("num", parent=st["cel"], alignment=1)
    st["numb"] = ParagraphStyle("numb", parent=st["celb"], alignment=1)
    st["cabn"] = ParagraphStyle("cabn", parent=st["cab"], alignment=1)
    if compacto:      # várias matérias, uma abaixo da outra
        st["titulo"] = ParagraphStyle("tc", parent=st["titulo"], fontSize=20, leading=24, spaceBefore=3)
        st["sub"] = ParagraphStyle("sc", parent=st["sub"], fontSize=11, leading=14, spaceBefore=0)
        st["sec"] = ParagraphStyle("hc", parent=st["sec"], fontSize=11, leading=14, spaceAfter=3)
    return st


class _Marcador(Flowable):
    """Marcador no sumário lateral do leitor de PDF (uma entrada por matéria)."""
    def __init__(self, titulo, chave):
        super().__init__()
        self.titulo, self.chave = titulo, chave
        self.width = self.height = 0

    def draw(self):
        self.canv.bookmarkPage(self.chave)
        self.canv.addOutlineEntry(self.titulo, self.chave, level=0)


def _elementos(d, st, larg, compacto=False):
    vots = d["votacoes"]
    datas = [_quando(x["votacao"].get("data")) for x in vots]
    quando = datas_extenso(datas)
    el = [Paragraph("PLENÁRIO DA CÂMARA" + (f" | {quando}" if quando else ""), st["kicker"]),
          Paragraph(_p(d["ident"]), st["titulo"]),
          *([] if compacto else [Paragraph("Resumo das votações", st["sub"])]),
          Spacer(1, (3 if compacto else 5) * mm)]
    ficha = []
    if _autoria(d):
        ficha.append(f"<b>Autoria</b> {_p(_autoria(d))}")
    if _relator(d):
        ficha.append(f"<b>Relator</b> {_p(_relator(d))}")
    if ficha:
        el += [Paragraph("<br/>".join(ficha), st["corpo"]), Spacer(1, 3.5 * mm)]
    objeto = (d.get("proc") or {}).get("resumo") or d.get("ementa")
    if objeto:
        el += [Paragraph(f"<b>Objeto.</b> {_p(objeto)}", st["corpo"]), Spacer(1, 3.5 * mm)]
    tb = texto_base(vots)
    if tb:
        el += [Paragraph(f"<b>Resultado.</b> {frase_resultado(tb)}", st["corpo"]), Spacer(1, 5 * mm)]

    if vots:
        el.append(Paragraph(titulo_quadro(vots), st["sec"]))
        linhas = [[Paragraph("Votação", st["cab"]), Paragraph("Resultado", st["cab"]),
                   Paragraph("Sim", st["cabn"]), Paragraph("Não", st["cabn"]), Paragraph("Abst.", st["cabn"])]]
        spans = []
        for i, x in enumerate(vots, 1):
            v, c = x["votacao"], x["contagem"]
            b = x is tb
            s, sn = (st["celb"], st["numb"]) if b else (st["cel"], st["num"])
            if x.get("simbolica"):
                spans.append(i)
                linhas.append([Paragraph(_p(rotulo_curto(v)), s), Paragraph(_p(resultado_curto(v)), s),
                               Paragraph("<i>simbólica</i>", sn), "", ""])
                continue
            linhas.append([Paragraph(_p(rotulo_curto(v)), s), Paragraph(_p(resultado_curto(v)), s),
                           Paragraph(str(c["SIM"]), sn), Paragraph(str(c["NÃO"]), sn),
                           Paragraph(str(c.get("ABSTENÇÃO") or 0), sn)])
        w = [0, 40 * mm, 16 * mm, 16 * mm, 16 * mm]
        w[0] = larg - sum(w)
        t = Table(linhas, colWidths=w, repeatRows=1)
        estilo = [("BACKGROUND", (0, 0), (-1, 0), AZUL), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                  ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                  ("LEFTPADDING", (0, 0), (-1, -1), 6), ("LINEBELOW", (0, -1), (-1, -1), 0.6, AZUL)]
        estilo += [("BACKGROUND", (0, i), (-1, i), ZEBRA) for i in range(1, len(linhas)) if i % 2 == 0]
        estilo += [("SPAN", (2, i), (4, i)) for i in spans]
        t.setStyle(TableStyle(estilo))
        el += [t, Spacer(1, 5 * mm)]
    else:
        el.append(Paragraph("O painel não tem votação desta proposição no Plenário (no período).", st["corpo"]))

    if tb and not tb.get("simbolica") and frase_bancadas(tb):
        el += [Paragraph(f"<b>Bancadas no texto-base.</b> {frase_bancadas(tb)}", st["corpo"]), Spacer(1, 3 * mm)]
    saldo = frase_destaques(vots)
    if saldo:
        el += [Paragraph(f"<b>Saldo dos destaques.</b> {saldo}", st["corpo"]), Spacer(1, 3 * mm)]
    return el


def _fonte(st, agora):
    return [Spacer(1, 2 * mm),
            Paragraph(f"Fonte: relatório da proposição, Painel da Câmara dos Deputados, {agora:%d/%m/%Y} às "
                      f"{agora:%H:%M}" + (f" · versão {_versao()}" if _versao() else "") + ".", st["fonte"])]


def _versao():
    from agenda_pdf import VERSAO
    return VERSAO


def _doc(buf, titulo):
    return SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                             bottomMargin=16 * mm, title=titulo)


def _topo():
    logos = _imagens_logos()

    def topo(c, _doc):
        """Logos da Oposição e da Minoria: dois quadrinhos separados, pequenos, no alto à direita."""
        if not logos:
            return
        larg_p, alt_p = A4
        h_card, pad, gap = 11 * mm, 1.4 * mm, 2.5 * mm
        x, alto = larg_p - 18 * mm, alt_p - 12 * mm
        c.saveState()
        c.setFillColor(colors.white)
        c.setStrokeColor(colors.HexColor("#d6dee8"))
        c.setLineWidth(0.6)
        for img in reversed(logos):
            iw, ih = img.getSize()
            h = h_card - 2 * pad
            w = h * iw / ih
            x -= w + 2 * pad
            c.roundRect(x, alto - h_card, w + 2 * pad, h_card, 1.5 * mm, stroke=1, fill=1)
            c.drawImage(img, x + pad, alto - h_card + pad, w, h, mask="auto")
            x -= gap
        c.restoreState()
    return topo


def gerar(d, agora=None):
    """Uma matéria."""
    agora = agora or _agora_br()
    st, larg, buf = _estilos(), A4[0] - 36 * mm, io.BytesIO()
    el = _elementos(d, st, larg) + _fonte(st, agora)
    topo = _topo()
    _doc(buf, f"Resumo das votações — {d['ident']}").build(el, onFirstPage=topo, onLaterPages=topo)
    return buf.getvalue()


def intervalo_extenso(a, b):
    """(17/11, 21/11/2026) -> '17 A 21 DE NOVEMBRO DE 2026'; um dia só -> '17 DE NOVEMBRO DE 2026'."""
    a, b = (a, b) if a and b else (a or b, a or b)
    if not a:
        return ""
    a, b = min(a, b), max(a, b)
    mes = lambda d: MESES[d.month - 1]  # noqa: E731
    if a == b:
        txt = f"{a.day} de {mes(a)} de {a.year}"
    elif (a.year, a.month) == (b.year, b.month):
        txt = f"{a.day} a {b.day} de {mes(b)} de {b.year}"
    elif a.year == b.year:
        txt = f"{a.day} de {mes(a)} a {b.day} de {mes(b)} de {b.year}"
    else:
        txt = f"{a.day} de {mes(a)} de {a.year} a {b.day} de {mes(b)} de {b.year}"
    return txt.upper()


def _decisiva(vots):
    """A votação que diz se a matéria foi aprovada: o texto-base ou, sem ele no período, a redação final."""
    tb = texto_base(vots)
    if tb:
        return tb
    return next((x for x in vots if x["votacao"].get("tipo_etapa") == "Redação final"), None)


_ETAPAS_DA_PROPOSICAO = {"Texto principal", "Substitutivo", "1º turno", "2º turno", "Parecer", "Redação final"}


def _sobre_a_proposicao(x):
    """Votação da proposição em si (texto, substitutivo, turnos, redação final), e não de requerimento,
    destaque ou emenda."""
    t = x["votacao"].get("tipo_etapa")
    if t in ("Subemenda", "Emenda aglutinativa"):
        return "substitutiv" in _plano(x["votacao"].get("descricao_votacao"))
    return t in _ETAPAS_DA_PROPOSICAO


def balanco(lista):
    """Números do período para o topo do relatório."""
    b = {"materias": len(lista), "apr_nominal": 0, "apr_simbolica": 0, "rejeitadas": 0, "urgencias": 0, "outras": 0,
         "vot_nominais": 0, "vot_simbolicas": 0, "outras_nominais": 0, "nominais_acessorias": 0}
    for d in lista:
        vs = d["votacoes"]
        b["vot_simbolicas"] += sum(1 for x in vs if x.get("simbolica"))
        b["vot_nominais"] += sum(1 for x in vs if not x.get("simbolica"))
        x = _decisiva(vs)
        # votações nominais que não são a do texto-base que aprovou a matéria: requerimentos, destaques,
        # emendas, turnos seguintes...
        dec = x if x is not None and x["votacao"].get("aprovacao") and not x.get("simbolica") else None
        b["outras_nominais"] += sum(1 for y in vs if not y.get("simbolica") and y is not dec)
        # votações nominais que não são sobre a proposição em si: requerimentos, destaques, emendas...
        b["nominais_acessorias"] += sum(1 for y in vs if not y.get("simbolica") and not _sobre_a_proposicao(y))
        aprov = x["votacao"].get("aprovacao") if x else None
        if x is None or aprov is None:
            if any(y["votacao"].get("tipo_etapa") == "Urgência" and y["votacao"].get("aprovacao") for y in vs):
                b["urgencias"] += 1      # só a urgência no período: a matéria ainda vai ser votada
            else:
                b["outras"] += 1
        elif not aprov:
            b["rejeitadas"] += 1
        elif x.get("simbolica"):
            b["apr_simbolica"] += 1
        else:
            b["apr_nominal"] += 1
    return b


# ---------------- sumário do lote ----------------

def _resultado_sumario(vs):
    """'Aprovada (nominal)', 'Rejeitada (simbólica)' ou, sem texto-base/redação final, a última votação:
    'Urgência aprovada'."""
    x = _decisiva(vs)
    if x is not None and x["votacao"].get("aprovacao") is not None:
        r = "Aprovada" if x["votacao"]["aprovacao"] else "Rejeitada"
        return f"{r} ({'simbólica' if x.get('simbolica') else 'nominal'})"
    x = vs[-1] if vs else None
    if not x:
        return "—"
    tipo = x["votacao"].get("tipo_etapa") or "Votação"
    a = x["votacao"].get("aprovacao")
    if a is None:
        return tipo
    fem = tipo in _FEMININOS
    return f"{tipo} {('aprovada' if fem else 'aprovado') if a else ('rejeitada' if fem else 'rejeitado')}"


_FEMININOS = {"Urgência", "Retirada de pauta", "Redação final", "Emenda", "Emenda aglutinativa", "Subemenda",
              "Preferência", "Votação", "Votação por partes"}


def _datas_sumario(vs):
    ds = sorted({q.date() for q in (_quando(x["votacao"].get("data")) for x in vs) if q})
    if not ds:
        return "—"
    fmt = "%d/%m" if len({d.year for d in ds}) == 1 else "%d/%m/%Y"
    txt = [d.strftime(fmt) for d in ds]
    return txt[0] if len(txt) == 1 else ", ".join(txt[:-1]) + " e " + txt[-1]


def sumario_linhas(lista):
    """Uma linha por matéria do lote, na ordem do arquivo: proposição, ementa curta, datas e resultado."""
    out = []
    for i, d in enumerate(lista):
        em = " ".join((d.get("ementa") or "").split())     # ementa inteira, sem cortar
        res = _resultado_sumario(d["votacoes"])
        out.append({"ident": d["ident"], "chave": f"m{i}", "ementa": em, "datas": _datas_sumario(d["votacoes"]),
                    "resultado": res, "tipo": _tipo_resultado(res), "n": len(d["votacoes"])})
    return out


def _tipo_resultado(res):
    """Classe do resultado para a cor no sumário."""
    if res == "Aprovada (nominal)":
        return "nominal"
    if res == "Aprovada (simbólica)":
        return "simbolica"
    if res == "Urgência aprovada":
        return "urgencia"
    return None


# cores do resultado no sumário: urgência aprovada em azul; aprovada simbólica em verde; aprovada nominal em
# verde mais escuro
_COR_RESULTADO = {"urgencia": ("#1f5fbf", None), "simbolica": ("#22a05a", None), "nominal": ("#0b4f2a", None)}


def tabela_sumario(lista, larg, cor_cab, cor_link, zebra):
    """Sumário no começo do lote: cada proposição é um link para a matéria no arquivo."""
    cel = ParagraphStyle("sc", fontName="Helvetica", fontSize=8, leading=10, textColor=colors.HexColor("#1f2a33"))
    pq = ParagraphStyle("sp", fontName="Helvetica", fontSize=7, leading=8.6, textColor=CINZA)
    cab = ParagraphStyle("sh", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=colors.white)
    linhas = [[Paragraph(x, cab) for x in ("#", "Proposição", "Data(s)", "Resultado")]]
    fundos = []
    for n, r in enumerate(sumario_linhas(lista), 1):
        ident = f'<a href="#{r["chave"]}" color="{cor_link}"><b>{_p(r["ident"])}</b></a>'
        cor, fundo = _COR_RESULTADO.get(r["tipo"], (None, None))
        txt = _p(r["resultado"])
        if cor:
            txt = f'<font color="{cor}"><b>{txt}</b></font>'
        if fundo:
            fundos.append(("BACKGROUND", (3, n), (3, n), colors.HexColor(fundo)))
        linhas.append([Paragraph(str(n), pq),
                       [Paragraph(ident, cel)] + ([Paragraph(_p(r["ementa"]), pq)] if r["ementa"] else []),
                       Paragraph(_p(r["datas"]), cel), Paragraph(txt, cel)])
    w = [8 * mm, 0, 26 * mm, 38 * mm]
    w[1] = larg - sum(w)
    t = Table(linhas, colWidths=w, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), cor_cab), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("VALIGN", (2, 1), (3, -1), "MIDDLE"),      # data e resultado no meio da linha
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, zebra]),
                           ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                           ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)] + fundos))
    return t


def grade_cards(cels, larg, est_num, est_rot, fundo, fio, fio_larg, por_linha=4):
    """Cards do balanço em linhas de até `por_linha` (com 7 cards numa linha só as palavras quebravam)."""
    por_linha = len(cels) if len(cels) <= 5 else min(por_linha, len(cels))   # até 5 cabem numa linha
    linhas = []
    for i in range(0, len(cels), por_linha):
        lin = [[Paragraph(str(n), est_num), Paragraph(r, est_rot)] for n, r in cels[i:i + por_linha]]
        linhas.append(lin + [""] * (por_linha - len(lin)))
    t = Table(linhas, colWidths=[larg / por_linha] * por_linha)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), fundo), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LINEAFTER", (0, 0), (-2, -1), fio_larg, colors.white),
                           ("LINEBELOW", (0, 0), (-1, -2), fio_larg, colors.white),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                           ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    return t


def por_dia(lista):
    """[(dia, nº de proposições com votação nesse dia)], em ordem de data. Uma proposição votada em dois dias
    conta nos dois."""
    cont = {}
    for d in lista:
        for dia in {q.date() for q in (_quando(x["votacao"].get("data")) for x in d["votacoes"]) if q}:
            cont[dia] = cont.get(dia, 0) + 1
    return sorted(cont.items())


def frase_por_dia(lista):
    dias = por_dia(lista)
    if len(dias) < 2:
        return ""
    return "Proposições votadas por dia: " + " · ".join(
        f"{d:%d/%m} — {n}" for d, n in dias) + "."


def _plural(n, um, varios):
    return f"{n} {um if n == 1 else varios}"


def gerar_varios(lista, agora=None, aviso=None, inicio=None, fim=None):
    """Várias matérias no mesmo PDF, uma abaixo da outra (sem página própria), separadas por um fio,
    com o título "Resumo de Plenário" e o balanço do período no começo."""
    agora = agora or _agora_br()
    st, larg, buf = _estilos(compacto=True), A4[0] - 36 * mm, io.BytesIO()
    if not (inicio or fim):
        datas = [_quando(x["votacao"].get("data")) for d in lista for x in d["votacoes"]]
        datas = [x.date() for x in datas if x]
        inicio, fim = (min(datas), max(datas)) if datas else (None, None)
    periodo = intervalo_extenso(inicio, fim)
    el = [Paragraph("RESUMO DE PLENÁRIO", ParagraphStyle("rp", fontName="Helvetica-Bold", fontSize=26, leading=30,
                                                       textColor=AZUL)),
          Paragraph(periodo, ParagraphStyle("rpd", fontName="Helvetica-Bold", fontSize=13, leading=17,
                                            textColor=CINZA, spaceBefore=2)),
          Spacer(1, 5 * mm)]
    b = balanco(lista)
    cels = [(b["materias"], "proposições votadas"), (b["apr_nominal"], "aprovadas em votação nominal"),
            (b["apr_simbolica"], "aprovadas simbolicamente")]
    if b["rejeitadas"]:
        cels.append((b["rejeitadas"], "rejeitadas"))
    if b["urgencias"]:
        cels.append((b["urgencias"], "com urgência aprovada"))
    if b["nominais_acessorias"]:
        cels.append((b["nominais_acessorias"], "outras votações nominais (requerimentos, destaques, emendas...)"))
    num = ParagraphStyle("bn", fontName="Helvetica-Bold", fontSize=22, leading=26, textColor=AZUL)
    rot = ParagraphStyle("br", fontName="Helvetica", fontSize=8.5, leading=11, textColor=CINZA)
    t = grade_cards(cels, larg, num, rot, ZEBRA, None, 1.5)
    el += [t, Spacer(1, 2.5 * mm)]
    if frase_por_dia(lista):
        el += [Paragraph(frase_por_dia(lista), st["fonte"]), Spacer(1, 1.5 * mm)]
    el += [
           Paragraph(f"No período, {_plural(b['vot_nominais'], 'votação nominal', 'votações nominais')} e "
                     f"{_plural(b['vot_simbolicas'], 'votação simbólica', 'votações simbólicas')}. A matéria conta "
                     f"como aprovada pela votação do texto-base (ou, sem ela no período, da redação final).",
                     st["fonte"]),
           Spacer(1, 6 * mm), HRFlowable(width="100%", thickness=1.2, color=AZUL), Spacer(1, 5 * mm)]
    if aviso:
        el += [Paragraph(_p(aviso), st["corpo"]), Spacer(1, 4 * mm)]
    el += [Paragraph("<b>Sumário</b> — proposições votadas no período (toque na proposição para ir até ela)",
                     st["corpo"]), Spacer(1, 2 * mm), tabela_sumario(lista, larg, AZUL, "#1b3350", ZEBRA),
           Spacer(1, 6 * mm), HRFlowable(width="100%", thickness=1.2, color=AZUL), Spacer(1, 5 * mm)]
    for i, d in enumerate(lista):
        if i:
            el += [Spacer(1, 3 * mm), HRFlowable(width="100%", thickness=0.8, color=colors.HexColor("#c9d3df")),
                   Spacer(1, 4 * mm)]
        el += [CondPageBreak(70 * mm) if i else Spacer(0, 0), _Marcador(d["ident"], f"m{i}")] + _elementos(d, st, larg, compacto=True)
    el += _fonte(st, agora)
    topo = _topo()
    _doc(buf, f"Resumo de Plenário — {periodo.lower()}").build(el, onFirstPage=topo)      # logos só na 1ª página
    return buf.getvalue()
