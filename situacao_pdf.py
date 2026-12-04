"""Proposições do parlamentar por situação, em PDF (Meu Parlamentar · Notificações).

Uma situação ("Pronta para Pauta", "Aguardando Parecer"...) ou todas, agrupadas. Para cada proposição:
identificação, ementa, autoria (autor ou coautor), regime, onde está, relator e há quanto tempo está na
situação. Mesmo cabeçalho dos outros PDFs do Meu Parlamentar.
"""
import io
from datetime import date, datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, PageTemplate, Paragraph, Spacer, Table,
                                TableStyle)

from agenda_pdf import CASA, LINHA, META, OURO, TEXTO, _Numerado, _p, fazer_cabecalho, foto_redonda


def _data(v):
    try:
        return datetime.fromisoformat(str(v)[:10]).date()
    except (TypeError, ValueError):
        return None


def _desde(v, hoje):
    d = _data(v)
    if not d:
        return "—"
    dias = (hoje - d).days
    quando = d.strftime("%d/%m/%Y")
    if dias <= 0:
        return f"{quando}<br/>(hoje)"
    return f"{quando}<br/>({dias} dia{'s' if dias != 1 else ''})"


def agrupar(props):
    """[(situação, [proposições])], as situações com mais proposições primeiro; dentro, a mais antiga na
    situação primeiro (parada há mais tempo)."""
    g = {}
    for p in props:
        g.setdefault((p.get("situacao") or "Sem situação informada").strip(), []).append(p)
    for lst in g.values():
        lst.sort(key=lambda p: (_data(p.get("data_situacao")) or date.max, p.get("identificacao") or ""))
    return sorted(g.items(), key=lambda kv: (-len(kv[1]), kv[0]))


def gerar(parl, props, rotulo, agora=None):
    """props: dicts com identificacao, ementa, situacao, data_situacao, regime, orgao, principal, relator."""
    agora = agora or datetime.now()
    hoje = agora.date()
    cor, cor_esc, cor_cl = (colors.HexColor(CASA[k]) for k in ("cor", "cor_esc", "cor_cl"))
    nome = parl.get("nome") or ""
    sub = " · ".join(x for x in (parl.get("partido"), parl.get("uf"), CASA["nome"]) if x)
    cabecalho = fazer_cabecalho(nome, sub, foto_redonda(parl.get("foto")), rotulo, agora,
                                kicker="P R O P O S I Ç Õ E S   P O R   S I T U A Ç Ã O")
    st = {
        "sec": ParagraphStyle("sec", fontName="Helvetica-Bold", fontSize=14.5, leading=18, textColor=cor_esc),
        "secsub": ParagraphStyle("secsub", fontName="Helvetica", fontSize=10.5, leading=13.5, textColor=META),
        "cel": ParagraphStyle("cel", fontName="Helvetica", fontSize=8.8, leading=11.2, textColor=TEXTO),
        "celb": ParagraphStyle("celb", fontName="Helvetica-Bold", fontSize=9.5, leading=12, textColor=cor_esc),
        "pq": ParagraphStyle("pq", fontName="Helvetica", fontSize=8, leading=10.2, textColor=META),
        "cab": ParagraphStyle("cab", fontName="Helvetica-Bold", fontSize=8.5, leading=10.5, textColor=colors.white),
        "num": ParagraphStyle("num", fontName="Helvetica-Bold", fontSize=24, leading=28, textColor=cor_esc),
        "numrot": ParagraphStyle("numrot", fontName="Helvetica", fontSize=10, leading=13, textColor=META),
        "vazio": ParagraphStyle("vazio", fontName="Helvetica-Oblique", fontSize=11, leading=14, textColor=META),
        "lista": ParagraphStyle("lista", fontName="Helvetica", fontSize=9.5, leading=13, textColor=TEXTO),
    }
    buf = io.BytesIO()
    doc = BaseDocTemplate(buf, pagesize=A4, title=f"Proposições por situação – {nome}", author=CASA["painel"],
                          leftMargin=16 * mm, rightMargin=16 * mm, topMargin=20 * mm, bottomMargin=20 * mm)
    larg = A4[0] - 32 * mm
    doc.addPageTemplates([
        PageTemplate("primeira", [Frame(16 * mm, 20 * mm, larg, A4[1] - 20 * mm - 62 * mm, leftPadding=0,
                                        rightPadding=0, topPadding=0, bottomPadding=0)],
                     onPage=cabecalho, autoNextPageTemplate="demais"),
        PageTemplate("demais", [Frame(16 * mm, 20 * mm, larg, A4[1] - 20 * mm - 21 * mm, leftPadding=0,
                                      rightPadding=0, topPadding=0, bottomPadding=0)], onPage=cabecalho),
    ])
    grupos = agrupar(props)
    s = []
    n_aut = sum(1 for p in props if p.get("principal"))
    caixas = [(len(props), "proposições"), (len(grupos), "situação" if len(grupos) == 1 else "situações"),
              (n_aut, "de autoria"), (len(props) - n_aut, "em coautoria")]
    t = Table([[[Paragraph(str(n), st["num"]), Paragraph(r, st["numrot"])] for n, r in caixas]],
              colWidths=[larg / len(caixas)] * len(caixas))
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), cor_cl), ("LINEBELOW", (0, 0), (-1, -1), 2, OURO),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 7),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 7), ("LINEAFTER", (0, 0), (-2, -1), 4, colors.white)]))
    s += [t, Spacer(1, 5 * mm)]
    if not props:
        s.append(Paragraph("Nenhuma proposição em tramitação nesta situação.", st["vazio"]))
    elif len(grupos) > 1:      # índice das situações
        s += [Paragraph("Situações", st["sec"]), Spacer(1, 1.5 * mm),
              Paragraph(" · ".join(f"<b>{_p(sit)}</b> ({len(lst)})" for sit, lst in grupos), st["lista"]),
              Spacer(1, 5 * mm)]
    for sit, lst in grupos:
        s += [CondPageBreak(45 * mm), Paragraph(_p(sit), st["sec"]),
              Paragraph(f"{len(lst)} proposiç{'ões' if len(lst) != 1 else 'ão'} · a que está há mais tempo na "
                        f"situação vem primeiro", st["secsub"]), Spacer(1, 2 * mm)]
        linhas = [[Paragraph(x, st["cab"]) for x in ("Proposição", "Regime · onde está · relator", "Na situação desde")]]
        for p in lst:
            ident = _p(p.get("identificacao") or "")
            if p.get("url"):
                ident = f'<a href="{_p(p["url"])}" color="{CASA["cor_esc"]}">{ident}</a>'
            aut = "autor" if p.get("principal") else "coautor"
            em = _p(" ".join((p.get("ementa") or "").split()))
            onde = " · ".join(_p(x) for x in (p.get("regime"), p.get("orgao")) if x) or "—"
            rel = f"<br/>Relator: {_p(p['relator'])}" if p.get("relator") else ""
            linhas.append([[Paragraph(f"<b>{ident}</b> <font color='#5f6b76' size='7.5'>({aut})</font>", st["celb"]),
                            Paragraph(em, st["pq"])],
                           Paragraph(onde + rel, st["cel"]), Paragraph(_desde(p.get("data_situacao"), hoje), st["cel"])])
        w = [0, 48 * mm, 28 * mm]
        w[0] = larg - sum(w)
        tb = Table(linhas, colWidths=w, repeatRows=1)
        tb.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), cor_esc), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, cor_cl]),
                                ("LINEBELOW", (0, 1), (-1, -1), 0.4, LINHA),
                                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                                ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4)]))
        s += [tb, Spacer(1, 6 * mm)]
    doc.build(s, canvasmaker=_Numerado)
    return buf.getvalue()
