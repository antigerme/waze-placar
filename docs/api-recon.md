# A API do Waze, como ela realmente se comporta

Tudo aqui foi verificado contra a API viva, não deduzido do código do cliente.
Onde há número, ele foi medido; onde algo não foi testado, está dito.

**Sobre os números deste documento.** Uns descrevem a API e não mudam sozinhos
— o teto de 500 linhas, os três valores do `lookbackPeriod`, as 91 posições do
vetor diário. Outros são o tamanho da comunidade brasileira no dia em que
foram medidos, e envelhecem: esses vêm marcados com **`medido em 03/08/2026`**
e valem como ordem de grandeza, não como fato corrente. Se você precisa do
número de hoje, ele está na página gerada, que o recalcula a cada execução.

Dois backends distintos atendem o placar, e eles não se comportam igual:

- **`/_user/api/…`** serve os rankings.
- **`/{ambiente}/app/…`** é o Descartes, e serve perfil, áreas, edições e
  mentoria. O `{ambiente}` é `Descartes`, `row-Descartes` (rest of world) ou
  `il-Descartes`.

Os dois exigem sessão. Sem cookie, o ranking devolve 401 e o Descartes 403.

---

## Rankings

```
GET /_user/api/leaderboard
```

| Parâmetro | Valores | Efeito |
|---|---|---|
| `lookbackPeriod` | `ALL_TIME`, `PAST_MONTH`, `PAST_WEEK` | Janela |
| `countryCode` | ISO 3166-1 alpha-2 | Ranking nacional |
| `stateCode` | **ISO 3166-2** (`BR-SP`) | Subdivisão; exige `countryCode` |
| `wazerCountryLeaderboard` | `true` | Nacional do próprio usuário |
| `show_editor_levels` | `true`/`false` | **Nenhum** — `level` vem dos dois jeitos |

**A armadilha do `lookbackPeriod`.** Só aqueles três valores existem. Qualquer
outro — `PAST_YEAR`, `LAST_7_DAYS`, lixo puro — devolve **200 com o payload de
`ALL_TIME`**, sem erro. Sondar o parâmetro com nomes inventados faz ele parecer
inerte. Foi assim que a primeira leitura deste projeto concluiu, errado, que
não havia janela nenhuma.

**Teto de 500 linhas, sem paginação.** `offset`, `page`, `limit`, `count` e
`start` são todos ignorados.

**Ordena por `points`, não por edições.** `points` soma dirigir e editar, e é a
chave de ordenação. Por isso a maior parte de um ranking de janela é gente que
dirigiu e não editou: **99% das linhas** (medido em 03/08/2026). A página
recalcula essa fração a cada execução em vez de repetir esta.

**Rankings estaduais não se sobrepõem.** Verificado em seis rankings estaduais,
3.000 editores, nenhum repetido (medido em 03/08/2026). Isso deixa atribuir a UF
de graça. E quem está no top 500 nacional está necessariamente no top 500 do
próprio estado, porque o estado é subconjunto do país.

**Varrer só `ALL_TIME` não basta.** Ele ordena por pontos acumulados, então
quem edita muito hoje mas tem pouco histórico fica fora — e não é uma minoria
desprezível: **42% dos editores ativos nos rankings de janela** não apareciam
na varredura `ALL_TIME` (medido em 03/08/2026). É por isso que o coletor varre
as três janelas em vez de só o acumulado.

### Resposta

```jsonc
{
  "record": [{
    "userId": "88679", "username": "asterix06", "countryCode": "IT",
    "points": "23753477",      // dirigir + editar, na janela
    "mapEditCount": "6500610", // edições na janela
    "level": "6",              // AUSENTE para quem nunca editou
    "moodUrl": "…/$mood.mood_id/…"
  }],
  "wazerDetails": { },          // o próprio chamador
  "rank": 3                     // posição do chamador; ausente em subdivisão
}
```

Números vêm como string. **`level` é opcional por registro** — aparece só para
quem tem `mapEditCount > 0`.

---

## Perfil

```
GET /{ambiente}/app/UserProfile/Profile?username=<nome>
```

Indiferente ao ambiente: os três devolvem idêntico. Funciona para qualquer
editor. Usuário inexistente devolve **500**, não 404.

Campos que importam:

- **`editingActivity`** — 91 inteiros, um por dia. Índice 0 é 90 dias atrás, o
  último é hoje e vem parcial. O tamanho é fixo: numa varredura de 2.534 perfis,
  todos tinham exatamente 91 posições (medido em 03/08/2026).
- `rank` — é o `level` do ranking **menos 1**.
- `editsByType` — sete categorias. **`count` vem `null` com frequência** — na
  ordem de 11 mil campos nulos numa coleta inteira (medido em 03/08/2026) — e a
  soma não fecha com `edits`.
- `mentees[]` — **truncada em 10**. Verificado nos três mentores com mais que
  isso: todos cortados em exatamente 10. Use `Mentoring/Mentees`.
- `firstEditDate`, `isMentor`, `menteesCount`, `forumPosts`, `lastEditEnv`.

Os números do vetor diário **não batem** com as janelas do ranking. Num teste,
30 dias somados deram 27.936 contra 28.244 do `PAST_MONTH` (medido em
03/08/2026); na semana a distância foi maior. O que importa não é o tamanho da
diferença, que muda a cada dia, mas o fato de existir: são relógios ou
definições diferentes — use um ou outro, não misture.

---

## Áreas gerenciadas

```
GET /row-Descartes/app/UserProfile/Areas?userID=<id>
```

**Aqui o ambiente importa**, ao contrário do perfil. Para editor brasileiro só
`row-Descartes` devolve polígono; `Descartes` e `il-Descartes` respondem 200 com
`managedAreas` vazio. Isso já causou uma coleta zerada neste projeto.

Os polígonos são reais, não caixas: o maior encontrado tinha **3.445 vértices**
(medido em 03/08/2026). Embutir a geometria crua numa página é inviável — o
projeto rasteriza numa grade.

---

## Edições recentes

```
GET /row-Descartes/app/UserProfile/Transactions?userID=<id>
```

As dez últimas edições, com `centroid` (ponto GeoJSON), `street`, `city`,
`country`, `daysSince` e `operations[]`. Cada operação traz `actionType`,
`objectType`, `objectID` e `objectCentroid`; a transação em si não tem
identificador. Numa conta, em 07/12/2026, as operações lidas eram `UPDATE` e
`DELETE` sobre `Venue` e `MapUpdateRequest` — amostra de uma conta só, não a lista
dos valores possíveis. A API diz **o que** foi mexido e como (criou, atualizou,
removeu), nunca **o que mudou** dentro do objeto: não há como separar "renomeou
uma rua" de "mexeu na geometria dela".

**A paginação existe, e o parâmetro é `till`.**

```
GET /row-Descartes/app/UserProfile/Transactions?userID=<id>&till=<cursor>
```

O `<cursor>` é o `nextTransactionDate` da página anterior — um inteiro, que volta
como texto. Foi achado num HAR do navegador, em 07/12/2026, e conferido ao vivo:
300 páginas seguidas de dez transações, nenhuma repetida. Até então este
documento dizia o contrário, porque o valor tinha sido reenviado com outro nome
(ver `docs/decisoes.md`, "Concluir que a paginação do `Transactions` não
existia").

- O cursor é um **deslocamento** contado a partir da transação mais nova, não uma
  data, e aceita salto: `till=3000` devolve a página que começa ali. Avança em
  passos irregulares (de 10 a 19 por página), então não é a contagem exata de
  transações nem de operações — use o valor que a página devolve, não o calcule.
- **A resposta demora mais quanto mais fundo o cursor.** Numa conta: cerca de 1 s
  no topo, 10,5 s em 4.000, 20,5 s em 9.000 e 27,9 s em 12.000 — por volta de
  2,4 ms por posição.
- Acima de ~12.800 a resposta passa dos 30 s do `fetch` do `waze.py` e volta como
  "sem resposta". Isso **não é o fim do histórico**: as sondagens em 30.000 e
  100.000 também estouraram o tempo, e sem esperar mais não dá para distinguir.
  Em dias, 12.800 posições foram uns 23 dias de uma conta que faz cerca de 380
  transações por dia.
- A consequência prática: as páginas **novas** são baratas e as antigas, não. Ler
  o dia anterior de um editor leva poucos minutos mesmo para o mais pesado (~690
  transações por dia, ~2 min); ler os 90 dias dele, dezenas de milhares, não é
  viável por esta rota.
- Uma transação vale aproximadamente uma edição do placar: 381 transações por dia
  contra 413 a 593 edições por dia, e 1,05 operação por transação. É uma conta só,
  que faz muito `DELETE` e `UPDATE` de locais; em outro perfil a razão pode ser
  outra.

**"Dez últimas" não quer dizer recentes.** Para quem edita pouco elas podem ser
de anos atrás: a coleta trouxe transação de **3.927 dias** (medido em
03/08/2026). Filtre por janela.

**A geocodificação é parcial.** Boa parte das transações vem sem `city`, então
qualquer contagem por cidade cobre só um pedaço das edições. A fração exata
muda de coleta para coleta; a página a mede e informa junto do painel, em vez
de fixar um número aqui.

---

## Candidatos a subir de nível

```
GET /row-Descartes-live/app/info/rankCandidates      # sem parâmetro nenhum
```

É o que alimenta `waze.com/pt-BR/dashboard/editor`. **Repare no sufixo
`-live`**, que não existe em nenhum outro endpoint daqui: `Descartes-live`,
`row-Descartes-live` e `il-Descartes-live` são ambientes à parte. Brasileiro só
aparece em `row-Descartes-live` — os outros dois devolvem zero brasileiros —,
então o país inteiro sai em **uma requisição**.

Cada registro:

```jsonc
{
  "userName": "fulano",
  "curRank": 2,              // nível MENOS 1, igual ao `rank` do perfil
  "candidateRank": 4,        // nível a que é candidato, também menos 1
  "fracToNextRank": 0.978,   // progresso até o próximo nível; 1,0 é o limiar
  "mapEditCount": 98520,
  "countryName": "Brazil", "stateName": "Goiás",   // estado POR EXTENSO
  "lastEditDate": 1444363272215,
  "lastEditPoint": {"type": "Point", "coordinates": [-49.2, -16.6]},
  "qualificationDate": null, // vem nulo em cerca de metade dos casos
  "areaManager": false,
  "mapEditingBanned": false,
  "rankLocked": false
}
```

**`curRank` é o nível menos 1.** Verificado cruzando com os perfis já
coletados: bateu em 40 de 40 editores presentes nas duas fontes.

**`fracToNextRank` é razão contra um limiar, e o limiar não é sempre o mesmo.**
Dividindo `mapEditCount` pela fração sai o denominador. Para quem está no
primeiro nível ele deu **3.000 edições para todos os 1.187 candidatos do
mundo**, sem exceção. Acima disso o valor muda de pessoa para pessoa — no
segundo nível apareceram 25.735, 25.653, 25.270 e assim por diante. O que entra
nessa conta não está no payload, então **não dá para dizer "faltam N edições"**
fora do primeiro nível. O projeto mede o denominador por nível e só cita o
número onde ele é único.

**O estado vem por extenso**, não em ISO 3166-2 como no ranking. Daí o mapa
`ESTADOS` no `waze.py`.

**Candidato não quer dizer ativo.** O critério da lista é edição acumulada, não
atividade recente: numa medição, 69 dos 120 candidatos brasileiros não tinham
nenhuma edição na janela de 90 dias, incluindo os primeiros colocados em
progresso (medido em 06/08/2026). Quem for usar a lista para falar de quem está
subindo precisa cruzar com o vetor diário do perfil.

Filtrar quem parou não basta: **ordenar pelo `fracToNextRank` também premia o
acumulado**. Entre os que ainda editavam, nove dos doze primeiros em progresso
levariam mais de dois anos para chegar ao limiar no ritmo dos 90 dias. O
projeto ordena pelo que falta dividido por esse ritmo — dividindo
`mapEditCount` pela fração sai o limiar daquela pessoa, seja qual for a regra
que o produziu, e a subtração dá o que falta. O número é da pessoa, não do
nível: continua não dando para dizer "faltam N edições" para todo mundo do
nível 2.

**A lista alcança quem o ranking não alcança.** Numa coleta, 132 dos 172
candidatos brasileiros não estavam em nenhum dos 84 rankings — a maioria de
nível baixo, que não pontua o bastante para entrar, mas um deles com 665.733
edições de carreira (medido em 06/08/2026).

### Campos que não são coletados

`mapEditingBanned` e `rankLocked` são **os dois sanção** aplicada a uma pessoa
nomeada — o segundo confirmado por Champ da comunidade brasileira, que é quem
tem autoridade sobre isso; pelo payload não dava para distinguir sanção de
rotina administrativa. **Não entram em dataset nem na página.**

Quem tem qualquer um dos dois é removido da lista inteira pelo
`coleta_candidatos`, não só do campo: esconder a marca não bastaria, porque
aparecer numa lista de "prestes a subir de nível" já diria algo sobre quem está
impedido de subir.

A contagem de quantos saíram também não vai para o HTML. A página avisa que
houve exclusão — "candidatos com restrição ativa não entram nesta lista" — e
para por aí: publicar o número, com o total do painel ao lado, entregaria a
proporção de sancionados da comunidade a quem não tem o endpoint.

`lastEditPoint` é a coordenada da última edição de uma pessoa nomeada. Não é
coletado: onde o projeto mapeia posição, ele rasteriza numa grade de dezenas de
quilômetros e nunca mostra ponto por pessoa.

---

## Mapa por caixa

```
GET /row-Descartes/app/Features?bbox=lonMin,latMin,lonMax,latMax&v=2&apiV2=true
    &venueLevel=4&venueFilter=1,1,1,1&zoomLevel=22&roadTypes=1,2,…
```

É o que o WME carrega ao desenhar o mapa: locais (`venues`), segmentos
(`segments`) e os dicionários que eles citam (`users`, `streets`, `cities`,
`states`). **Cada local e cada segmento traz `updatedBy` e `updatedOn`**, e o
`users` dá nome e `rank` de cada id. É a única fonte que acha editor fora do
ranking sem precisar saber o nome antes.

**Por que existe aqui.** Um editor reclamou de não estar no placar
(10/12/2026): nível 4, 152 mil edições, mais de 8 mil nos últimos 90 dias, e
ausente dos 84 rankings, da lista de novatos e da de candidatos. O corte de
São Paulo no ranking acumulado estava em 1,03 milhão de pontos, contra 524 mil
dele. A caixa de Indaiatuba, onde ele edita, o devolveu de primeira — junto com
outros dez editores com edição nos 90 dias e fora do placar, um deles com 22
mil edições no período.

Armadilhas, todas caladas (status 200):

- **Sem `venueLevel=4` volta zero locais**; sem `venueFilter=1,1,1,1`, um
  subconjunto. Medido no repo irmão waze-scripts, que já usava a chamada.
- **A caixa tem teto de 0,125° por lado.** Acima disso o servidor troca de modo
  e devolve menos, sem erro (medido no waze-scripts). `CELULA_GRADE` fica
  exatamente nele.
- **`users` traz todo mundo que o payload cita**, inclusive quem criou um local
  pelo app há anos: na caixa de Indaiatuba, 909 nomes, 833 deles de nível 1. Por
  isso a coleta não usa o dicionário inteiro, e sim só quem aparece como
  `updatedBy` com `updatedOn` dentro da janela, e do nível 2 para cima
  (`RANK_MIN_GRADE`): numa amostra de 107 caixas, 456 dos 607 nomes novos eram
  de nível 1, só 43 deles com dez edições ou mais nos 90 dias.
- **Contas automáticas aparecem como último editor.** `Waze3rdParty`,
  `waze-maint-bot` e `WazeParking1` têm `rank` 6 (nível 7); os feeds
  (`matching feed 1`, `evcs feed 1`) têm nível baixo e só saem pelo id
  (`CONTAS_DE_SISTEMA`).
- O dicionário `userAreas` quase sempre vem vazio: não serve para achar
  gerente de área.

A UF de quem é achado sai do endereço do que a pessoa editou: `streetID` do
local, ou `primaryStreetID` do segmento → `streets[].cityID` →
`cities[].stateID` → `states[].name`, pela maioria.

---

## Mentoria

```
GET /{ambiente}/app/Mentoring/Mentees?userID=<id>     # lista completa
GET /row-Descartes/app/Mentoring/NewEditors           # sem parâmetro nenhum
GET /{ambiente}/app/Mentoring/Communities?mentorID=   # só o link do fórum
```

`Mentees` devolve a lista inteira, sem o corte de 10 do perfil.

**`NewEditors` é o achado mais importante para cobertura.** Devolve editores
recém-chegados que os rankings não mostram, porque quem tem três edições não
pontua o bastante para entrar. A desproporção é o ponto: numa coleta, 319
brasileiros na lista e **316 deles ausentes dos 84 rankings** (medido em
03/08/2026). Sem esse endpoint o funil de entrada some do placar, e é fácil
concluir, errado, que a comunidade parou de receber gente. A lista é nacional:
idêntica seja qual for o mentor que consulta, e não precisa de parâmetro.

`AddMentee` e `ArchiveMentee` existem e **alteram estado** — nunca foram
chamados aqui.

---

## Sessão

**Ela se renova sozinha.** O Descartes responde os perfis com `Set-Cookie` de
`_web_session`: a sessão é rolante. Gravar o cookie jar de volta no arquivo ao
fim da execução é o que dispensa reexportar do navegador. Verificado em três
execuções seguidas, com o token rotacionando e a seguinte autenticando com o que
a anterior gravou.

**O que a renovação não faz:** empurrar o prazo absoluto do cookie. Ele fica
fixo na data em que a sessão nasceu no navegador, cerca de 30 dias. O que a
rotação sustenta é o tempo ocioso do servidor, curto.

**401 não é sinônimo de prazo vencido.** Um `_web_session` com validade a um
mês de distância pode ser recusado em todo endpoint. Comparados lado a lado dois
exports do mesmo dia, de navegadores diferentes: um respondia 500 linhas, o
outro levava 401 em tudo. A diferença não estava no formato nem nos cookies
presentes — o do Chrome funciona até sem o cookie `_t`, que o do Firefox não
tinha — e sim no próprio token. Sessões coexistem: rolar o token no Descartes
não invalida o anterior, e o token rolado continua valendo no `/_user/api`.
Também testado: gravar o jar de volta não perde cookie nenhum.

Ou seja, quando o Waze recusa, o que resta é exportar de um navegador onde a
conta esteja logada naquele instante.

**Os dois backends expiram em ritmos diferentes.** Já foi observado o ranking
respondendo 200 enquanto todo perfil devolvia 403 com
`"This operation is not allowed by guest user"`. Tratar 403 como "sessão morta"
e abortar tudo é errado — o placar ainda é coletável.

---

## Endpoints com PII, fora de uso

- `/_user/api/user` e `/il-UsersProfile/app/userInfo` — perfil do **próprio
  chamador**: nome completo, e-mail, cidade, última coordenada, último login.
  Ambos ignoram um parâmetro `userId`, então não servem para consultar
  terceiros. Nada dali entra em dataset.
- `/_user/api/trip` — histórico de navegação do próprio usuário, com origem e
  destino nomeados.
- `/web_api/request_info` — geo-IP do visitante; devolve `region` e
  `regionSubdivision` (formato `BRBA`, sem hífen).

---

## Ritmo

Nenhum rate limiting foi observado, mas isso **não foi testado a fundo** de
propósito: descobrir o teto castigando a infraestrutura do Waze é exatamente o
que não se quer fazer. O coletor usa throttle global com jitter de 0,45 a 1,15 s
entre requisições — ~1,25 req/s medidos — e embaralha a ordem dos editores para
o tráfego não desenhar a sequência do ranking.

O volume de uma execução completa é fixo só nas duas primeiras etapas — 84
rankings e 1 lista de novatos. As outras acompanham o tamanho da comunidade:
um perfil por editor do universo, uma lista por mentor, uma área e uma lista de
transações por editor ativo. Em 03/08/2026 isso dava ~2.500 perfis, 23 listas de
afilhados, ~90 perfis de afilhados, ~290 áreas e ~290 transações. Os números do
dia saem no `--quiet` desligado, e a tabela de ordens de grandeza do
`docs/decisoes.md` serve de canário.
