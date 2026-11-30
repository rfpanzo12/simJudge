# SimJudge: Data Agent + Judge sobre o SIM

Protótipo do artigo *Verificação Crítica em Agentes Text-to-SQL* (Disciplina de Tópicos Avançados em IA, UFSC Araranguá).
Ele responde perguntas em português sobre óbitos de residentes em Santa Catarina (SIM, 2018 a 2022),
gerando SQL com um LLM local (Data Agent) e conferindo a consulta antes da entrega (Judge).

Tem duas partes:

- **Demonstração**: uma página no navegador onde se digita a pergunta e se acompanha cada tentativa,
  a SQL, as checagens no banco, o veredito do Judge e a resposta.
- **Experimento**: roda as configurações C1, C2, C3a e C3b no conjunto de teste e gera o relatório
  com acurácia, transições, taxas q e s, acurácia prevista pela equação e teste de McNemar.

## Só a demonstração (o jeito mais rápido)

1. Instale o [Python 3.12](https://www.python.org/downloads/), marcando **Add python.exe to PATH**.
2. Instale o [Ollama](https://ollama.com/download).
3. Dê dois cliques em **`demo.bat`**.

Na primeira vez, ele instala as bibliotecas, abre o Ollama, baixa o `qwen2.5-coder:14b` e o `bge-m3`
(cerca de 10 GB), baixa os dados do SIM no DATASUS e abre a página no navegador. Nas vezes seguintes,
abre direto. Deixe a janela preta aberta enquanto usa a demonstração.

A configuração C3b usa um segundo modelo (`gemma3:12b`, mais 8 GB) e fica desativada até ele ser
baixado com `ollama pull gemma3:12b`. As outras três funcionam sem ele. Se o download do DATASUS
falhar, o programa oferece uma base sintética (números inventados), só para mostrar o funcionamento.

## Avaliação final: passo a passo

Deixe o computador ligado na tomada e desative a suspensão automática enquanto o experimento roda
(Configurações > Sistema > Energia). Se ele parar no meio, é só rodar de novo: continua de onde parou.

1. **Modelos.** No PowerShell: `ollama pull gemma3:12b` (usado só na C3b; o `demo.bat` não baixa).
2. **Conferência da instalação.** `verificar.bat` deve mostrar a base **DATASUS** (não a sintética) e os
   quatro modelos com `[ok]`. Se a base for sintética, rode `preparar_dados.bat`.
3. **Revisão das perguntas.** `revisar.bat` roda as 130 SQLs de referência na base real, mostra
   conferências rápidas (óbitos por ano, COVID-19 por ano etc.) e gera `resultados\revisao_referencias.csv`.
   Abram no Excel, vejam se cada resultado responde à pergunta e comparem alguns totais com o TabNet.
   Corrijam o que precisar em `conjuntos\perguntas_teste.csv` e rodem `revisar.bat` de novo.
4. **Teste rápido.** `avaliar.bat --limite 5 --configs "C1,C3a"` (poucos minutos). Confira
   `resultados\relatorio.md`.
5. **Experimento, por partes** (cada linha pode ser rodada num momento diferente):
   ```
   avaliar.bat --novo --configs "C1,C3a"
   avaliar.bat --configs "C2"
   avaliar.bat --configs "C3b"
   ```
   O `--novo` da primeira linha descarta o teste rápido. Durante a execução, o programa mostra quantas
   perguntas faltam e uma estimativa do tempo restante. A C3b é a mais lenta, porque troca de modelo a
   cada revisão.
6. **Revisão manual dos falsos positivos.** Abram `resultados\revisao_manual.csv` no Excel e marquem
   cada caso como `certa` ou `errada` na coluna `decisao` (detalhes em "Revisão manual dos falsos
   positivos", mais abaixo). Depois rodem `SimJudge.exe relatorio` (ou `python -m simjudge relatorio`)
   para refazer o relatório e as tabelas com as decisões aplicadas. Enquanto houver casos pendentes, o
   relatório avisa no topo.
7. **Resultados.** Ao final, a pasta `resultados` tem o relatório, as tabelas em LaTeX para o artigo
   (`tabelas_artigo.tex`, já com os intervalos de confiança) e o registro do ambiente (`ambiente.json`,
   com a placa de vídeo e as versões). Compacte a pasta `resultados` inteira (e a pasta `conjuntos`, se
   ela foi editada) para o artigo final.

## O que precisa (experimento completo)

- Windows 10 ou 11, com cerca de 25 GB livres em disco.
- Placa de vídeo com 10 GB ou mais (para o Qwen2.5-Coder-14B). Com menos, veja "Placa menor" abaixo.
- [Python 3.12](https://www.python.org/downloads/) (3.11 e 3.13 também servem; o 3.14 ainda não).
  Na instalação, marque **Add python.exe to PATH**.
- [Ollama](https://ollama.com/download), que roda os modelos na própria máquina.

## Passo a passo

1. **`instalar.bat`**: cria o ambiente, instala as bibliotecas e baixa os modelos
   `qwen2.5-coder:14b`, `gemma3:12b` e `bge-m3` (cerca de 18 GB).
2. Monte a base de dados, escolhendo uma das opções:
   - **`preparar_dados.bat`**: baixa do DATASUS os arquivos `DOSC2018.dbc` a `DOSC2022.dbc`
     (óbitos por UF de residência), a lista de municípios do IBGE, as regiões de saúde
     (base territorial do DATASUS) e as tabelas da CID-10. Esta é a base do artigo.
   - **`dados_exemplo.bat`**: gera uma base **sintética** em segundos, só para testar.
     Os números são inventados.
3. **`verificar.bat`**: confere a base, o Ollama, os modelos e as 130 SQLs de referência.
   **`revisar.bat`** mostra o resultado de cada SQL de referência numa planilha, para conferir à mão.
4. **`demo.bat`**: abre a demonstração no navegador (e prepara o que faltar). Deixe a janela preta aberta enquanto usa.
5. **`avaliar.bat`**: roda o experimento completo. Os resultados ficam na pasta `resultados`.

Se o download do DATASUS falhar, baixe os arquivos manualmente em
`ftp://ftp.datasus.gov.br/dissemin/publicos/SIM/CID10/DORES/` e coloque-os em `dados\brutos`.
Também servem arquivos `.dbf` ou `.csv` (separados por `;`) com o mesmo nome, como `DOSC2020.csv`.

### Regiões de saúde

A tabela `municipios` traz `cod_regiao_saude` e `regiao_saude` (a Comissão Intergestores Regional
de cada município). Elas vêm da base territorial do DATASUS, em
`ftp://ftp.datasus.gov.br/territorio/tabelas/<ano>/`, usando o último ano do período (2022) ou o
primeiro ano seguinte disponível. Se o download falhar, baixe o `.zip` desse endereço e coloque em
`dados\brutos` os arquivos `tb_regsaud` e `rl_municip_regsaud` (`.dbf` ou `.csv`). Outra opção é
criar `dados\brutos\regioes_saude.csv` com as colunas `cod_mun;cod_regiao_saude;regiao_saude`.
Depois, rode `preparar_dados.bat` de novo. Na base sintética, as regiões são só de exemplo.

## As configurações

| Config. | O que faz | Chamadas ao modelo |
|---|---|---|
| C1 | Só o Data Agent, sem verificação | 1 |
| C2 | O próprio gerador revisa a consulta, na mesma conversa, com as mesmas informações do Judge | até 6 |
| C3a | Judge separado, com o mesmo modelo do gerador (Qwen2.5-Coder-14B) | até 6 |
| C3b | Judge separado, de outra família (Gemma 3 12B) | até 6 |

Em C2, C3a e C3b, a **camada 1** (sem LLM) confere a sintaxe, tabelas e colunas, códigos da CID-10,
valores de texto (como `'Domicílio'`), tempo-limite e plausibilidade do resultado. A **camada 2**
(LLM) confere o sentido da consulta cláusula por cláusula, seguindo o dicionário. Depois de uma
rejeição, o gerador tenta de novo até `k = 2` vezes; se todas forem rejeitadas, a última resposta
sai com aviso de **baixa confiança**.

## Opções do experimento

```
avaliar.bat                          todas as configurações, 100 perguntas
avaliar.bat --configs C1,C3a         só algumas configurações
avaliar.bat --limite 10              só as 10 primeiras perguntas (bom para um teste rápido)
avaliar.bat --niveis 3,4             só alguns níveis de dificuldade
avaliar.bat --novo                   começa do zero (guarda os resultados anteriores)
```

O experimento pode levar horas. A estimativa grosseira é de 10 a 30 segundos por pergunta em C2 e
C3 com uma placa de 12 GB, e mais em C3b, que troca de modelo a cada revisão. Cada resposta é salva
assim que termina; se a execução parar, rode de novo e ela continua de onde parou. As chamadas ao
modelo ficam em cache (`dados\cache_llm.sqlite`), então repetir uma pergunta não custa nada.

Arquivos gerados em `resultados`:

- `relatorio.md`: tabelas prontas para o artigo:
  - acurácia geral e por nível, com intervalo de confiança de 95% (Wilson);
  - transições certo/errado;
  - q, s, q2, s2 e acurácia prevista e observada;
  - aviso de baixa confiança;
  - comparações pareadas com a diferença de acurácia, IC 95% (Newcombe, método 10) e McNemar
    exato com correção de Holm.
- `tabelas_artigo.tex`: as mesmas tabelas em LaTeX (booktabs), com os ICs.
- `ambiente.json`: placa de vídeo, versões do Ollama, dos modelos e das bibliotecas, e parâmetros usados.
- `revisao_manual.csv`: possíveis falsos positivos para revisar (veja abaixo).
- `por_pergunta.csv`: uma linha por pergunta e configuração (abre no Excel). A coluna
  `revisao_pendente` marca as respostas que ainda esperam revisão.
- `respostas.jsonl`: todas as tentativas, com SQL, decisões e acertos, sem a revisão manual aplicada.

### Revisão manual dos falsos positivos

Duas consultas diferentes podem devolver o mesmo resultado por coincidência. Exemplo: "quantos
municípios tiveram óbito em 2020" e a mesma consulta filtrando 2019 dão o mesmo número, porque todo
ano praticamente todos os municípios registram óbito. Por isso, toda tentativa julgada certa cuja SQL
difere da referência na estrutura vai para `revisao_manual.csv`. "Estrutura", aqui, são as tabelas,
colunas, valores literais, agregações e cláusulas. Cada SQL distinta aparece uma vez, com as
diferenças encontradas e onde ela apareceu (por exemplo, `C3a#2` é a 2ª tentativa da C3a).

1. Abra `revisao_manual.csv` no Excel e preencha a coluna `decisao` com `certa` ou `errada`
   (a coluna `observacao` é livre).
2. Rode `SimJudge.exe relatorio` (ou `python -m simjudge relatorio`).

As respostas marcadas como `errada` passam a contar como erro em todas as tabelas, inclusive nas
transições e em q e s. As decisões ficam guardadas quando o relatório é refeito. Enquanto houver
casos pendentes, eles contam como acerto, e o relatório avisa no topo.

A comparação de resultados segue o artigo: mesmo conjunto de linhas, sem depender de nomes ou ordem
das colunas, números com tolerância de arredondamento, e ordem das linhas só quando a pergunta pede.
Com `comparacao_tolerante = true` (padrão, em `config.toml`), uma resposta com colunas a mais, como
o código além do nome do município, também conta como certa. Desligue para o critério estrito.

## Conjuntos de perguntas e dicionário (pasta `conjuntos`)

- `perguntas_dev.csv`: 30 perguntas de desenvolvimento, usadas como exemplos no prompt.
- `perguntas_teste.csv`: 100 perguntas de teste, 25 por nível, com a SQL de referência.
- `dicionario.md`: as convenções (causa básica, município de residência, faixas da CID-10 etc.),
  enviadas ao gerador e ao Judge.

**Importante:** as perguntas e as SQLs de referência são um **rascunho** para vocês revisarem, como
diz o artigo ("escrita por um autor e revisada pelo outro"). Elas foram testadas para rodar sem erro,
mas só na base sintética. Com a base real, confiram os totais com o TabNet. Vale conferir também a
convenção de COVID-19 (`causa_basica = 'B342'`) olhando a contagem de 2021. Os arquivos abrem no
Excel (separador `;`); depois de editar, rode `verificar.bat`.

## Placa menor

Em `config.toml`, troque os modelos por versões menores, por exemplo `qwen2.5-coder:7b` e
`gemma3:4b`, baixe-os com `ollama pull` e reduza `contexto` para `4096` se faltar memória.
Registre no artigo os modelos usados.

## Gerar um .exe

Depois do `instalar.bat`, rode **`gerar_exe.bat`**. Ele cria `dist\SimJudge\SimJudge.exe`, que
funciona sem Python instalado. Para levar a outro computador, copie a pasta `dist\SimJudge` inteira;
o outro computador também precisa do Ollama com os modelos. Dois cliques no .exe abrem a
demonstração (e oferecem criar a base, se ela não existir). Pelo terminal:

```
SimJudge.exe preparar
SimJudge.exe avaliar --configs C1,C3a
SimJudge.exe perguntar "Quantos óbitos por COVID-19 houve em 2021?" --config C3a
```

O antivírus pode estranhar um .exe novo gerado pelo PyInstaller; se isso acontecer, use os
arquivos `.bat`, que fazem a mesma coisa.

## Estrutura do código

```
simjudge/
  dados.py       download do DATASUS, leitura de .dbc/.dbf/.csv e montagem da base DuckDB
  banco.py       conexão somente leitura, sem acesso a arquivos, com tempo-limite
  camada1.py     checagens determinísticas do Judge
  agentes.py     prompts do Data Agent, do Judge e da autocorreção (C2)
  exemplos.py    escolha dos 3 exemplos por similaridade (BGE-M3)
  grafo.py       grafo de estados no LangGraph (recuperar, gerar, verificar, revisar, entregar)
  avaliacao.py   experimento, métricas, equação de Zheng et al., McNemar e Holm
  servidor.py    servidor local da demonstração
  web/index.html página da demonstração
testes/          testes com um LLM simulado (python testes\testar_tudo.py)
```

Todos os módulos, classes e funções têm docstrings no estilo Google (resumo, `Args`, `Returns`,
`Raises`), em português. Para ler a documentação de um módulo no terminal:

```
.venv\Scripts\python -m pydoc simjudge.grafo
```

Para gerar páginas HTML de todos os módulos e guardá-las numa pasta `docs` (rode na pasta do SimJudge):

```
.venv\Scripts\python -m pydoc -w simjudge simjudge.config simjudge.dados simjudge.banco simjudge.camada1 simjudge.agentes simjudge.exemplos simjudge.grafo simjudge.llm simjudge.avaliacao simjudge.servidor
mkdir docs
move simjudge*.html docs
```
