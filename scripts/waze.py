#!/usr/bin/env python3
"""Cliente da API do Waze: sessão, ritmo e as duas coletas.

Não tem CLI. É usado por placar.py (gera a página) e por perfis.py (coleta
avulsa para pesquisa).
"""

import gzip
import http.cookiejar
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
# Anotações via typing, e não list[...]/X | Y, para rodar no Python 3.6 que vem
# de fábrica no RHEL 8 — lá /usr/bin/python3 ainda é o 3.6.
from typing import Dict, List, Optional, Tuple

LEADERBOARD = "https://www.waze.com/_user/api/leaderboard"
PROFILE = "https://www.waze.com/Descartes/app/UserProfile/Profile"
# Profile é indiferente ao prefixo de ambiente; Areas NÃO é. Para editor
# brasileiro só row-Descartes ("rest of world") devolve os polígonos —
# Descartes e il-Descartes respondem 200 com managedAreas vazio.
AREAS = "https://www.waze.com/row-Descartes/app/UserProfile/Areas"
# O perfil trunca a lista de afilhados em 10; este endpoint devolve todos.
MENTEES = "https://www.waze.com/row-Descartes/app/Mentoring/Mentees"
# Lista nacional de quem começou a editar há pouco — idêntica seja qual for o
# mentor que consulta. É a única fonte de novatos: quem tem 3 edições não entra
# em ranking nenhum, então sem isto o funil de entrada some do placar.
# Não exige parâmetro: o HAR do botão "Buscar mais aprendizes" chama sem nada
# e devolve a mesma lista que passando userID.
NEW_EDITORS = "https://www.waze.com/row-Descartes/app/Mentoring/NewEditors"
# As últimas edições de cada editor, geolocalizadas. O parâmetro `till`, com o
# nextTransactionDate da página anterior, pagina — mas a resposta demora mais
# quanto mais fundo o cursor (docs/api-recon.md), então só se lê o topo. São
# TRANSACOES_POR_EDITOR e pronto, o que basta para os últimos dias.
TRANSACTIONS = "https://www.waze.com/row-Descartes/app/UserProfile/Transactions"
# Quantas a API devolve por editor. Está aqui, junto do endpoint, porque é fato
# da API — e a página cita o número ao explicar de onde vem o mapa de atividade.
TRANSACOES_POR_EDITOR = 10

# Quem o Waze considera candidato a subir de nível, com o progresso que ele
# mesmo calcula. Sem parâmetro nenhum, e o mundo inteiro em três requisições —
# só que brasileiro só aparece em row-Descartes-live. Note o sufixo `-live`,
# que não existe nos outros endpoints.
RANK_CANDIDATES = "https://www.waze.com/row-Descartes-live/app/info/rankCandidates"

# O mapa do WME por caixa: locais e segmentos, cada um com quem o editou por
# último e quando. É a única fonte que enxerga editor fora do ranking sem
# precisar saber o nome dele antes. Sem `venueLevel=4` volta 200 com zero
# locais, e sem `venueFilter` volta um subconjunto, os dois calados
# (docs/api-recon.md).
FEATURES = "https://www.waze.com/row-Descartes/app/Features"
# Lado da caixa, em graus. Acima disso o servidor troca de modo e devolve um
# subconjunto com status 200; até aqui a resposta é completa (medido no repo
# irmão waze-scripts). Uma caixa dessas tem uns 14 km de lado.
CELULA_GRADE = 0.125
# Tipos de via pedidos junto com os locais: os que o WME desenha no editor.
TIPOS_DE_VIA = "1,2,3,4,5,6,7,8,15,17,18,19,20,22"
# Contas automáticas que aparecem como último editor e não são gente. O nível 7
# (rank 6) já cobre Waze3rdParty, waze-maint-bot e WazeParking1; os "feeds"
# têm nível baixo e só saem pelo id ("matching feed 1" é nível 2, "evcs feed 1"
# nível 1). Os outros ids são os da lista de robôs do repo waze-scripts.
CONTAS_DE_SISTEMA = {1950995236, 1778360296, 338475699, 358739837, 361008095}
RANK_DE_SISTEMA = 6
# Contas que não entram no placar por nenhum caminho: nem ranking, nem novatos,
# nem candidatos, nem mapa, nem afilhados, nem lista manual. As `ign_` são de
# editores contratados pelo Waze num programa que acabou; na página de
# 10/12/2026 eram 21, todas sem edição nos 90 dias, algumas entre os maiores
# totais históricos. Comparado sem caixa, porque o nome vem como cada fonte
# devolve.
PREFIXOS_FORA = ("ign_",)
# O mapa só traz editor do nível 2 para cima (rank 1). Abaixo disso quase todo
# nome é de quem mal editou: numa amostra de 107 caixas, 456 dos 607 nomes
# novos eram de nível 1, e só 43 deles com dez edições ou mais na janela. Cada
# nome custa um perfil, e quem acabou de chegar já vem pela lista de novatos.
RANK_MIN_GRADE = 1
# Quantas voltas pela grade: a primeira em volta das edições dos editores já
# conhecidos, a segunda em volta das de quem a primeira achou. Cada volta a
# mais custa uma caixa por cidade nova e um perfil por editor novo.
RODADAS_GRADE = 2

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

DEFAULT_COOKIES = "/tmp/cookies.txt"

# As únicas três janelas que o servidor honra. Qualquer outro valor volta como
# ALL_TIME com status 200, sem erro — por isso o enum é fixo aqui.
PERIODS = ("ALL_TIME", "PAST_MONTH", "PAST_WEEK")

UFS = [
    "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS",
    "MT", "PA", "PB", "PE", "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC",
    "SE", "SP", "TO",
]

# O rankCandidates devolve o estado por extenso, e não em ISO 3166-2 como o
# ranking. Sem este mapa aqueles editores entrariam no placar sem UF.
ESTADOS = {
    "Acre": "AC", "Alagoas": "AL", "Amapá": "AP", "Amazonas": "AM",
    "Bahia": "BA", "Ceará": "CE", "Distrito Federal": "DF",
    "Espírito Santo": "ES", "Goiás": "GO", "Maranhão": "MA",
    "Mato Grosso": "MT", "Mato Grosso do Sul": "MS", "Minas Gerais": "MG",
    "Paraná": "PR", "Paraíba": "PB", "Pará": "PA", "Pernambuco": "PE",
    "Piauí": "PI", "Rio Grande do Norte": "RN", "Rio Grande do Sul": "RS",
    "Rio de Janeiro": "RJ", "Rondônia": "RO", "Roraima": "RR",
    "Santa Catarina": "SC", "Sergipe": "SE", "São Paulo": "SP",
    "Tocantins": "TO",
}

WORKERS = 3
# Ritmo global com jitter: um pedido a cada 0,45–1,15 s no conjunto, e não por
# worker, para o tráfego agregado nunca virar cadência fixa.
GAP_MIN = 0.45
GAP_MAX = 1.15

_gate = threading.Lock()
_next_at = [0.0]


class SemPermissao(Exception):
    """401/403 — a sessão não vale para este endpoint.

    Não é a mesma coisa para todo mundo: o backend Descartes, que serve os
    perfis, expira antes do /_user/api que serve os rankings, e responde
    "This operation is not allowed by guest user". Dá para o placar continuar
    válido enquanto os perfis já não são acessíveis, então quem chama decide o
    que fazer.
    """


def wait_turn():
    with _gate:
        now = time.monotonic()
        start = max(now, _next_at[0])
        _next_at[0] = start + random.uniform(GAP_MIN, GAP_MAX)
    delay = start - now
    if delay > 0:
        time.sleep(delay)


def _unlink(path):
    """Path.unlink(missing_ok=...) só chegou no 3.8."""
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def load_opener(cookie_path: str) -> urllib.request.OpenerDirector:
    """Abre a sessão a partir de um arquivo de cookies no formato Netscape."""
    path = Path(cookie_path)
    if not path.exists():
        sys.exit("{}: arquivo de cookies não encontrado.".format(cookie_path))

    jar = http.cookiejar.MozillaCookieJar()
    # MozillaCookieJar ignora as linhas "#HttpOnly_" que o curl escreve.
    cleaned = "\n".join(
        line[len("#HttpOnly_"):] if line.startswith("#HttpOnly_") else line
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
    )
    tmp = Path(os.environ.get("TMPDIR", "/tmp")) / ".waze-cookies-{}".format(os.getpid())
    try:
        tmp.write_text(cleaned + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        jar.load(str(tmp), ignore_discard=True, ignore_expires=True)
    finally:
        _unlink(tmp)

    if not any(c.name == "_web_session" for c in jar):
        sys.exit(
            "{}: não achei o cookie _web_session de www.waze.com. "
            "Exporte os cookies com a sessão do waze.com aberta.".format(cookie_path)
        )
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.waze_jar = jar
    op.waze_cookies = Path(cookie_path)
    op.waze_sessao = _sessao(jar)
    return op


def _sessao(jar) -> Optional[str]:
    for c in jar:
        if c.name == "_web_session":
            return c.value
    return None


def salva_cookies(opener) -> bool:
    """Grava o jar de volta no arquivo, para a sessão renovada sobreviver.

    O Waze responde os perfis com Set-Cookie de _web_session: a sessão é
    rolante. Sem gravar, toda execução parte do cookie exportado à mão e a
    sessão envelhece até morrer — que é o motivo de precisar reexportar.

    Escreve num temporário e renomeia por cima, com modo 0600: uma queda no
    meio da gravação não pode deixar o arquivo de credencial pela metade.
    """
    jar = getattr(opener, "waze_jar", None)
    destino = getattr(opener, "waze_cookies", None)
    if jar is None or destino is None:
        return False
    if _sessao(jar) == getattr(opener, "waze_sessao", None):
        return False                      # nada renovou; não mexe no arquivo

    tmp = destino.with_name("." + destino.name + ".tmp")
    try:
        jar.save(str(tmp), ignore_discard=True, ignore_expires=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, destino)
        return True
    except OSError as exc:
        # Cookie não gravado não invalida a coleta — só avisa e segue.
        print("  aviso: não consegui gravar {}: {}".format(destino, exc),
              file=sys.stderr)
        _unlink(tmp)
        return False


def fetch(opener, url: str, params: dict, referer: str,
          attempts: int = 3) -> Optional[dict]:
    """Um GET com throttle, jitter e backoff. None = desistiu."""
    full = url + "?" + urllib.parse.urlencode(params)
    for attempt in range(attempts):
        wait_turn()
        req = urllib.request.Request(full, headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Referer": referer,
        })
        try:
            with opener.open(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise SemPermissao("HTTP {} em {}".format(exc.code, url))
            # 500 é o que o Waze devolve para usuário inexistente; não insiste.
            if exc.code == 500:
                return None
            if attempt == attempts - 1:
                return None
            time.sleep((2 ** attempt) + random.random())
        # OSError cobre URLError, socket.timeout e queda de conexão. No 3.6
        # socket.timeout ainda não é TimeoutError, então OSError é o que
        # funciona em todas as versões.
        except (OSError, json.JSONDecodeError):
            if attempt == attempts - 1:
                return None
            time.sleep((2 ** attempt) + random.random())
    return None


# ------------------------------------------------------------------- placar

def coleta_placar(opener, period="ALL_TIME", quiet=False,
                  stats=None) -> Tuple[List[dict], List[str]]:
    """Varre o ranking nacional e os 27 estaduais.

    Os rankings estaduais são mutuamente exclusivos, então a UF de cada editor
    sai de graça. Devolve os editores e os rankings que não responderam.
    """
    boards = [None] + UFS
    editores = {}       # type: Dict[str, dict]
    falhas = []         # type: List[str]
    lock = threading.Lock()
    feitos = [0]

    def work(uf):
        params = {"lookbackPeriod": period, "countryCode": "BR",
                  "show_editor_levels": "true"}
        if uf:
            params["stateCode"] = "BR-" + uf
        data = fetch(opener, LEADERBOARD, params,
                     "https://www.waze.com/leaderboard")
        if data is None:
            with lock:
                falhas.append("{}/{}".format(period, uf or "BR"))
                feitos[0] += 1
            return
        rows = data.get("record") or []
        with lock:
            for raw in rows:
                # fora antes das contagens: elas também vão para a página
                if conta_fora(raw.get("username")):
                    continue
                uid = raw.get("userId")
                edits = int(raw.get("mapEditCount") or 0)
                if stats is not None:
                    stats["linhas"] = stats.get("linhas", 0) + 1
                    if edits <= 0:
                        stats["semEdicao"] = stats.get("semEdicao", 0) + 1
                if not uid or edits <= 0:
                    continue
                cur = editores.setdefault(uid, {
                    "userId": uid,
                    "username": raw.get("username") or "?",
                    # `level` some do registro de quem nunca editou.
                    "level": int(raw["level"]) if raw.get("level") else None,
                    "edits": edits,
                    "points": int(raw.get("points") or 0),
                    "uf": None,
                })
                cur["edits"] = max(cur["edits"], edits)
                if uf:
                    cur["uf"] = uf
            feitos[0] += 1
            if not quiet:
                print("  [{:2d}/{}] {:<10} {:<3} linhas={:3d} editores={}".format(
                    feitos[0], len(boards), period, uf or "BR", len(rows),
                    len(editores)), file=sys.stderr)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, boards))

    ranked = sorted(editores.values(), key=lambda r: -r["edits"])
    return ranked, falhas


def universo(opener, quiet=False) -> Tuple[List[dict], List[str]]:
    """Junta as três janelas para montar a lista de editores.

    Só a varredura ALL_TIME não basta: ela ordena por pontos acumulados e corta
    em 500, então quem edita muito hoje mas tem pouco ponto de histórico fica de
    fora. Medido: 40% dos editores ativos nos rankings PAST_WEEK/PAST_MONTH não
    apareciam na varredura ALL_TIME — inclusive gente com 15 mil edições no mês.

    Custa 56 requisições a mais, contra os ~30 min da coleta de perfis.
    """
    juntos = {}                      # type: Dict[str, dict]
    falhas = []                      # type: List[str]
    porperiodo = {}                  # type: Dict[str, set]
    janelas = {"linhas": 0, "semEdicao": 0}
    for periodo in PERIODS:
        if not quiet:
            print("  varrendo {}…".format(periodo), file=sys.stderr)
        st = janelas if periodo != "ALL_TIME" else None
        rows, f = coleta_placar(opener, periodo, quiet=True, stats=st)
        falhas += f
        porperiodo[periodo] = {r["username"] for r in rows}
        for r in rows:
            cur = juntos.get(r["username"])
            if cur is None:
                # `edits` da janela não serve como total; o perfil corrige depois.
                juntos[r["username"]] = dict(r, edits=r["edits"] if
                                             periodo == "ALL_TIME" else 0)
            else:
                if periodo == "ALL_TIME":
                    cur["edits"] = max(cur["edits"], r["edits"])
                cur["uf"] = cur["uf"] or r["uf"]
                cur["level"] = cur["level"] or r["level"]
    # Duas medidas que a página usa para não precisar afirmar nada de cor:
    # quanto o ranking histórico sozinho deixaria de fora, e que fatia das
    # linhas dos rankings de janela é de gente que não editou no período.
    novatos = coleta_novatos(opener, quiet=quiet)
    novos_nomes = set()
    for n in novatos:
        if n["username"] in juntos:
            continue
        novos_nomes.add(n["username"])
        juntos[n["username"]] = {
            "userId": str(n["userId"]) if n["userId"] else None,
            "username": n["username"], "level": n["level"],
            "edits": n["edits"], "points": 0, "uf": None,
            "origem": "novatos",
        }

    # Candidatos a subir de nível. A maior parte não aparece em ranking nenhum:
    # são de nível baixo, e o ranking corta por pontos. Entram no universo pelo
    # mesmo motivo dos novatos — sem eles o placar não enxerga essa gente.
    candidatos, omitidos = coleta_candidatos(opener, quiet=quiet)
    cand_fora = set()
    for c in candidatos:
        cur = juntos.get(c["username"])
        if cur is None:
            cand_fora.add(c["username"])
            juntos[c["username"]] = {
                "userId": None, "username": c["username"], "level": c["level"],
                "edits": c["edits"], "points": 0, "uf": c["uf"],
                "origem": "candidatos",
            }
        else:
            # o candidato traz UF por extenso onde o ranking não deu nenhuma
            cur["uf"] = cur["uf"] or c["uf"]
            cur["level"] = cur["level"] or c["level"]

    historico = porperiodo.get("ALL_TIME", set())
    ativos = set()
    for pp in PERIODS:
        if pp != "ALL_TIME":
            ativos |= porperiodo.get(pp, set())
    faltando = ativos - historico
    estat = {
        # O universo antes da coleta de perfis. A página compara com ele para
        # dizer quantos entraram por caminho que não é ranking; subtrair do
        # total de perfis daria errado, porque perfil que falhou some da conta.
        "universo": len(juntos),
        "ativosJanela": len(ativos),
        "foraDoHistorico": len(faltando),
        "foraPct": round(100 * len(faltando) / len(ativos)) if ativos else 0,
        "linhasJanela": janelas["linhas"],
        "semEdicaoPct": (round(100 * janelas["semEdicao"] / janelas["linhas"])
                         if janelas["linhas"] else 0),
        "novatosLista": len(novatos),
        "novatosForaDoRanking": len(novos_nomes),
        "candidatos": candidatos,
        "candidatosOmitidos": omitidos,
        "candidatosForaDoRanking": len(cand_fora),
    }
    ordenado = sorted(juntos.values(), key=lambda r: -r["edits"])
    return ordenado, falhas, estat


def conta_fora(nome) -> bool:
    """Se o nome é de conta que o placar deixa de fora (`PREFIXOS_FORA`).
    Todo caminho que põe gente no universo passa por aqui."""
    return isinstance(nome, str) and nome.lower().startswith(PREFIXOS_FORA)


# ------------------------------------------------------------------- perfis

def normaliza_perfil(username: str, d: dict) -> dict:
    """Achata o perfil. `count` de editsByType vem nulo com frequência."""
    tipos = {}
    for e in (d.get("editsByType") or []):
        v = e.get("value") or {}
        if isinstance(v.get("count"), int):
            tipos[e["key"]] = v["count"]
    return {
        "userId": d.get("userID"),
        "username": d.get("username") or username,
        # o perfil chama de rank o que o placar chama de level, menos 1
        "level": (d["rank"] + 1) if isinstance(d.get("rank"), int) else None,
        "edits": d.get("edits") or 0,
        "points": d.get("points") or 0,
        "firstEditDate": d.get("firstEditDate"),
        "isMentor": bool(d.get("isMentor")),
        "menteesCount": d.get("menteesCount") or 0,
        # A lista, e não só a contagem: é o que permite perguntar se apadrinhar
        # muda alguma coisa, cruzando cada afilhado com a atividade dele.
        "mentees": [
            {"userId": m.get("userId"), "username": m.get("userName"),
             "level": (m["rank"] + 1) if isinstance(m.get("rank"), int) else None,
             "edits": m.get("edits") or 0,
             "desde": m.get("menteeStartDate")}
            for m in (d.get("mentees") or [])
            if m.get("userName") and not conta_fora(m.get("userName"))
        ],
        "editsByType": tipos,
        # índice 0 = 90 dias atrás, último = hoje (parcial)
        "activity": d.get("editingActivity") or [],
    }


def sem_edicao(p) -> bool:
    """Se o perfil tem total zero de edições e nada no vetor diário. A
    contagem por tipo não conta: há conta de nível 2 e 3 com total zero e
    contagem por tipo, e o dono do placar decidiu que essa sai também (a
    tabela a mostraria com total zero). O vetor fica de guarda: quem editou
    na janela não some por um total que o perfil devolveu zerado."""
    return not p.get("edits") and not any(p.get("activity") or [])


def coleta_perfil(opener, username: str) -> Optional[dict]:
    ref = "https://www.waze.com/user/editor/" + urllib.parse.quote(username)
    d = fetch(opener, PROFILE, {"username": username}, ref)
    return normaliza_perfil(username, d) if d else None


def coleta_areas(opener, alvos, quiet=False) -> Dict[str, list]:
    """Busca as áreas gerenciadas. `alvos` é uma lista de (username, userId).

    Só vale a pena para quem está ativo — são polígonos de gerência, e o mapa
    interessa por quem cuida da área hoje, não por quem cuidava em 2014.
    """
    out = {}                          # type: Dict[str, list]
    lock = threading.Lock()

    def work(par):
        username, uid = par
        if not uid:
            return
        ref = "https://www.waze.com/user/editor/" + urllib.parse.quote(username)
        try:
            d = fetch(opener, AREAS, {"userID": uid}, ref)
        except SemPermissao:
            return
        if not d:
            return
        pol = [a for a in (d.get("managedAreas") or [])
               if a.get("type") == "Polygon" and a.get("coordinates")]
        if pol:
            with lock:
                out[username] = pol

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, alvos))
    if not quiet:
        print("  áreas: {} de {} editores gerenciam alguma".format(
            len(out), len(alvos)), file=sys.stderr)
    return out


def coleta_novatos(opener, quiet=False) -> List[dict]:
    """Editores recém-chegados, que não aparecem em ranking por falta de pontos."""
    try:
        d = fetch(opener, NEW_EDITORS, {}, "https://www.waze.com/user/editor/")
    except SemPermissao:
        return []
    lista = d if isinstance(d, list) else []
    out = [{"username": x.get("userName"), "userId": x.get("userId"),
            "level": (x["rank"] + 1) if isinstance(x.get("rank"), int) else None,
            "edits": x.get("edits") or 0}
           for x in lista
           if x.get("userName") and not conta_fora(x.get("userName"))]
    if not quiet:
        print("  novatos: {} nomes".format(len(out)), file=sys.stderr)
    return out


def coleta_candidatos(opener, quiet=False) -> Tuple[List[dict], int]:
    """Quem está a caminho do próximo nível, com o progresso que o Waze calcula.

    `fracToNextRank` é razão contra um limiar: 1,0 é estar no limiar. Para quem
    sai do primeiro nível o limiar é fixo e a divisão devolve sempre o mesmo
    número; acima disso ele varia de pessoa para pessoa, e o que entra nessa
    conta não está no payload. Por isso a fração é repassada crua, sem virar
    "faltam N edições".

    `mapEditingBanned` e `rankLocked` vêm na resposta e **não são repassados**:
    são status disciplinar ou administrativo de gente identificável, e não
    entram em dataset nem na página. Quem tem qualquer um dos dois sai da lista
    inteira — não basta esconder o campo, porque estar numa lista de "prestes a
    subir de nível" já diria algo sobre quem está impedido de subir. Sobra só a
    contagem de quantos saíram, sem dizer quem nem por quê.
    """
    try:
        d = fetch(opener, RANK_CANDIDATES, {},
                  "https://www.waze.com/pt-BR/dashboard/editor")
    except SemPermissao:
        return [], 0
    out = []
    omitidos = 0
    for c in (d or {}).get("candidates") or []:
        if (c.get("countryName") != "Brazil" or not c.get("userName")
                or conta_fora(c["userName"])):
            continue
        if c.get("mapEditingBanned") or c.get("rankLocked"):
            omitidos += 1
            continue
        out.append({
            "username": c["userName"],
            # curRank é o nível menos 1, igual ao `rank` do perfil
            "level": (c["curRank"] + 1) if isinstance(c.get("curRank"), int) else None,
            "alvo": (c["candidateRank"] + 1)
                    if isinstance(c.get("candidateRank"), int) else None,
            "frac": c.get("fracToNextRank"),
            "edits": c.get("mapEditCount") or 0,
            "uf": ESTADOS.get(c.get("stateName") or ""),
        })
    if not quiet:
        print("  candidatos a subir de nível: {} ({} omitidos)".format(
            len(out), omitidos), file=sys.stderr)
    return out, omitidos


def coleta_transacoes(opener, alvos, quiet=False) -> List[dict]:
    """Onde cada editor mexeu por último. `alvos` é [(username, userId)].

    Diferente das áreas gerenciadas, que dizem onde a pessoa tem
    responsabilidade formal, isto diz onde ela realmente pôs a mão.
    """
    out = []                          # type: List[dict]
    lock = threading.Lock()

    def work(par):
        username, uid = par
        if not uid:
            return
        ref = "https://www.waze.com/user/editor/" + urllib.parse.quote(username)
        try:
            d = fetch(opener, TRANSACTIONS, {"userID": uid}, ref)
        except SemPermissao:
            return
        linhas = []
        for t in ((d or {}).get("transactions") or []):
            c = (t.get("centroid") or {}).get("coordinates")
            if not c or len(c) < 2:
                continue
            tipos = {}
            for o in (t.get("operations") or []):
                k = o.get("objectType")
                if k:
                    tipos[k] = tipos.get(k, 0) + 1
            linhas.append({
                "username": username,
                "dias": t.get("daysSince"),
                "lon": round(c[0], 4), "lat": round(c[1], 4),
                # geocodificação vem incompleta; a página precisa dizer isso
                "cidade": t.get("city"), "pais": t.get("country"),
                "tipos": tipos,
            })
        if linhas:
            with lock:
                out.extend(linhas)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, alvos))
    if not quiet:
        print("  transações: {} edições recentes de {} editores".format(
            len(out), len({x["username"] for x in out})), file=sys.stderr)
    return out


def celulas_das_transacoes(transacoes) -> set:
    """As caixas da grade onde caiu alguma edição. Ancoradas num múltiplo do
    lado, para a mesma caixa não ser pedida duas vezes com bordas diferentes."""
    out = set()
    for t in transacoes:
        if t.get("lon") is None or t.get("lat") is None:
            continue
        out.add((int((t["lon"] + 180) // CELULA_GRADE),
                 int((t["lat"] + 90) // CELULA_GRADE)))
    return out


def coleta_grade(opener, celulas, desde_ms, quiet=False) -> Dict[str, dict]:
    """Quem editou por último algum local ou segmento das caixas, desde
    `desde_ms`. Devolve {username: {userId, level, uf, itens}}.

    Só enxerga o ÚLTIMO editor de cada item: quem editou uma rua que outro
    mexeu depois some daqui. A UF sai do endereço dos itens que a pessoa editou
    (rua → cidade → estado), pela maioria. `brasil` diz se alguma das caixas
    onde a pessoa apareceu encosta num estado brasileiro; quem chama decide o
    que fazer com quem só apareceu fora.
    """
    achados = {}                      # type: Dict[str, dict]
    lock = threading.Lock()

    def work(cel):
        ix, iy = cel
        lon0 = ix * CELULA_GRADE - 180
        lat0 = iy * CELULA_GRADE - 90
        params = {"bbox": "{:.6f},{:.6f},{:.6f},{:.6f}".format(
                      lon0, lat0, lon0 + CELULA_GRADE, lat0 + CELULA_GRADE),
                  "v": "2", "apiV2": "true", "venueLevel": "4",
                  "venueFilter": "1,1,1,1", "zoomLevel": "22",
                  "roadTypes": TIPOS_DE_VIA}
        try:
            d = fetch(opener, FEATURES, params, "https://www.waze.com/editor")
        except SemPermissao:
            return
        if not d:
            return

        def objs(k):
            return (d.get(k) or {}).get("objects") or []

        users = {u.get("id"): u for u in objs("users")}
        estados = {e.get("id"): ESTADOS.get(e.get("name") or "")
                   for e in objs("states")}
        cidades = {c.get("id"): estados.get(c.get("stateID"))
                   for c in objs("cities")}
        ruas = {r.get("id"): cidades.get(r.get("cityID")) for r in objs("streets")}
        # caixa que encosta em algum estado brasileiro; vale para o item sem rua
        no_brasil = any(estados.values())
        locais = []
        for o in objs("venues"):
            locais.append((o, ruas.get(o.get("streetID"))))
        for o in objs("segments"):
            locais.append((o, ruas.get(o.get("primaryStreetID"))))
        with lock:
            for o, uf in locais:
                uid = o.get("updatedBy")
                if not isinstance(uid, int) or uid <= 0:
                    continue
                if (o.get("updatedOn") or 0) < desde_ms:
                    continue
                u = users.get(uid) or {}
                nome = u.get("userName")
                rank = u.get("rank")
                if not nome or uid in CONTAS_DE_SISTEMA or conta_fora(nome):
                    continue
                if not isinstance(rank, int) or not (
                        RANK_MIN_GRADE <= rank < RANK_DE_SISTEMA):
                    continue
                cur = achados.setdefault(nome, {
                    "userId": str(uid), "username": nome,
                    "level": (rank + 1) if isinstance(rank, int) else None,
                    "ufs": {}, "itens": 0, "brasil": False})
                cur["itens"] += 1
                cur["brasil"] = cur["brasil"] or no_brasil
                if uf:
                    cur["ufs"][uf] = cur["ufs"].get(uf, 0) + 1

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, sorted(celulas)))
    for a in achados.values():
        ufs = a.pop("ufs")
        a["uf"] = max(sorted(ufs), key=lambda k: ufs[k]) if ufs else None
    if not quiet:
        print("  grade: {} caixas, {} editores com edição recente".format(
            len(celulas), len(achados)), file=sys.stderr)
    return achados


def coleta_mentees(opener, alvos, quiet=False) -> Dict[str, list]:
    """Lista completa de afilhados por mentor. `alvos` é [(username, userId)].

    O campo mentees[] do perfil para em 10, então mentor com mais que isso
    apareceria com a lista cortada — e a fatia de afilhados ativos sairia de
    uma amostra enviesada pelos primeiros da lista.
    """
    out = {}                          # type: Dict[str, list]
    lock = threading.Lock()

    def work(par):
        username, uid = par
        if not uid:
            return
        ref = "https://www.waze.com/user/editor/" + urllib.parse.quote(username)
        try:
            d = fetch(opener, MENTEES, {"userID": uid}, ref)
        except SemPermissao:
            return
        lista = d if isinstance(d, list) else (d or {}).get("mentees") or []
        limpos = [
            {"userId": m.get("userId"), "username": m.get("userName"),
             "level": (m["rank"] + 1) if isinstance(m.get("rank"), int) else None,
             "edits": m.get("edits") or 0, "desde": m.get("menteeStartDate")}
            for m in lista
            if m.get("userName") and not conta_fora(m.get("userName"))
        ]
        if limpos:
            with lock:
                out[username] = limpos

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, alvos))
    if not quiet:
        print("  afilhados: {} mentores, {} nomes".format(
            len(out), sum(len(v) for v in out.values())), file=sys.stderr)
    return out


def coleta_perfis(opener, usernames, quiet=False,
                  on_result=None) -> Tuple[List[dict], bool]:
    """Busca os perfis em ordem embaralhada, para não varrer o ranking em
    sequência. `on_result` recebe cada perfil assim que chega.

    Devolve (perfis, sem_permissao). Se a sessão perder acesso ao Descartes no
    meio, para de emitir pedidos em vez de insistir 2.000 vezes contra um 403.
    """
    ordem = list(usernames)
    random.shuffle(ordem)

    out = []
    lock = threading.Lock()
    contas = {"ok": 0, "falha": 0}
    barrado = threading.Event()
    inicio = time.time()

    def work(u):
        if barrado.is_set():
            return
        try:
            p = coleta_perfil(opener, u)
        except SemPermissao:
            if not barrado.is_set():
                barrado.set()
                print("  ! o Descartes passou a responder 403 — parando os "
                      "perfis aqui", file=sys.stderr)
            return
        with lock:
            if p is None:
                contas["falha"] += 1
            else:
                out.append(p)
                contas["ok"] += 1
                if on_result:
                    on_result(p)
            n = contas["ok"] + contas["falha"]
            if not quiet and (n % 50 == 0 or n == len(ordem)):
                dec = time.time() - inicio
                taxa = n / dec if dec else 0
                resta = (len(ordem) - n) / taxa if taxa else 0
                print("  perfis {:5d}/{}  ok={} falha={}  {:.2f} req/s  "
                      "faltam ~{:.0f} min".format(n, len(ordem), contas["ok"],
                                                  contas["falha"], taxa,
                                                  resta / 60), file=sys.stderr)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(work, ordem))
    return out, barrado.is_set()
