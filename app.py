"""Painel da Câmara — Liderança da Oposição.  Flask + PostgreSQL (Railway)."""
import hashlib
import logging
import os
import re
import threading
import time
from datetime import date

from flask import (Flask, abort, jsonify, redirect, render_template, request, send_from_directory,
                   session, url_for)
from jinja2 import ChoiceLoader, FileSystemLoader

import auth
import metrics
import paineis
from db import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
RAIZ = os.path.dirname(os.path.abspath(__file__))
# static_folder=None: os arquivos estáticos são servidos pela rota /static abaixo, que aceita
# tanto a pasta static/ quanto arquivos soltos na raiz (upload pelo site do GitHub costuma achatar pastas)
app = Flask(__name__, static_folder=None)
app.jinja_loader = ChoiceLoader([FileSystemLoader(os.path.join(RAIZ, "templates")),
                                 FileSystemLoader(RAIZ)])

TEMPLATES = ("base.html", "_macros.html", "_selo.html", "login.html", "conta.html", "usuarios.html",
             "erro.html", "vazio.html", "perfil.html", "proposicoes.html", "cota.html", "votacoes.html",
             "orientacoes.html", "rankings.html", "meu.html", "meu_escolher.html", "plenario.html",
             "termometro.html", "termometro_ver.html", "termometro_dep.html")
ESTATICOS = ("style.css", "plenario.svg", "favicon.svg", "manifest.webmanifest", "sw.js",
             "icon-192.png", "icon-512.png", "apple-touch-icon.png")


def _achar(nome, pasta):
    for base in (os.path.join(RAIZ, pasta), RAIZ):
        if os.path.isfile(os.path.join(base, nome)):
            return base
    return None


_faltando = [t for t in TEMPLATES if not _achar(t, "templates")] + \
            [e for e in ESTATICOS if not _achar(e, "static")]
if _faltando:
    logging.error("ARQUIVOS FALTANDO NO DEPLOY: %s", ", ".join(_faltando))


@app.route("/static/<path:filename>")
def static(filename):
    nome = filename
    if nome not in ESTATICOS:          # só os arquivos do app — nunca expõe .py ou outros da raiz
        abort(404)
    base = _achar(nome, "static")
    if not base:
        abort(404)
    return send_from_directory(base, nome, max_age=3600)


# App instalável (PWA): manifest e service worker na raiz, para o escopo cobrir o site todo
@app.route("/manifest.webmanifest")
def manifest():
    base = _achar("manifest.webmanifest", "static")
    if not base:
        abort(404)
    return send_from_directory(base, "manifest.webmanifest", mimetype="application/manifest+json", max_age=3600)


@app.route("/sw.js")
def service_worker():
    base = _achar("sw.js", "static")
    if not base:
        abort(404)
    resp = send_from_directory(base, "sw.js", mimetype="application/javascript", max_age=0)
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp

init_db()
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024   # anexos (10 MB cada) e Regimento em PDF
auth.configurar(app)
import meu  # noqa: E402
import fotos  # noqa: E402
app.register_blueprint(meu.bp)
app.add_url_rule("/api/tarefas", "api_tarefas", meu.tarefas_api)          # aviso no Minha Pauta (chave TAREFAS_TOKEN)
import prelista  # noqa: E402
app.register_blueprint(prelista.bp)
app.register_blueprint(fotos.bp)
import ajuda  # noqa: E402
app.register_blueprint(ajuda.bp)
import termometro  # noqa: E402
app.register_blueprint(termometro.bp)
app.add_url_rule("/termometro", "termometro", termometro.pagina_lista)   # aba do menu
try:
    import selecao_ia  # noqa: E402
    selecao_ia.limpar_selecao_por_palavras()
    selecao_ia.devolver_abertas_pela_ia()            # abertas sozinhas pela IA voltam a pendentes de abertura
    import areas  # noqa: E402
    if os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("AUTO_CARGA") == "1":
        areas.classificar_em_segundo_plano()          # área das solicitações antigas
        import radar  # noqa: E402
        radar.reanalisar_em_segundo_plano()           # notícias relevantes recentes ganham as alternativas novas
except Exception:
    logging.getLogger(__name__).exception("limpeza da seleção da IA")

ABAS = [("perfil", "Perfil"), ("proposicoes", "Proposições"), ("cota", "Cota"),
        ("votacoes", "Votações"), ("orientacoes", "Orientações"), ("rankings", "Rankings"),
        ("plenario", "Plenário"), ("termometro", "Termômetro")]
ABAS_DEPUTADO = {"perfil", "proposicoes", "cota"}   # abas com seletor de deputado
ABAS_LIVRES = {"plenario", "termometro"}                        # abas que não usam os filtros de votação


@app.context_processor
def _ctx():
    return {"abas": ABAS, "abas_deputado": ABAS_DEPUTADO, "abas_livres": ABAS_LIVRES, "versao_css": _versao_css()}


def _versao_css():
    """Muda quando o style.css muda: força o navegador a baixar o arquivo novo em vez do guardado em cache."""
    global _VERSAO_CSS
    if _VERSAO_CSS is None:
        base = _achar("style.css", "static")
        try:
            with open(os.path.join(base, "style.css"), "rb") as f:
                _VERSAO_CSS = hashlib.md5(f.read()).hexdigest()[:10]
        except (OSError, TypeError):
            _VERSAO_CSS = "0"
    return _VERSAO_CSS


_VERSAO_CSS = None


def _contexto_filtros():
    f = metrics.Filtros.from_args(request.args)
    return f, metrics.opcoes_filtro()


# ---------------- filtros de template ----------------

@app.template_filter("pct")
def _fmt_pct(v):
    return "—" if v is None else f"{v:.1f}%".replace(".", ",")


@app.template_filter("data")
def _fmt_data(v):
    if not v:
        return ""
    s = str(v)
    return f"{s[8:10]}/{s[5:7]}/{s[0:4]}"


@app.template_filter("hora")
def _fmt_hora(v):
    s = str(v or "")
    return s[11:16] if len(s) >= 16 and s[11:16] != "00:00" else ""


@app.template_filter("brl")
def _fmt_brl(v, casas=2):
    if v is None:
        return "—"
    s = f"{v:,.{casas}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


@app.template_filter("zip_self")
def _zip_self(valores):
    """['PL', 'PEC'] → [('PL', 'PL'), ('PEC', 'PEC')] — opções (valor, texto) dos filtros múltiplos."""
    return [(v, v) for v in valores or []]


@app.template_filter("mil")
def _fmt_mil(v):
    return "—" if v is None else f"{v:,.0f}".replace(",", ".")


# ---------------- abas de votação ----------------

@app.route("/")
def index():
    return redirect(url_for("orientacoes"))


@app.route("/orientacoes")
def orientacoes():
    f, op = _contexto_filtros()
    return render_template(
        "orientacoes.html", aba="orientacoes", f=f, op=op,
        resumo=metrics.resumo(f),
        governismo=metrics.alinhamento("Governo", f),
        oposicionismo=metrics.alinhamento("Oposição", f),
        por_partido=metrics.alinhamento_agrupado("partido", f),
        por_uf=metrics.alinhamento_agrupado("uf", f),
        votacoes=metrics.votacoes_orientadas(f, 150))


@app.route("/rankings")
def rankings():
    f, op = _contexto_filtros()
    ano_ini = f.inicio.year if f.inicio else None
    ano_fim = f.fim.year if f.fim else None

    tipo_prop = "todas" if request.args.get("tipo_prop") == "todas" else "projetos"

    def _filtra(lista):
        return [r for r in lista if (not f.partido or r.get("partido") == f.partido)
                and (not f.uf or r.get("uf") == f.uf)]

    return render_template(
        "rankings.html", aba="rankings", f=f, op=op,
        participacao=metrics.participacao(f),
        oposicionismo=metrics.alinhamento("Oposição", f, minimo=10),
        governismo=metrics.alinhamento("Governo", f, minimo=10),
        fidelidade=[r for r in metrics.fidelidade(f) if r["total"] >= 10],
        projetos=_filtra(paineis.ranking_proposicoes(f.inicio, f.fim, so_projetos=tipo_prop == "projetos")),
        tipo_prop=tipo_prop,
        economia=_filtra(paineis.ranking_economia(ano_ini, ano_fim)))


# ---------------- votações ao vivo ----------------
# A coleta diária só traz as votações uma vez por dia. Ao abrir Votações com um período recente, o painel
# consulta a API da Câmara em segundo plano e grava só as votações do período; a página se recarrega
# sozinha quando aparece algo novo.
VOTACOES_AO_VIVO = os.environ.get("VOTACOES_AO_VIVO", "1") != "0"
AO_VIVO_DIAS = int(os.environ.get("VOTACOES_AO_VIVO_DIAS", "7"))          # só períodos que tocam a última semana
AO_VIVO_INTERVALO = int(os.environ.get("VOTACOES_AO_VIVO_INTERVALO", "60"))  # segundos entre consultas iguais
_ao_vivo = {}   # (inicio, fim) -> {"status": "rodando"|"pronto"|"erro", "quando": epoch, "novas": n}


def _janela_ao_vivo(f, hoje=None):
    """Trecho do filtro que vale conferir na API: a parte dele dentro dos últimos AO_VIVO_DIAS dias.
    Sem data no filtro: ontem e hoje (a sessão pode passar da meia-noite)."""
    from datetime import timedelta
    import collector
    hoje = hoje or collector.hoje_brasilia()
    if f.fim and f.fim < hoje - timedelta(days=AO_VIVO_DIAS):
        return None
    ini = max(f.inicio or hoje - timedelta(days=1), hoje - timedelta(days=AO_VIVO_DIAS))
    fim = min(f.fim or hoje, hoje)
    return (ini, fim) if ini <= fim else None


def _rodar_ao_vivo(chave):
    import collector
    try:
        n = collector.atualizar_votacoes_periodo(*chave)
        _ao_vivo[chave].update(status="pronto", novas=n)
    except Exception:
        logging.exception("falha na atualização ao vivo das votações")
        _ao_vivo[chave].update(status="erro")
    finally:
        paineis.limpar_cache()
        _coleta_lock.release()


def iniciar_ao_vivo(f):
    """Dispara a consulta à API para o período do filtro, se for recente e não tiver sido feita há pouco.
    Devolve a chave do período (para a página acompanhar) ou None."""
    if not VOTACOES_AO_VIVO:
        return None
    chave = _janela_ao_vivo(f)
    if not chave:
        return None
    est = _ao_vivo.get(chave)
    if est and (est["status"] == "rodando" or time.time() - est["quando"] < AO_VIVO_INTERVALO):
        return chave
    if not _coleta_lock.acquire(blocking=False):   # coleta geral em andamento: ela já traz as votações
        return None
    _ao_vivo[chave] = {"status": "rodando", "quando": time.time(), "novas": 0}
    threading.Thread(target=_rodar_ao_vivo, args=(chave,), daemon=True).start()
    return chave


@app.get("/api/votacoes/ao-vivo")
def votacoes_ao_vivo_status():
    from datetime import date
    try:
        chave = (date.fromisoformat(request.args.get("inicio", "")), date.fromisoformat(request.args.get("fim", "")))
    except ValueError:
        abort(400)
    est = _ao_vivo.get(chave) or {"status": "desconhecido", "novas": 0}
    return jsonify(status=est["status"], novas=est.get("novas", 0))


@app.route("/votacoes")
def votacoes():
    f, op = _contexto_filtros()
    ao_vivo = iniciar_ao_vivo(f)
    busca = (request.args.get("busca") or "").strip()
    lista = metrics.lista_votacoes(f, busca, limite=600, simbolicas=True)
    grupos = metrics.agrupar_votacoes(lista)
    vid = (request.args.get("id") or "").strip() or None
    if vid is None and grupos:
        vid = next((g["padrao"]["id"] for g in grupos if not g["padrao"]["secreta"]), grupos[0]["padrao"]["id"])
    det = (metrics.detalhe_votacao(vid) or metrics.detalhe_simbolica(vid)) if vid is not None else None
    etapas = metrics.votacoes_da_proposicao(det["votacao"], f) if det else []
    return render_template("votacoes.html", aba="votacoes", f=f, op=op, busca=busca,
                           lista=lista, grupos=grupos, det=det, vid=vid, etapas=etapas,
                           ao_vivo=ao_vivo, ao_vivo_status=(_ao_vivo.get(ao_vivo) or {}).get("status"))


# ---------------- abas por deputado ----------------

def _deputado_da_requisicao():
    lista = paineis.lista_deputados()
    pedido = request.args.get("deputado", type=int) or session.get("deputado")
    cod = paineis.escolher_deputado(pedido, lista)
    if cod:
        session["deputado"] = cod
    return cod, lista


def _data(v):
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


@app.route("/perfil")
def perfil():
    cod, lista = _deputado_da_requisicao()
    _, op = _contexto_filtros()
    if not cod:
        return render_template("vazio.html", aba="perfil", op=op, lista=lista)
    s = paineis.deputado(cod)
    return render_template(
        "perfil.html", aba="perfil", op=op, lista=lista, s=s, cod=cod,
        perfil=paineis.perfil(cod, historico=__import__("ex_deputados").eh_ex(cod)), ind=paineis.indicadores_deputado(cod),
        props=paineis.proposicoes(cod, limite=0), cota=paineis.cota_deputado(cod))


def _filtros_proposicoes():
    a = request.args
    lst = lambda k: [x for x in a.getlist(k) if x]            # noqa: E731 — seleção múltipla
    return {"papel": [x for x in lst("papel") if x in paineis.PAPEIS],
            "sigla": lst("sigla"), "situacao": lst("situacao"), "sit": lst("sit"),
            "regime": lst("regime"), "orgao": lst("orgao"), "ordem": a.get("ordem", ""),
            "inicio": _data(a.get("inicio")), "fim": _data(a.get("fim")),
            "busca": (a.get("busca") or "").strip()}


@app.route("/proposicoes")
def proposicoes():
    cod, lista = _deputado_da_requisicao()
    _, op = _contexto_filtros()
    if not cod:
        return render_template("vazio.html", aba="proposicoes", op=op, lista=lista)
    filtros = _filtros_proposicoes()
    props = paineis.proposicoes(cod, **filtros)
    import resumos
    if resumos.anexar(props["itens"]):          # adianta os resumos do recorte para o relatório
        resumos.gerar_em_segundo_plano(props["itens"])
    extras = []
    chave = paineis.papel_chave(filtros["papel"])
    if chave == "relator" and not any(filtros[k] for k in filtros if k not in ("papel", "ordem")):
        extras = paineis.relatorias_pauta_extras(cod, [p["id"] for p in props["itens"]])
    args_export = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in filtros.items() if v}
    return render_template(
        "proposicoes.html", aba="proposicoes", op=op, lista=lista, cod=cod,
        s=paineis.deputado(cod), fp=filtros, props=props, opc=paineis.opcoes_proposicoes(cod),
        papeis=paineis.PAPEIS_BASE, papel_sel=paineis.papeis_de(filtros["papel"]), papel_aba=chave,
        regimes=paineis.REGIMES, extras=extras, args_export=args_export)


@app.route("/proposicoes/exportar")
def proposicoes_exportar():
    """Mesma pesquisa da tela, sem limite de linhas, em Excel (padrão) ou CSV."""
    import exportar
    cod, _ = _deputado_da_requisicao()
    if not cod:
        abort(404)
    filtros = _filtros_proposicoes()
    s = paineis.deputado(cod) or {}
    props = paineis.proposicoes(cod, limite=None, **filtros)
    itens = props["itens"]
    import resumos
    import proposicoes_pdf
    alvo = itens[:proposicoes_pdf.LIMITE] if request.args.get("formato") == "pdf" else itens
    if resumos.anexar(alvo):                     # espera um pouco pelos resumos que faltam
        resumos.gerar(alvo, prazo=resumos.PRAZO_EXPORTACAO)
        resumos.anexar(alvo)
    extras = paineis.relatorias_pauta_extras(cod, [p["id"] for p in itens]) \
        if paineis.papel_chave(filtros["papel"]) == "relator" and request.args.get("pautas") == "1" else []
    nome = exportar.nome_arquivo(s.get("nome") or str(cod), paineis.papel_chave(filtros["papel"]))
    if request.args.get("formato") == "pdf":
        corpo = proposicoes_pdf.gerar(s, props, exportar.descricao_filtros(s, filtros, com_nome=False),
                                      paineis.papel_rotulo(filtros["papel"]), extras,
                                      relatoria=paineis.papel_chave(filtros["papel"]) == "relator")
        mime, ext = "application/pdf", "pdf"
    elif request.args.get("formato") == "csv":
        corpo, mime, ext = exportar.csv_bytes(itens, extras), "text/csv; charset=utf-8", "csv"
    else:
        corpo = exportar.xlsx_bytes(itens, extras, exportar.descricao_filtros(s, filtros))
        mime, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
    from flask import Response
    return Response(corpo, mimetype=mime,
                    headers={"Content-Disposition": f'attachment; filename="{nome}.{ext}"'})


@app.route("/proposicao/relatorio.pdf")
def proposicao_relatorio_pdf():
    """Relatório de uma proposição: ficha, votações do Plenário (orientações e votos por partido) e
    mudanças de situação. ?id=<proposição> ou ?vid=<votação> (abas Proposições e Votações)."""
    import proposicao_pdf
    from flask import Response
    pid = request.args.get("id", type=int)
    vid = (request.args.get("vid") or "").strip() or None
    d = proposicao_pdf.dados(pid, vid) if (pid or vid) else None
    if not d:
        abort(404)
    nome = re.sub(r"[^A-Za-z0-9]+", "-", d["ident"]).strip("-").lower() or "proposicao"
    if request.args.get("modo") == "sintetico":     # uma página: resumo das votações
        import sintese_pdf
        return Response(sintese_pdf.gerar(d), mimetype="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="resumo-{nome}.pdf"'})
    return Response(proposicao_pdf.gerar(d), mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="relatorio-{nome}.pdf"'})


# Relatório em lote gerado em segundo plano: com muitas matérias passa de um minuto e o navegador do celular
# desistia (HTTP 499 em 04/12/2026). O pedido espera até RELATORIO_ESPERA s; se não ficou pronto, devolve uma
# página "gerando..." que se recarrega sozinha até o PDF sair. Pedidos iguais em seguida reaproveitam o mesmo.
RELATORIO_ESPERA = float(os.environ.get("RELATORIO_ESPERA", "20"))
RELATORIO_VALIDADE = 180          # segundos que um PDF pronto serve para o mesmo pedido
_relatorios = {}                  # chave do pedido -> {"status", "quando", "pdf", "total", "n", "evento"}
_relatorios_lock = threading.Lock()


def _gerar_relatorio(chave, f, busca, modo):
    import lote_pdf
    job = _relatorios[chave]
    try:
        job["pdf"], job["total"], job["n"] = lote_pdf.gerar(f, busca, modo)
        job["status"] = "pronto"
    except Exception:
        logging.exception("falha ao gerar o relatório em lote")
        job["status"] = "erro"
    finally:
        job["quando"] = time.time()
        job["evento"].set()


@app.route("/votacoes/relatorio.pdf")
def votacoes_relatorio_pdf():
    """Relatório (completo ou sintético) de todas as matérias da lista filtrada da aba Votações,
    com as votações do período (nominais e simbólicas)."""
    from flask import Response
    f, _ = _contexto_filtros()
    busca = (request.args.get("busca") or "").strip()
    modo = "sintetico" if request.args.get("modo") == "sintetico" else "completo"
    chave = (f.inicio, f.fim, getattr(f, "sigla", ""), busca, modo)
    agora = time.time()
    with _relatorios_lock:
        for k in [k for k, j in _relatorios.items() if j["status"] != "rodando" and agora - j["quando"] > 600]:
            _relatorios.pop(k, None)
        job = _relatorios.get(chave)
        if not job or (job["status"] != "rodando" and agora - job["quando"] > RELATORIO_VALIDADE) \
                or job["status"] == "erro":
            job = _relatorios[chave] = {"status": "rodando", "quando": agora, "pdf": None, "total": 0, "n": 0,
                                        "evento": threading.Event()}
            threading.Thread(target=_gerar_relatorio, args=(chave, f, busca, modo), daemon=True).start()
    job["evento"].wait(RELATORIO_ESPERA)
    if job["status"] == "rodando":
        seg = int(time.time() - job["quando"])
        return Response(
            "<!doctype html><html lang=pt-br><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<meta http-equiv=refresh content=4><title>Gerando relatório…</title></head>"
            "<body style='font-family:system-ui,sans-serif;padding:32px;color:#1b3350'>"
            "<h2>Gerando o Resumo de Plenário…</h2>"
            f"<p>Há muitas matérias no período; o arquivo abre sozinho quando ficar pronto ({seg} s até agora).</p>"
            "<p style='color:#5f6b76'>Pode deixar esta aba aberta.</p></body></html>",
            mimetype="text/html", headers={"Cache-Control": "no-store"})
    if job["status"] == "erro":
        return Response("Não foi possível gerar o relatório agora. Tente de novo em instantes.", status=500,
                        mimetype="text/plain")
    pdf, total, n = job["pdf"], job["total"], job["n"]
    if not pdf:
        return Response("Nenhuma matéria com votação no Plenário para os filtros escolhidos.", status=404,
                        mimetype="text/plain")
    periodo = "-".join(x.isoformat() for x in (f.inicio, f.fim) if x)
    nome = f"votacoes-{'resumo' if modo == 'sintetico' else 'relatorio'}" + (f"-{periodo}" if periodo else "")
    return Response(pdf, mimetype="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{nome}.pdf"'})


@app.after_request
def _pdf_sempre_novo(resp):
    """PDFs gerados nunca vêm do cache: o celular (Chrome no Android) baixa o PDF e, com o mesmo nome de
    arquivo, reabria a versão antiga. Sem cache e com a hora no nome, cada geração é um arquivo novo."""
    if resp.mimetype == "application/pdf":
        resp.headers["Cache-Control"] = "no-store, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        cd = resp.headers.get("Content-Disposition") or ""
        m = re.search(r'filename="?([^";]+?)\.pdf"?', cd)
        if m:
            from datetime import datetime as _dt
            from zoneinfo import ZoneInfo
            agora = _dt.now(ZoneInfo("America/Sao_Paulo")).strftime("%Hh%M%S")
            novo = f"{m.group(1)}-{agora}.pdf"
            resp.headers["Content-Disposition"] = re.sub(r'filename="?[^";]+"?', f'filename="{novo}"', cd, count=1)
    return resp


@app.route("/cota")
def cota():
    cod, lista = _deputado_da_requisicao()
    _, op = _contexto_filtros()
    if not cod:
        return render_template("vazio.html", aba="cota", op=op, lista=lista)
    ano = request.args.get("ano", type=int)
    dados = paineis.cota_deputado(cod, ano, ano) if ano else paineis.cota_deputado(cod)
    todos_anos = paineis.cota_deputado(cod)["anos"]
    return render_template("cota.html", aba="cota", op=op, lista=lista, cod=cod,
                           c=dados, ano=ano, todos_anos=todos_anos)


# ---------------- Plenário (pauta do app Minha Pauta) ----------------

@app.route("/plenario", endpoint="plenario")
def plenario_pagina():
    import plenario
    _, op = _contexto_filtros()
    filtro = request.args.get("filtro", "")
    filtro = filtro if filtro in ("com_nota", "sem_nota") else ""
    evento = request.args.get("evento", type=int)
    return render_template("plenario.html", aba="plenario", op=op, filtro=filtro,
                           p=plenario.pauta(evento, filtro), recentes=plenario.pautas_recentes(),
                           configurado=plenario.configurado(), ultima_sync=plenario.ultima_sincronizacao(),
                           grupos=plenario.GRUPOS)


_plenario_lock = threading.Lock()


@app.post("/plenario/atualizar")
def plenario_atualizar():
    import plenario
    from flask import flash
    if not plenario.configurado():
        flash("Falta a variável MINHA_PAUTA_DATABASE_URL no Railway para ler o Minha Pauta.", "erro")
    elif _plenario_lock.acquire(blocking=False):
        try:
            n = plenario.sincronizar()
            flash(f"Pauta atualizada a partir do Minha Pauta ({n} sessão(ões) lidas).", "ok")
        except Exception as e:
            logging.exception("Plenário")
            flash(plenario.explicar_erro(e), "erro")
        finally:
            _plenario_lock.release()
    else:
        flash("Já há uma atualização em andamento.", "erro")
    return redirect(url_for("plenario", evento=request.args.get("evento") or None))



@app.template_filter("html_seguro")
def _html_seguro(v):
    import plenario
    return plenario.html_seguro(v)


# ---------------- coleta ----------------
_coleta_lock = threading.Lock()


def _rodar_coleta(fn, *a):
    try:
        fn(*a)
    except Exception:
        logging.exception("falha na coleta")
    finally:
        paineis.limpar_cache()
        _coleta_lock.release()


@app.post("/api/coletar")
def api_coletar():
    token = os.environ.get("COLETA_TOKEN")
    if not token or request.args.get("token") != token:
        abort(403)
    if not _coleta_lock.acquire(blocking=False):
        return jsonify(status="já existe uma coleta em andamento"), 409
    desde = request.args.get("desde")
    import collector
    threading.Thread(target=_rodar_coleta, daemon=True,
                     args=(collector.executar, _data(desde))).start()
    return jsonify(status="coleta iniciada", desde=desde or "rotina diária"), 202


def _carga_inicial_em_segundo_plano():
    """No primeiro deploy o banco está vazio: carrega a legislatura inteira sem travar o site."""
    if not _coleta_lock.acquire(blocking=False):
        return
    import collector
    threading.Thread(target=_rodar_coleta, daemon=True,
                     args=(collector.carga_inicial_se_vazio,)).start()


def precisa_atualizar(agora=None, ultima=None):
    """Atualiza uma vez por dia, a partir das 6h de Brasília, se a última coleta foi antes das 6h de hoje.
    (Antes valia "mais de 20h desde a última": o horário escorregava para a tarde e a coleta, que segura
    a trava por ~25 min, caía no meio da sessão e travava as consultas ao vivo das votações.)"""
    from datetime import datetime, timedelta, timezone
    brt = timezone(timedelta(hours=-3))
    agora = agora or datetime.now(brt)
    if agora.hour < 6:
        return False
    if ultima is None:
        ultima = metrics.opcoes_filtro().get("ultima_coleta")
    if not ultima:
        return True
    try:
        dt = datetime.fromisoformat(str(ultima))
    except ValueError:
        return True
    if dt.tzinfo is None:          # gravada no relógio do servidor (UTC no Railway)
        dt = dt.replace(tzinfo=timezone.utc)
    seis_horas = agora.replace(hour=6, minute=0, second=0, microsecond=0)
    return dt < seis_horas


def radar_se_preciso():
    """Radar do Meu Parlamentar a cada 2 horas, como o Monitor Legislativo (RADAR_HORAS; AUTO_RADAR=0 desliga)."""
    import radar
    if os.environ.get("AUTO_RADAR") == "0" or not radar.precisa_ciclo():
        return False
    radar.ciclo()
    return True


def agenda_proxima_se_preciso():
    """Agenda de hoje até 7 dias à frente a cada 30 minutos (AGENDA_MINUTOS; AUTO_AGENDA=0 desliga):
    traz sessões do Plenário convocadas depois da coleta diária e pautas que mudam durante o dia."""
    import coleta_meu
    if os.environ.get("AUTO_AGENDA") == "0" or not coleta_meu.precisa_agenda_proxima():
        return False
    coleta_meu.atualizar_agenda_proxima()
    return True


def plenario_se_preciso():
    """Cópia da pauta do Minha Pauta a cada 30 minutos (PLENARIO_MINUTOS)."""
    import plenario
    if not plenario.precisa_sincronizar() or not _plenario_lock.acquire(blocking=False):
        return False
    try:
        plenario.sincronizar()
    finally:
        _plenario_lock.release()
    return True


def _agendador_diario():
    """Dispensa o serviço de cron: o próprio app atualiza os dados uma vez por dia."""
    import time
    import collector
    time.sleep(120)  # deixa o boot e a carga inicial começarem primeiro
    while True:
        try:
            if precisa_atualizar() and _coleta_lock.acquire(blocking=False):
                logging.info("atualização diária iniciada")
                _rodar_coleta(collector.executar)
        except Exception:
            logging.exception("agendador diário")
        try:
            radar_se_preciso()
        except Exception:
            logging.exception("radar de notícias")
        try:
            plenario_se_preciso()
        except Exception:
            logging.exception("Plenário")
        time.sleep(10 * 60)


def _agendador_agenda():
    """Laço próprio para a agenda dos próximos dias: a coleta diária (horas) não a segura."""
    import time
    time.sleep(90)
    while True:
        try:
            agenda_proxima_se_preciso()
        except Exception:
            logging.exception("agenda dos próximos dias")
        time.sleep(5 * 60)


# Só roda no Railway (ou com AUTO_CARGA=1 local). Desligue com AUTO_CARGA=0 / AUTO_COLETA=0.
if os.environ.get("AUTO_CARGA") != "0" and (os.environ.get("RAILWAY_ENVIRONMENT")
                                             or os.environ.get("AUTO_CARGA") == "1"):
    _carga_inicial_em_segundo_plano()
    import usuarios_mp  # noqa: E402
    threading.Thread(target=usuarios_mp.importar_se_preciso, daemon=True).start()   # usuários do Minha Pauta (1x)
    import clipping_auto  # noqa: E402
    threading.Thread(target=clipping_auto.carga_inicial_se_preciso, daemon=True).start()  # aprovações 7 dias (1x)
    threading.Thread(target=clipping_auto.carga_legislatura_ao_iniciar, daemon=True).start()  # desde fev/2023
    import ex_deputados  # noqa: E402
    ex_deputados.atualizar_em_segundo_plano()   # ex-deputados acompanhados (ex.: Subtenente Gonzaga, da Luísa)
    if os.environ.get("AUTO_COLETA") != "0":
        threading.Thread(target=_agendador_diario, daemon=True).start()
        threading.Thread(target=_agendador_agenda, daemon=True).start()


@app.get("/saude")
def saude():
    return jsonify(ok=True)


@app.errorhandler(403)
def _proibido(e):
    return render_template("erro.html", aba=None, codigo=403,
                           msg="Você não tem permissão para acessar esta página."), 403


@app.errorhandler(404)
def _nao_encontrado(e):
    return render_template("erro.html", aba=None, codigo=404, msg="Página não encontrada."), 404


if __name__ == "__main__":
    app.run(debug=True, port=int(os.environ.get("PORT", 5000)))
