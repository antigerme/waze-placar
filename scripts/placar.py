#!/usr/bin/env python3
"""Gera o placar dos editores de mapa do Waze no Brasil.

Sem banco, sem estado. Duas coletas ao vivo:

  1. os 28 quadros de ranking (nacional + 27 UFs), cada um nas três janelas da
     API, dizem quem são os editores e de onde;
  2. o perfil de cada um traz os últimos 91 dias de edições diárias.

A página resultante ordena por atividade recente, e não pelo acumulado da
carreira inteira — o acumulado premia quem já parou.

Uso:
    python3 scripts/placar.py --out /var/www/waze-placar/index.html
    python3 scripts/placar.py --sem-perfis        # rápido, só o ranking acumulado
    python3 scripts/placar.py --perfis perfis.jsonl   # reaproveita uma coleta
"""

import argparse
import datetime as dt
import json
import atexit
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pagina  # noqa: E402
import waze  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# Nomes que entram no placar mesmo sem aparecer em fonte nenhuma. É o recurso
# para quem reclama que não está na lista e nenhum caminho automático o achou.
# Mora fora do repositório, no servidor da cron, e é opcional: sem o arquivo a
# coleta segue sem lista manual.
LISTA_PADRAO = Path("/etc/waze-placar/incluir.txt")


def le_lista_manual(caminho: Path):
    """Um nome por linha; linha vazia e o que vem depois de # não contam.
    Arquivo ausente ou ilegível não derruba a coleta: só avisa."""
    try:
        texto = caminho.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        print("  aviso: não consegui ler {}: {}".format(caminho, exc),
              file=sys.stderr)
        return []
    out = []
    for linha in texto.splitlines():
        nome = linha.split("#", 1)[0].strip()
        if nome:
            out.append(nome)
    return out


def write_atomic(path: Path, text: str) -> None:
    """Publica a página de uma vez só, para nunca servir HTML pela metade.

    O temporário fica no mesmo diretório de propósito: um arquivo movido de
    /tmp carrega o rótulo SELinux de lá, e o httpd responderia 403 ao tentar
    servi-lo. O chmod é explícito porque a umask do cron pode ser restritiva.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        waze._unlink(tmp)
        raise


# O que dizer quando o Waze recusa a sessão. Antes daqui saía "sessão
# expirada, atualize os cookies", que manda reexportar — e reexportar não
# resolve quando o problema é outro. Medido neste projeto: o prazo do cookie
# pode estar a um mês de distância e o token já não valer; exportar de um
# navegador onde a conta não está logada agora produz um arquivo com a cara
# certa e uma sessão morta; e sessões diferentes coexistem, então a do servidor
# não morre porque alguém entrou no site por outro navegador.
SESSAO_RECUSADA = (
    "O Waze recusou a sessão. Isso não quer dizer que o cookie venceu — o prazo\n"
    "dele pode estar longe e a sessão já não valer.\n"
    "  - Exporte de um navegador com o waze.com aberto e logado AGORA.\n"
    "  - Confira que o arquivo tem o cookie _web_session de www.waze.com.\n"
    "  - Teste em um segundo, sem gastar uma coleta inteira:\n"
    "      python3 scripts/placar.py --cookies {} --conferir")


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cookies", default=os.environ.get(
        "WAZE_COOKIES", waze.DEFAULT_COOKIES),
        help="arquivo de cookies Netscape (padrão: {})".format(waze.DEFAULT_COOKIES))
    ap.add_argument("--out", default=str(ROOT / "placar.html"), help="HTML de saída")
    ap.add_argument("--perfis", help="JSONL de perfis já coletados, em vez de buscar")
    ap.add_argument("--sem-perfis", action="store_true", dest="sem_perfis",
                    help="pula os perfis; a página sai só com o ranking "
                         "acumulado, sem janelas nem painéis")
    ap.add_argument("--salvar-perfis", dest="salvar",
                    help="grava os perfis coletados neste JSONL")
    ap.add_argument("--limit", type=int, help="usa só os N maiores (para teste)")
    ap.add_argument("--allow-partial", action="store_true",
                    help="publica mesmo se algum ranking falhar")
    ap.add_argument("--nao-salvar-cookies", action="store_true",
                    dest="nao_salvar_cookies",
                    help="não regrava o arquivo de cookies com a sessão renovada")
    ap.add_argument("--sem-areas", action="store_true", dest="sem_areas",
                    help="pula áreas gerenciadas e edições recentes "
                         "(~600 requisições a menos)")
    ap.add_argument("--sem-grade", action="store_true", dest="sem_grade",
                    help="não varre o mapa atrás de editores fora do ranking "
                         "(a etapa mais longa depois dos perfis)")
    ap.add_argument("--lista", default=os.environ.get(
        "WAZE_PLACAR_LISTA", str(LISTA_PADRAO)),
                    help="arquivo com nomes que entram sempre, um por linha "
                         "(padrão: {}); se não existir, segue sem".format(LISTA_PADRAO))
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--conferir", action="store_true",
                    help="testa a sessão numa requisição e sai; não publica nada")
    args = ap.parse_args()

    inicio = time.time()
    opener = waze.load_opener(args.cookies)
    # A sessão é rolante: gravar o jar de volta é o que evita ter de reexportar
    # os cookies à mão. Vale mesmo se a coleta abortar no meio.
    if not args.nao_salvar_cookies:
        atexit.register(lambda: waze.salva_cookies(opener))

    if args.conferir:
        # uma requisição, resposta em segundos: serve para saber se vale a pena
        # disparar uma coleta de dezenas de minutos
        try:
            d = waze.fetch(opener, waze.LEADERBOARD,
                           {"lookbackPeriod": "ALL_TIME", "countryCode": "BR"},
                           "https://www.waze.com/leaderboard")
        except waze.SemPermissao as exc:
            sys.exit("{}\n{}".format(exc, SESSAO_RECUSADA.format(args.cookies)))
        print("sessão boa: o ranking respondeu com {} linhas".format(
            len(d.get("record") or [])), file=sys.stderr)
        return

    if not args.quiet:
        print("varrendo os rankings (28 por janela, 3 janelas)…", file=sys.stderr)
    try:
        editores, falhas, estat = waze.universo(opener, quiet=args.quiet)
    except waze.SemPermissao as exc:
        sys.exit("{}\n{}".format(exc, SESSAO_RECUSADA.format(args.cookies)))
    if falhas and not args.allow_partial:
        sys.exit(
            "{} ranking(s) não responderam: {}\nNada foi publicado — a página "
            "anterior continua no lugar. Use --allow-partial para publicar mesmo "
            "assim.".format(len(falhas), ", ".join(falhas)))
    if args.limit:
        editores = editores[:args.limit]
        # O painel de alcance compara o universo com o que entrou na página.
        # Com uma amostra ele descreveria uma coleta que não aconteceu — as
        # barras somariam milhares numa página de vinte linhas. Sem o campo,
        # o painel se omite.
        estat.pop("universo", None)

    ufs = {e["username"]: e["uf"] for e in editores}
    # Por onde cada um entrou, para descontar da fonte certa quem sair por não
    # ter edição nenhuma. Quem veio de ranking não leva marca.
    origem = {e["username"]: e.get("origem") for e in editores}

    if args.perfis:
        origem = Path(args.perfis)
        perfis = [json.loads(l) for l in origem.open(encoding="utf-8")]
        perfis = [p for p in perfis
                  if p["username"] in ufs and not p.get("foraDoPlacar")]
        if not args.quiet:
            print("{} perfis lidos de {}".format(len(perfis), args.perfis),
                  file=sys.stderr)
        # O vetor diário do perfil é ancorado no dia em que foi buscado, e a
        # página ancora no dia de hoje. Reusando um JSONL de ontem, o ritmo
        # semanal e as datas do calendário saem deslocados — sem erro nenhum,
        # só errados. Já enganou aqui: um arquivo de quatro dias trocou o fim
        # de semana de mais fraco para mais forte.
        atraso = (dt.date.today()
                  - dt.date.fromtimestamp(origem.stat().st_mtime)).days
        if atraso > 0:
            print("  aviso: {} tem {} dia(s). O ritmo semanal e o calendário "
                  "saem deslocados nesse tanto — serve para mexer no layout, "
                  "não para publicar.".format(args.perfis, atraso),
                  file=sys.stderr)
    elif args.sem_perfis:
        # Sem atividade diária: a página mostra só o acumulado.
        perfis = [{"username": e["username"], "level": e["level"],
                   "edits": e["edits"], "activity": [], "firstEditDate": None,
                   "menteesCount": 0} for e in editores]
    else:
        if not args.quiet:
            print("buscando {} perfis (~{:.0f} min)…".format(
                len(editores),
                len(editores) * ((waze.GAP_MIN + waze.GAP_MAX) / 2) / 60),
                file=sys.stderr)
        salvar = Path(args.salvar).open("w", encoding="utf-8") if args.salvar else None

        def grava(p):
            if salvar:
                salvar.write(json.dumps(p, ensure_ascii=False) + "\n")
                salvar.flush()

        try:
            perfis, barrado = waze.coleta_perfis(
                opener, [e["username"] for e in editores],
                quiet=args.quiet, on_result=grava)
        finally:
            if salvar:
                salvar.close()

        # O Descartes expira antes do /_user/api: dá para varrer os rankings e
        # ainda assim não conseguir um perfil. Publicar assim trocaria a página
        # de ontem por uma sem as abas de atividade, que é o conteúdo principal.
        if barrado and len(perfis) < len(editores) * 0.9:
            sys.exit(
                "só {} de {} perfis coletados antes do Descartes recusar a "
                "sessão.\nNada foi publicado — a página anterior continua no "
                "lugar. Atualize {} (o backend de perfis expira antes do de "
                "rankings).\nCom --sem-perfis a página sai, mas só com o "
                "ranking acumulado: sem janelas e sem painéis.".format(
                    len(perfis), len(editores), args.cookies))

    # Quem não teve perfil coletado ainda entra na página, só sem atividade.
    vistos = {p["username"] for p in perfis}
    for e in editores:
        if e["username"] not in vistos:
            perfis.append({"username": e["username"], "level": e["level"],
                           "edits": e["edits"], "activity": [],
                           "firstEditDate": None, "menteesCount": 0})

    # --- quem o ranking não mostra ------------------------------------------
    # O ranking do Waze ordena por pontos e corta num teto, então quem edita
    # muito e pontua pouco não aparece em quadro nenhum. Três caminhos trazem
    # essa gente de volta: a lista manual, o mapa e os afilhados. Todos exigem
    # o perfil — sem ele não há nada a mostrar —, então ficam de fora numa
    # coleta --sem-perfis. Cada um conta só quem ainda não estava, e conta pelo
    # perfil que chegou: o painel de alcance soma estas contagens ao universo.
    fora = {"listaManual": 0, "grade": 0, "afilhados": 0}
    estat.update({"listaManualFora": 0, "gradeForaDoRanking": 0,
                  "afilhadosForaDoRanking": 0, "gradeCaixas": 0,
                  "gradeRodadas": 0})

    def guarda(lista):
        """Os perfis de fora do ranking vão para o mesmo JSONL, senão o
        conferir.py compararia a página com uma coleta que não a gerou."""
        if args.salvar and lista:
            with Path(args.salvar).open("a", encoding="utf-8") as f:
                for x in lista:
                    f.write(json.dumps(x, ensure_ascii=False) + "\n")

    def ativo(p):
        return sum((p.get("activity") or [0])[:-1]) > 0

    def acrescenta(nomes, origem_fora, uf_de=None):
        """Busca o perfil de quem não está no universo e o põe lá."""
        nomes = sorted({n for n in nomes
                        if n not in ufs and not waze.conta_fora(n)})
        if not nomes:
            return []
        if not args.quiet:
            print("buscando {} perfis ({})…".format(len(nomes), origem_fora),
                  file=sys.stderr)
        achados, _ = waze.coleta_perfis(opener, nomes, quiet=True)
        for a in achados:
            ufs[a["username"]] = (uf_de or {}).get(a["username"])
            origem[a["username"]] = origem_fora
            perfis.append(a)
        fora[origem_fora] += len(achados)
        guarda(achados)
        return achados

    if not args.sem_perfis:
        manual = le_lista_manual(Path(args.lista)) if args.lista else []
        acrescenta(manual, "listaManual")

    transacoes = []
    com_transacoes = set()

    def busca_transacoes(alvos):
        alvos = [(u, uid) for u, uid in alvos if u not in com_transacoes]
        if not alvos:
            return []
        com_transacoes.update(u for u, _ in alvos)
        if not args.quiet:
            print("buscando edições recentes de {} editores…".format(len(alvos)),
                  file=sys.stderr)
        tx = waze.coleta_transacoes(opener, alvos, quiet=args.quiet)
        transacoes.extend(tx)
        return tx

    def ativos_de(lista):
        return [(p["username"], p.get("userId")) for p in lista
                if ativo(p) and p.get("userId")]

    if not args.sem_areas and not args.sem_perfis:
        tx = busca_transacoes(ativos_de(perfis))
        if not args.sem_grade:
            # O mapa, em volta de onde os editores conhecidos mexeram. A
            # segunda volta usa as edições de quem a primeira achou, para chegar
            # a cidade onde nenhum editor do ranking passou.
            desde = int((time.time() - pagina.JANELA * 86400) * 1000)
            visitadas = set()
            caixas = waze.celulas_das_transacoes(tx)
            for _ in range(waze.RODADAS_GRADE):
                caixas -= visitadas
                if not caixas:
                    break
                visitadas |= caixas
                estat["gradeRodadas"] += 1
                if not args.quiet:
                    print("varrendo o mapa em {} caixas…".format(len(caixas)),
                          file=sys.stderr)
                achados = waze.coleta_grade(opener, caixas, desde,
                                            quiet=args.quiet)
                for nome, a in achados.items():
                    if nome in ufs and not ufs[nome] and a["uf"]:
                        ufs[nome] = a["uf"]     # o mapa sabe a UF que faltava
                novos = {n: a for n, a in achados.items()
                         if n not in ufs and a["brasil"]}
                chegaram = acrescenta(novos, "grade",
                                      {n: a["uf"] for n, a in novos.items()})
                caixas = waze.celulas_das_transacoes(
                    busca_transacoes(ativos_de(chegaram)))
            estat["gradeCaixas"] = len(visitadas)

    # Afilhados citados que não estão no universo do placar. Sem eles a
    # comparação de mentoria mede só quem já apareceu num ranking, que é
    # justamente quem produziu — viés que inverteria a conclusão.
    extras = {}
    if not args.sem_perfis:
        # Primeiro a lista completa de afilhados, que o perfil corta em 10.
        mentores = [(p["username"], p.get("userId")) for p in perfis
                    if p.get("menteesCount") and p.get("userId")]
        if mentores:
            if not args.quiet:
                print("buscando afilhados de {} mentores…".format(len(mentores)),
                      file=sys.stderr)
            completos = waze.coleta_mentees(opener, mentores, quiet=args.quiet)
            for p in perfis:
                if p["username"] in completos:
                    p["mentees"] = completos[p["username"]]

        vistos_n = {p["username"] for p in perfis}
        faltam = sorted({m["username"] for p in perfis
                         for m in (p.get("mentees") or [])
                         if m.get("username") and m["username"] not in vistos_n})
        if faltam:
            if not args.quiet:
                print("buscando {} afilhados fora do universo…".format(len(faltam)),
                      file=sys.stderr)
            achados, _ = waze.coleta_perfis(opener, faltam, quiet=args.quiet)
            # Entram no placar os que já passaram do primeiro nível ou editaram
            # na janela; o resto fica só na comparação de mentoria. Sem o filtro
            # a lista enche de conta de primeiro nível que nunca voltou.
            for a in achados:
                if (a.get("level") or 0) >= pagina.AFILHADO_NIVEL_MIN or ativo(a):
                    ufs[a["username"]] = None
                    origem[a["username"]] = "afilhados"
                    perfis.append(a)
                    fora["afilhados"] += 1
                    guarda([a])
                else:
                    extras[a["username"]] = a
        if not args.sem_areas:
            busca_transacoes(ativos_de(perfis))

    # O placar é de quem edita: quem não tem edição nenhuma sai — conta criada
    # que nunca editou, o grosso dela da lista de novatos. Vai para `extras`, e
    # não some, porque a mentoria precisa dela: afilhado que nunca editou é
    # justamente o que a comparação mede. Cada um sai da contagem da fonte por
    # onde entrou, para o painel de alcance continuar fechando a conta.
    sairam = [p for p in perfis if waze.sem_edicao(p)]
    if sairam:
        nomes_sairam = {p["username"] for p in sairam}
        perfis = [p for p in perfis if p["username"] not in nomes_sairam]
        da_fonte = {"novatos": "novatosForaDoRanking",
                    "candidatos": "candidatosForaDoRanking"}
        for p in sairam:
            u = p["username"]
            extras[u] = p
            ufs.pop(u, None)
            o = origem.get(u)
            if o in fora:
                fora[o] -= 1
            else:
                if o in da_fonte:
                    estat[da_fonte[o]] -= 1
                if "universo" in estat:
                    estat["universo"] -= 1
        estat["candidatos"] = [c for c in estat.get("candidatos") or []
                               if c["username"] not in nomes_sairam]
        if not args.quiet:
            print("{} sem edição nenhuma ficaram fora do placar".format(
                len(sairam)), file=sys.stderr)

    # O JSONL foi escrito perfil a perfil, antes de a lista de afilhados ser
    # completada, e sem os afilhados que ficaram fora do placar. A mentoria da
    # página usa as duas coisas, então o conferir.py precisa delas para
    # refazer a conta. Os de fora vão marcados, e quem relê o arquivo os pula.
    if args.salvar and not args.sem_perfis:
        linhas = [json.dumps(p, ensure_ascii=False) for p in perfis]
        linhas += [json.dumps(dict(a, foraDoPlacar=True), ensure_ascii=False)
                   for a in extras.values()]
        write_atomic(Path(args.salvar), "\n".join(linhas) + "\n")

    estat["listaManualFora"] = fora["listaManual"]
    estat["gradeForaDoRanking"] = fora["grade"]
    estat["afilhadosForaDoRanking"] = fora["afilhados"]
    if "universo" in estat:
        estat["universo"] += sum(fora.values())

    # Áreas só dos ativos: o mapa é sobre quem cuida da região hoje, e são
    # ~165 requisições em vez de 2.200.
    areas = {}
    if not args.sem_areas:
        ativos = ativos_de(perfis)
        if ativos:
            if not args.quiet:
                print("buscando áreas de {} editores ativos…".format(len(ativos)),
                      file=sys.stderr)
            areas = waze.coleta_areas(opener, ativos, quiet=args.quiet)

    agora = dt.datetime.now().astimezone()
    dados = pagina.prepara(perfis, ufs, agora.strftime("%d/%m/%Y %H:%M %Z").strip(),
                           areas=areas, estat=estat, extras=extras,
                           transacoes=transacoes)

    out = Path(args.out)
    write_atomic(out, pagina.build_html(dados))

    r = dados["resumo"]
    print("\n{}  ({:.0f} KB, {:.0f} min)".format(
        out, out.stat().st_size / 1024, (time.time() - inicio) / 60),
        file=sys.stderr)
    print("  {} editores no histórico, {} ativos em 90 d, {} em 30 d".format(
        r["historico"], r["ativos90"], r["ativos30"]), file=sys.stderr)
    print("  {} edições em {} dias, {}% concentradas em {} pessoas".format(
        "{:,}".format(r["edicoes90"]).replace(",", "."), pagina.JANELA,
        "{:.1f}".format(r["concKpi"]).replace(".", ","), pagina.CONC_KPI),
        file=sys.stderr)


if __name__ == "__main__":
    main()
