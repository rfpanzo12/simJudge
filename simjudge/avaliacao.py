"""Avaliação das configurações C1, C2, C3a e C3b sobre o conjunto de teste.

Cada pergunta é respondida em cada configuração, e cada consulta gerada é
comparada com a consulta de referência pela acurácia de execução. As
respostas vão para ``resultados/respostas.jsonl`` à medida que ficam prontas,
então uma avaliação interrompida continua de onde parou. No fim, o módulo
calcula as métricas, faz o teste de McNemar e escreve o relatório, o CSV por
pergunta, o resumo em JSON e as tabelas para o artigo.

Attributes:
    RE_NUMERO: Expressão de um número escrito como texto.
    TOLERANCIA: Diferença absoluta aceita entre dois números (cobre
        arredondamentos de duas casas).
"""

from __future__ import annotations

import copy
import csv
import json
import math
import re
import time
import unicodedata
from collections import Counter
from datetime import datetime
from itertools import combinations
from pathlib import Path

import sqlglot
from sqlglot import exp

from .config import CONFIGURACOES, Config
from .exemplos import ler_perguntas
from .llm import ErroLLM

RE_NUMERO = re.compile(r"^-?\d+(\.\d+)?$")
TOLERANCIA = 0.011


# --------------------------------------------------------------- comparação
def _norm(v):
    """Normaliza um valor para a comparação de resultados.

    Booleanos e números viram float (com -0,0 trocado por 0,0), textos que são
    números viram float e os demais textos perdem os espaços das pontas.

    Args:
        v: Valor de uma célula.

    Returns:
        O valor normalizado, ou None.
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        f = float(v)
        return 0.0 if f == 0 else f
    s = str(v).strip()
    if RE_NUMERO.match(s):
        return float(s)
    return s


def _chave(linha) -> tuple:
    """Cria uma chave da linha que não depende da ordem das colunas.

    Os números são arredondados para duas casas. Usada para comparar conjuntos
    de linhas de forma rápida.

    Args:
        linha: Linha do resultado.

    Returns:
        Tupla com os valores normalizados e ordenados.
    """
    valores = [round(v, 2) if isinstance(v, float) else v for v in (_norm(x) for x in linha)]
    return tuple(sorted(valores, key=lambda x: (type(x).__name__, repr(x))))


def _valores_iguais(a, b) -> bool:
    """Compara dois valores normalizados.

    Args:
        a: Primeiro valor.
        b: Segundo valor.

    Returns:
        True se forem iguais. Dois floats contam como iguais quando a diferença
        não passa de `TOLERANCIA`.
    """
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= TOLERANCIA or math.isclose(a, b, rel_tol=1e-9)
    return a == b


def _linhas_iguais(a: tuple, b: tuple) -> bool:
    """Compara duas linhas ignorando a ordem das colunas, com tolerância numérica.

    Args:
        a: Linha da referência.
        b: Linha da consulta gerada.

    Returns:
        True se cada valor de uma linha tiver um par igual na outra.
    """
    if len(a) != len(b):
        return False
    restantes = list(_norm(x) for x in b)
    for x in (_norm(v) for v in a):
        for i, y in enumerate(restantes):
            if _valores_iguais(x, y):
                del restantes[i]
                break
        else:
            return False
    return True


def _conjuntos_iguais(ref: list, pred: list, ordenado: bool) -> bool:
    """Compara dois resultados linha a linha.

    Primeiro tenta a comparação rápida por `_chave`. Se ela falhar, faz o
    pareamento com tolerância, desde que a referência tenha até 300 linhas.

    Args:
        ref: Linhas da referência.
        pred: Linhas da consulta gerada.
        ordenado: Se a ordem das linhas importa.

    Returns:
        True se os resultados tiverem as mesmas linhas.
    """
    if len(ref) != len(pred):
        return False
    if ordenado:
        return all(_linhas_iguais(a, b) for a, b in zip(ref, pred))
    if Counter(_chave(l) for l in ref) == Counter(_chave(l) for l in pred):
        return True
    if len(ref) > 300:
        return False
    usados = [False] * len(pred)
    for a in ref:
        for i, b in enumerate(pred):
            if not usados[i] and _linhas_iguais(a, b):
                usados[i] = True
                break
        else:
            return False
    return True


def resultados_iguais(ref_linhas: list, pred_colunas: list, pred_linhas: list,
                      ordenado: bool = False, tolerante: bool = True, ref_n_colunas: int | None = None) -> bool:
    """Decide se a consulta gerada acertou (acurácia de execução).

    O resultado precisa ter o mesmo conjunto de linhas da referência, sem
    depender dos nomes nem da ordem das colunas. A ordem das linhas só conta
    quando a pergunta pede. Com ``tolerante=True``, colunas a mais são aceitas
    se alguma escolha delas reproduzir exatamente a referência (no máximo 500
    combinações são testadas).

    Args:
        ref_linhas: Linhas da referência.
        pred_colunas: Colunas da consulta gerada.
        pred_linhas: Linhas da consulta gerada, ou None se ela falhou.
        ordenado: Se a ordem das linhas importa.
        tolerante: Se aceita colunas a mais.
        ref_n_colunas: Número de colunas da referência. Quando omitido, é tirado
            da primeira linha.

    Returns:
        True se a consulta gerada acertou.
    """
    if pred_linhas is None:
        return False
    if _conjuntos_iguais(ref_linhas, pred_linhas, ordenado):
        return True
    n_ref = ref_n_colunas if ref_n_colunas is not None else (len(ref_linhas[0]) if ref_linhas else 0)
    n_pred = len(pred_colunas)
    if not tolerante or n_ref == 0 or n_pred <= n_ref:
        return False
    for k, combo in enumerate(combinations(range(n_pred), n_ref)):
        if k > 500:
            break
        projecao = [tuple(l[i] for i in combo) for l in pred_linhas]
        if _conjuntos_iguais(ref_linhas, projecao, ordenado):
            return True
    return False


# ---------------------------------------------------------------- estatística
def mcnemar_exato(b: int, c: int) -> float:
    """Calcula o valor-p bilateral do teste de McNemar exato.

    Usa a distribuição binomial com p = 0,5 sobre as perguntas em que só uma das
    duas configurações acertou.

    Args:
        b: Perguntas que só a primeira configuração acertou.
        c: Perguntas que só a segunda acertou.

    Returns:
        O valor-p, entre 0 e 1. Sem discordâncias, devolve 1.
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    cauda = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * cauda)


def holm(valores_p: list[float]) -> list[float]:
    """Ajusta valores-p pela correção de Holm.

    Args:
        valores_p: Valores-p das comparações.

    Returns:
        Os valores-p ajustados, na mesma ordem da entrada.
    """
    m = len(valores_p)
    ordem = sorted(range(m), key=lambda i: valores_p[i])
    ajustados = [0.0] * m
    maximo = 0.0
    for posicao, i in enumerate(ordem):
        maximo = max(maximo, min(1.0, (m - posicao) * valores_p[i]))
        ajustados[i] = maximo
    return ajustados


Z95 = 1.959963984540054


def wilson(acertos: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Intervalo de confiança de Wilson para uma proporção.

    Args:
        acertos: Número de acertos.
        n: Número de tentativas.
        z: Quantil da normal (1,96 para 95%).

    Returns:
        Os limites (inferior, superior) entre 0 e 1, ou None se ``n`` for zero.
    """
    if n == 0:
        return None
    p = acertos / n
    den = 1 + z * z / n
    centro = (p + z * z / (2 * n)) / den
    meia = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centro - meia), min(1.0, centro + meia)


def ic_diferenca_pareada(a: int, b: int, c: int, d: int, z: float = Z95) -> tuple[float, float, float] | None:
    """Diferença entre duas acurácias pareadas, com IC pelo método 10 de Newcombe.

    Usa os intervalos de Wilson de cada proporção e a correlação entre os pares,
    com a correção de continuidade de φ que o método prevê quando ``a*d > b*c``
    (Newcombe, 1998, Statistics in Medicine 17:2635). A diferença é ``p1 - p2``,
    com ``p1 = (a + b) / n`` e ``p2 = (a + c) / n``.

    Args:
        a: Perguntas em que as duas configurações acertaram.
        b: Perguntas em que só a primeira acertou.
        c: Perguntas em que só a segunda acertou.
        d: Perguntas em que nenhuma acertou.
        z: Quantil da normal (1,96 para 95%).

    Returns:
        ``(diferença, limite inferior, limite superior)``, ou None se não houver
        perguntas.
    """
    n = a + b + c + d
    if n == 0:
        return None
    p1, p2 = (a + b) / n, (a + c) / n
    l1, u1 = wilson(a + b, n, z)
    l2, u2 = wilson(a + c, n, z)
    den = (a + b) * (c + d) * (a + c) * (b + d)
    num = a * d - b * c
    if num > 0:  # correção de continuidade do método 10
        num = max(num - n / 2, 0.0)
    phi = num / math.sqrt(den) if den > 0 else 0.0
    delta = math.sqrt(max(0.0, (p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2))
    eps = math.sqrt(max(0.0, (u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2))
    dif = p1 - p2
    return dif, max(-1.0, dif - delta), min(1.0, dif + eps)


def acuracia_prevista(p: float, q: float, s: float, k: int) -> float:
    """Calcula a acurácia esperada pelo modelo de Zheng et al. (AC-SQL).

    Usa a fórmula Acc_k = p(1 - q) * soma(r^i, i = 0..k) + r^k * p * q, com
    r = 1 - p(1 - q) - (1 - p)s.

    Args:
        p: Acurácia do gerador na primeira tentativa.
        q: Taxa de rejeição de consultas corretas.
        s: Taxa de aceitação de consultas erradas.
        k: Número máximo de novas tentativas.

    Returns:
        A acurácia prevista, entre 0 e 1.
    """
    r = 1 - p * (1 - q) - (1 - p) * s
    return p * (1 - q) * sum(r ** i for i in range(k + 1)) + r ** k * p * q


# ------------------------------------------------------- revisão manual
ARQUIVO_REVISAO = "revisao_manual.csv"
_AGREGACOES = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)


def chave_sql(sql: str | None) -> str:
    """Normaliza os espaços de uma consulta, para identificar a mesma SQL.

    Args:
        sql: Consulta, ou None.

    Returns:
        A consulta numa linha só, sem ``;`` no fim.
    """
    return " ".join((sql or "").split()).rstrip(";").strip()


def _tracos(sql: str) -> dict | None:
    """Extrai os elementos estruturais de uma consulta.

    Args:
        sql: Consulta no dialeto do DuckDB.

    Returns:
        Um dicionário com os conjuntos de tabelas, colunas (sem os apelidos),
        valores literais, agregações e cláusulas, ou None se a consulta não
        puder ser analisada.
    """
    try:
        arvores = [a for a in sqlglot.parse(sql, read="duckdb") if a is not None]
    except sqlglot.errors.SqlglotError:
        return None
    if not arvores:
        return None
    arvore = arvores[0]
    apelidos = {a.alias.lower() for a in arvore.find_all(exp.Alias) if a.alias}
    ctes = {c.alias_or_name.lower() for c in arvore.find_all(exp.CTE)}
    literais = set()
    for lit in arvore.find_all(exp.Literal):
        if lit.is_string:
            literais.add(f"'{lit.this}'")
        else:
            try:
                f = float(lit.this)
                literais.add(str(int(f)) if f.is_integer() else repr(f))
            except ValueError:
                literais.add(lit.this)
    agregacoes = set()
    for ag in arvore.find_all(*_AGREGACOES):
        nome = type(ag).__name__.upper()
        if isinstance(ag, exp.Count) and ag.find(exp.Distinct):
            nome = "COUNT DISTINCT"
        agregacoes.add(nome)
    clausulas = set()
    for nome, tipo in (("GROUP BY", exp.Group), ("HAVING", exp.Having), ("ORDER BY", exp.Order),
                       ("LIMIT", exp.Limit), ("janela", exp.Window), ("subconsulta", exp.Subquery),
                       ("UNION", exp.Union)):
        if arvore.find(tipo):
            clausulas.add(nome)
    return {
        "tabelas": {t.name.lower() for t in arvore.find_all(exp.Table)} - ctes,
        "colunas": {c.name.lower() for c in arvore.find_all(exp.Column) if c.name and c.name.lower() not in apelidos},
        "valores": literais,
        "agregações": agregacoes,
        "cláusulas": clausulas,
    }


def _fmt(conjunto: set) -> str:
    """Formata um conjunto em ordem alfabética, entre chaves.

    Args:
        conjunto: Conjunto de textos.

    Returns:
        Texto como ``"{ano_obito, sexo}"``.
    """
    return "{" + ", ".join(sorted(conjunto)) + "}" if conjunto else "{}"


def diferencas_estruturais(sql_ref: str, sql_gerada: str) -> list[str]:
    """Lista o que difere na estrutura de duas consultas.

    Compara tabelas, colunas, valores literais, agregações e cláusulas. Apelidos,
    maiúsculas e espaços não contam.

    Args:
        sql_ref: Consulta de referência.
        sql_gerada: Consulta gerada.

    Returns:
        Uma descrição por elemento que difere; vazia se as duas tiverem a mesma
        estrutura.
    """
    if chave_sql(sql_ref).lower() == chave_sql(sql_gerada).lower():
        return []
    a, b = _tracos(sql_ref), _tracos(sql_gerada)
    if a is None or b is None:
        return ["não consegui analisar uma das consultas"]
    saida = []
    for campo in a:
        so_ref, so_ger = a[campo] - b[campo], b[campo] - a[campo]
        if so_ref or so_ger:
            partes = []
            if so_ref:
                partes.append(f"só na referência {_fmt(so_ref)}")
            if so_ger:
                partes.append(f"só na gerada {_fmt(so_ger)}")
            saida.append(f"{campo}: " + "; ".join(partes))
    return saida


def _normalizar_decisao(texto: str) -> str | None:
    """Interpreta o que o revisor escreveu na coluna ``decisao``.

    Args:
        texto: Texto da coluna (``certa``, ``errada``, ``ok``, ``falso positivo``...).

    Returns:
        ``"certa"``, ``"errada"`` ou None (vazia ou não reconhecida).
    """
    t = unicodedata.normalize("NFKD", (texto or "").strip().lower()).encode("ascii", "ignore").decode()
    if not t:
        return None
    if t in ("certa", "certo", "correta", "correto", "ok", "sim", "c"):
        return "certa"
    if t in ("errada", "errado", "incorreta", "incorreto", "falso positivo", "fp", "nao", "e"):
        return "errada"
    return None


def ler_decisoes(pasta: Path) -> dict[tuple[str, str], dict]:
    """Lê as decisões já anotadas em ``revisao_manual.csv``.

    Args:
        pasta: Pasta dos resultados.

    Returns:
        Um dicionário por ``(id, SQL gerada normalizada)`` com a decisão
        interpretada, o texto original e a observação. Vazio se o arquivo não
        existir.
    """
    arquivo = pasta / ARQUIVO_REVISAO
    if not arquivo.exists():
        return {}
    decisoes = {}
    with open(arquivo, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter=";"):
            chave = (r.get("id", ""), chave_sql(r.get("sql_gerada")))
            decisoes[chave] = {"decisao": _normalizar_decisao(r.get("decisao", "")),
                               "texto": (r.get("decisao") or "").strip(),
                               "observacao": (r.get("observacao") or "").strip()}
    return decisoes


def casos_para_revisao(registros: list[dict]) -> dict[tuple[str, str], dict]:
    """Separa os possíveis falsos positivos para revisão manual.

    São as tentativas julgadas corretas pela comparação de resultados cuja SQL
    difere da referência na estrutura. Cada SQL distinta de cada pergunta aparece
    uma vez, com as configurações e tentativas em que apareceu.

    Args:
        registros: Respostas da avaliação (sem a revisão aplicada).

    Returns:
        Um dicionário por ``(id, SQL gerada normalizada)``.
    """
    casos: dict[tuple[str, str], dict] = {}
    analisadas: dict[tuple[str, str], list[str]] = {}
    for r in registros:
        for t in r["tentativas"]:
            if not t["correta"] or not t["sql"]:
                continue
            chave = (r["id"], chave_sql(t["sql"]))
            if chave not in analisadas:
                analisadas[chave] = diferencas_estruturais(r["sql_referencia"], t["sql"])
            if not analisadas[chave]:
                continue
            caso = casos.setdefault(chave, {
                "id": r["id"], "nivel": r["nivel"], "pergunta": r["pergunta"],
                "sql_referencia": r["sql_referencia"], "sql_gerada": t["sql"],
                "diferencas": analisadas[chave], "onde": set(),
            })
            caso["onde"].add(f"{r['configuracao']}#{t['numero']}")
    return casos


def aplicar_revisao(registros: list[dict], decisoes: dict) -> list[dict]:
    """Aplica as decisões da revisão manual aos acertos.

    As tentativas marcadas como erradas passam a ``correta = False``, e os acertos
    da primeira tentativa e da resposta final são refeitos.

    Args:
        registros: Respostas da avaliação.
        decisoes: Saída de `ler_decisoes`.

    Returns:
        Cópia dos registros com as decisões aplicadas (os originais não mudam).
    """
    erradas = {k for k, d in decisoes.items() if d["decisao"] == "errada"}
    if not erradas:
        return registros
    saida = []
    for r in registros:
        r = copy.deepcopy(r)
        for t in r["tentativas"]:
            if t["correta"] and (r["id"], chave_sql(t["sql"])) in erradas:
                t["correta"] = False
                t["revisada_errada"] = True
        r["correta_primeira"] = r["tentativas"][0]["correta"]
        r["correta_final"] = r["tentativas"][-1]["correta"]
        saida.append(r)
    return saida


def escrever_revisao(casos: dict, decisoes: dict, pasta: Path) -> dict:
    """Grava ``revisao_manual.csv``, preservando as decisões já anotadas.

    Args:
        casos: Saída de `casos_para_revisao`.
        decisoes: Saída de `ler_decisoes`.
        pasta: Pasta dos resultados.

    Returns:
        Contagens: ``casos``, ``certa``, ``errada`` e ``pendente``.
    """
    ordem = sorted(casos.values(), key=lambda c: (c["id"], c["sql_gerada"]))
    contagem = Counter()
    with open(pasta / ARQUIVO_REVISAO, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "nivel", "pergunta", "onde_apareceu", "diferencas", "sql_referencia", "sql_gerada",
                    "decisao", "observacao"])
        for c in ordem:
            d = decisoes.get((c["id"], chave_sql(c["sql_gerada"])), {})
            contagem[d.get("decisao") or "pendente"] += 1
            w.writerow([c["id"], c["nivel"], c["pergunta"], " ".join(sorted(c["onde"])), " | ".join(c["diferencas"]),
                        c["sql_referencia"], c["sql_gerada"], d.get("texto", ""), d.get("observacao", "")])
    return {"casos": len(ordem), "certa": contagem["certa"], "errada": contagem["errada"],
            "pendente": contagem["pendente"]}


# ------------------------------------------------------------------ execução
class Avaliador:
    """Roda as perguntas de teste e grava as respostas.

    Attributes:
        sistema: Sistema a avaliar (veja `criar_sistema`).
        cfg: Configuração.
        log: Função que recebe as mensagens de progresso.
        pasta: Pasta dos resultados.
        arquivo: ``respostas.jsonl``, com uma resposta por linha.
    """
    def __init__(self, sistema, cfg: Config, log=print):
        """Prepara o avaliador e cria a pasta de resultados.

        Args:
            sistema: Sistema a avaliar.
            cfg: Configuração.
            log: Função para as mensagens de progresso.
        """
        self.sistema, self.cfg, self.log = sistema, cfg, log
        self.pasta = cfg.pasta_resultados
        self.pasta.mkdir(parents=True, exist_ok=True)
        self.arquivo = self.pasta / "respostas.jsonl"
        self._refs: dict[str, dict] = {}

    def _referencia(self, q: dict) -> dict:
        """Executa a consulta de referência de uma pergunta, uma única vez.

        Args:
            q: Pergunta, com ``id`` e ``sql``.

        Returns:
            Colunas e linhas da referência, guardadas para as próximas comparações.

        Raises:
            RuntimeError: Se a consulta de referência falhar.
        """
        if q["id"] not in self._refs:
            r = self.sistema.banco.executar(q["sql"], tempo_limite=120, max_linhas=20000)
            if not r.ok:
                raise RuntimeError(f"A SQL de referência de {q['id']} falhou: {r.erro}")
            self._refs[q["id"]] = {"colunas": r.colunas, "linhas": r.linhas}
        return self._refs[q["id"]]

    def _correta(self, sql: str, q: dict) -> bool:
        """Diz se uma consulta gerada acertou a pergunta.

        Args:
            sql: Consulta gerada.
            q: Pergunta, com a referência e a indicação de ordem.

        Returns:
            True se a consulta rodou e o resultado bate com o da referência.
        """
        if not sql:
            return False
        ref = self._referencia(q)
        r = self.sistema.banco.executar(sql, tempo_limite=self.cfg.tempo_limite_sql, max_linhas=20000)
        if not r.ok:
            return False
        return resultados_iguais(ref["linhas"], r.colunas, r.linhas, q["ordenado"],
                                 self.cfg.comparacao_tolerante, len(ref["colunas"]))

    def concluidas(self) -> set[tuple[str, str]]:
        """Lista o que já está em ``respostas.jsonl``.

        Returns:
            Pares (id da pergunta, configuração) já respondidos.
        """
        feitas = set()
        if self.arquivo.exists():
            for linha in self.arquivo.read_text(encoding="utf-8").splitlines():
                if linha.strip():
                    d = json.loads(linha)
                    feitas.add((d["id"], d["configuracao"]))
        return feitas

    def rodar(self, configuracoes: list[str], perguntas: list[dict]) -> None:
        """Responde às perguntas em cada configuração e grava cada resposta.

        Perguntas cuja referência falha ficam de fora, com um aviso. Pares já
        respondidos são pulados. Cada registro guarda a pergunta, as consultas de
        cada tentativa, as decisões e justificativas das duas camadas, se cada
        tentativa estava certa, a confiança, as chamadas e os tempos. O progresso
        mostra uma estimativa do tempo restante.

        Args:
            configuracoes: Configurações a rodar, como ``["C1", "C3a"]``.
            perguntas: Perguntas de teste.

        Raises:
            ErroLLM: Se o Ollama falhar no meio; o que já foi feito fica salvo.
        """
        validas = []
        for q in perguntas:
            try:
                self._referencia(q)
                validas.append(q)
            except RuntimeError as e:
                self.log(f"  AVISO: {e}. A pergunta {q['id']} ficou de fora; corrija a SQL de referência.")
        perguntas = validas
        feitas = self.concluidas()
        pendentes = sum(1 for c in configuracoes for q in perguntas if (q["id"], c) not in feitas)
        total = len(configuracoes) * len(perguntas)
        self.log(f"{total - pendentes} de {total} já estavam feitas; faltam {pendentes}.")
        n, feitas_agora, tempo_gasto = 0, 0, 0.0
        for configuracao in configuracoes:
            self.log(f"\n== {configuracao}: {CONFIGURACOES[configuracao]} ==")
            for q in perguntas:
                n += 1
                if (q["id"], configuracao) in feitas:
                    continue
                inicio = time.perf_counter()
                estado = self.sistema.perguntar(q["pergunta"], configuracao)
                tentativas = []
                for t in estado["tentativas"]:
                    veredito = t["veredito"] or {}
                    tentativas.append({
                        "numero": t["numero"], "sql": t["sql"],
                        "camada1_ok": t["camada1"]["ok"], "camada1_erro": t["camada1"]["tipo_erro"],
                        "camada1_mensagem": t["camada1"].get("mensagem"),
                        "decisao": veredito.get("decisao"),
                        "tipo_erro_juiz": veredito.get("tipo_erro"),
                        "juiz_justificativa": veredito.get("justificativa"),
                        "juiz_clausula": veredito.get("clausula"),
                        "juiz_sugestao": veredito.get("sugestao"),
                        "veredito_invalido": bool(veredito.get("invalido")),
                        "aceita": t["aceita"],
                        "correta": self._correta(t["sql"], q),
                    })
                final = estado["final"]
                registro = {
                    "id": q["id"], "nivel": q["nivel"], "configuracao": configuracao,
                    "pergunta": q["pergunta"], "sql_referencia": q["sql"],
                    "sql_final": final["sql"], "correta_final": tentativas[-1]["correta"],
                    "correta_primeira": tentativas[0]["correta"], "confianca": final["confianca"],
                    "n_tentativas": len(tentativas), "chamadas": final["chamadas"],
                    "segundos": round(time.perf_counter() - inicio, 2),
                    "segundos_llm": final["segundos_llm"], "tentativas": tentativas,
                    "modelo_gerador": self.cfg.gerador,
                    "modelo_juiz": self.cfg.modelo_juiz(configuracao) if configuracao in ("C3a", "C3b") else None,
                    "quando": datetime.now().isoformat(timespec="seconds"),
                }
                with open(self.arquivo, "a", encoding="utf-8") as f:
                    f.write(json.dumps(registro, ensure_ascii=False) + "\n")
                feitas_agora += 1
                tempo_gasto += registro["segundos"]
                restantes = pendentes - feitas_agora
                eta = tempo_gasto / feitas_agora * restantes / 60
                marca = "certo" if registro["correta_final"] else "errado"
                self.log(f"  [{n}/{total}] {q['id']} {marca} ({registro['n_tentativas']} tentativa(s), "
                         f"{registro['segundos']:.1f} s) | faltam {restantes}, cerca de {eta:.0f} min")


# ------------------------------------------------------------------ métricas
def carregar_registros(arquivo: Path) -> list[dict]:
    """Lê as respostas gravadas.

    Args:
        arquivo: Arquivo ``respostas.jsonl``.

    Returns:
        Um dicionário por resposta, ou lista vazia se o arquivo não existir.
    """
    if not arquivo.exists():
        return []
    return [json.loads(l) for l in arquivo.read_text(encoding="utf-8").splitlines() if l.strip()]


def calcular_metricas(registros: list[dict], k: int) -> dict:
    """Calcula as métricas de cada configuração.

    As taxas q e s consideram todas as tentativas julgadas (as duas camadas
    juntas). As versões da camada 2, ``q_camada2`` e ``s_camada2``, usam só as
    tentativas que passaram pela camada 1.

    Args:
        registros: Respostas lidas de ``respostas.jsonl``.
        k: Número máximo de novas tentativas, para a acurácia prevista.

    Returns:
        Para cada configuração: acertos e acurácia final (``ex``), acurácia da
        primeira tentativa (``p``), transições entre a primeira tentativa e a
        final, q e s, q e s da camada 2, acurácia prevista, rejeições por camada,
        vereditos ilegíveis, médias de chamadas e de tempo, proporção de
        respostas com aviso, acurácia com e sem aviso e acertos por nível.
    """
    por_cfg: dict[str, list[dict]] = {}
    for r in registros:
        por_cfg.setdefault(r["configuracao"], []).append(r)
    metricas = {}
    for cfg_nome, regs in sorted(por_cfg.items(), key=lambda x: list(CONFIGURACOES).index(x[0])):
        n = len(regs)
        acertos = sum(r["correta_final"] for r in regs)
        primeira = sum(r["correta_primeira"] for r in regs)
        trans = Counter(("c" if r["correta_primeira"] else "e") + ("c" if r["correta_final"] else "e") for r in regs)
        julgadas = [t for r in regs for t in r["tentativas"] if t["aceita"] is not None]
        corretas = [t for t in julgadas if t["correta"]]
        erradas = [t for t in julgadas if not t["correta"]]
        q = sum(not t["aceita"] for t in corretas) / len(corretas) if corretas else None
        s = sum(t["aceita"] for t in erradas) / len(erradas) if erradas else None
        # Só a camada 2 (LLM), entre as tentativas que passaram pela camada 1
        corretas2 = [t for t in corretas if t["camada1_ok"]]
        erradas2 = [t for t in erradas if t["camada1_ok"]]
        q2 = sum(not t["aceita"] for t in corretas2) / len(corretas2) if corretas2 else None
        s2 = sum(t["aceita"] for t in erradas2) / len(erradas2) if erradas2 else None
        p = primeira / n if n else 0.0
        prevista = acuracia_prevista(p, q, s, k) if (q is not None and s is not None) else None
        rej_c1 = sum(1 for t in julgadas if not t["camada1_ok"])
        rej_c2 = sum(1 for t in julgadas if t["camada1_ok"] and t["decisao"] == "rejeitar")
        confiaveis = [r for r in regs if r["confianca"] == "confiavel"]
        baixas = [r for r in regs if r["confianca"] == "baixa"]
        niveis = {}
        for nivel in sorted({r["nivel"] for r in regs}):
            rn = [r for r in regs if r["nivel"] == nivel]
            niveis[nivel] = (sum(r["correta_final"] for r in rn), len(rn))
        metricas[cfg_nome] = {
            "n": n, "acertos": acertos, "ex": acertos / n if n else 0.0, "p": p, "transicoes": dict(trans),
            "ex_ic95": wilson(acertos, n), "p_ic95": wilson(primeira, n),
            "niveis_ic95": {nv: wilson(a, t) for nv, (a, t) in niveis.items()},
            "q": q, "s": s, "n_corretas_julgadas": len(corretas), "n_erradas_julgadas": len(erradas),
            "q_camada2": q2, "s_camada2": s2,
            "prevista": prevista, "rejeicoes_camada1": rej_c1, "rejeicoes_camada2": rej_c2,
            "vereditos_invalidos": sum(t["veredito_invalido"] for t in julgadas),
            "chamadas_media": sum(r["chamadas"] for r in regs) / n if n else 0.0,
            "segundos_media": sum(r["segundos"] for r in regs) / n if n else 0.0,
            "segundos_llm_media": sum(r.get("segundos_llm", 0) for r in regs) / n if n else 0.0,
            "pct_baixa": len(baixas) / n if n else 0.0,
            "ex_confiaveis": (sum(r["correta_final"] for r in confiaveis), len(confiaveis)),
            "ex_baixas": (sum(r["correta_final"] for r in baixas), len(baixas)),
            "niveis": niveis,
        }
    return metricas


def comparacoes(registros: list[dict]) -> list[dict]:
    """Compara pares de configurações com o teste de McNemar exato.

    Os pares são C1 x C3a, C2 x C3a, C3a x C3b e C1 x C2. Os valores-p recebem a
    correção de Holm.

    Args:
        registros: Respostas lidas de ``respostas.jsonl``.

    Returns:
        Um dicionário por par presente, com perguntas em comum, acertos só de
        cada lado, valor-p e valor-p ajustado.
    """
    pares = [("C1", "C3a"), ("C2", "C3a"), ("C3a", "C3b"), ("C1", "C2")]
    por = {}
    for r in registros:
        por.setdefault(r["configuracao"], {})[r["id"]] = r["correta_final"]
    linhas = []
    for a, b in pares:
        if a not in por or b not in por:
            continue
        comuns = sorted(set(por[a]) & set(por[b]))
        ambas = sum(1 for i in comuns if por[a][i] and por[b][i])
        so_a = sum(1 for i in comuns if por[a][i] and not por[b][i])
        so_b = sum(1 for i in comuns if por[b][i] and not por[a][i])
        nenhuma = len(comuns) - ambas - so_a - so_b
        # diferença (2ª - 1ª): positiva quando a segunda configuração acerta mais
        ic = ic_diferenca_pareada(ambas, so_b, so_a, nenhuma)
        linhas.append({"par": f"{a} x {b}", "n": len(comuns), "ambas": ambas, "so_a": so_a, "so_b": so_b,
                       "nenhuma": nenhuma, "dif": ic[0] if ic else None,
                       "dif_ic95": (ic[1], ic[2]) if ic else None,
                       "p": mcnemar_exato(so_a, so_b)})
    ajustados = holm([l["p"] for l in linhas]) if linhas else []
    for l, pa in zip(linhas, ajustados):
        l["p_holm"] = pa
    return linhas


def _pct(x) -> str:
    """Formata uma proporção como porcentagem, para o relatório.

    Args:
        x: Proporção entre 0 e 1, ou None.

    Returns:
        Texto como ``"82.0%"``, ou ``"n/d"``.
    """
    return "n/d" if x is None else f"{100 * x:.1f}%"


def _ic(par) -> str:
    """Formata um intervalo de confiança de proporção para o Markdown.

    Args:
        par: Limites (inferior, superior) entre 0 e 1, ou None.

    Returns:
        Texto como ``"73.3–88.3%"``, ou ``"n/d"``.
    """
    return "n/d" if not par else f"{100 * par[0]:.1f}–{100 * par[1]:.1f}%"


def _pp(x) -> str:
    """Formata uma diferença de proporções em pontos percentuais, com sinal.

    Args:
        x: Diferença entre -1 e 1.

    Returns:
        Texto como ``"+32.0 p.p."``.
    """
    return f"{100 * x:+.1f} p.p."


def escrever_relatorio(registros: list[dict], pasta: Path, k: int) -> Path:
    """Escreve os arquivos de resultado da avaliação.

    Gera ``relatorio.md`` (tabelas em Markdown), ``por_pergunta.csv``,
    ``resumo.json`` (métricas e comparações), ``tabelas_artigo.tex`` e
    ``revisao_manual.csv``. Antes das métricas, aplica as decisões já anotadas
    em ``revisao_manual.csv``: as respostas marcadas como erradas passam a
    contar como erro em todas as tabelas.

    Args:
        registros: Respostas a incluir.
        pasta: Pasta dos resultados.
        k: Número máximo de novas tentativas.

    Returns:
        Caminho do ``relatorio.md``.
    """
    # Revisão manual: os casos são apontados sobre as respostas originais; as decisões
    # já anotadas em revisao_manual.csv corrigem os acertos antes das métricas.
    decisoes = ler_decisoes(pasta)
    casos = casos_para_revisao(registros)
    revisao = escrever_revisao(casos, decisoes, pasta)
    registros = aplicar_revisao(registros, decisoes)
    pendentes = {k_ for k_ in casos if (decisoes.get(k_) or {}).get("decisao") is None}

    metricas = calcular_metricas(registros, k)
    pares = comparacoes(registros)
    L = [f"# Resultados da avaliação ({datetime.now():%d/%m/%Y %H:%M})", ""]
    if registros:
        L += [f"Modelo do gerador: {registros[-1]['modelo_gerador']}. Limite de novas tentativas: k = {k}.",
              "O tempo de modelo soma a duração de cada chamada ao LLM, inclusive as que vieram do cache",
              "(o cache guarda a duração original), para a comparação entre configurações ser justa.", ""]
    if revisao["pendente"]:
        L += [f"**Atenção:** {revisao['pendente']} caso(s) aguardam revisão manual em `{ARQUIVO_REVISAO}` "
              "e, por enquanto, contam como acerto. Veja a seção \"Revisão manual\" no fim.", ""]
    L += ["## Acurácia de execução", "",
          "Intervalos de confiança de 95% pelo método de Wilson.", "",
          "| Config. | Perguntas | Acurácia final | IC 95% | Acurácia da 1ª tentativa (p) | IC 95% de p | Chamadas (média) | Tempo de modelo (s) |",
          "|---|---|---|---|---|---|---|---|"]
    for c, m in metricas.items():
        L.append(f"| {c} | {m['n']} | {_pct(m['ex'])} ({m['acertos']}) | {_ic(m['ex_ic95'])} | {_pct(m['p'])} | "
                 f"{_ic(m['p_ic95'])} | {m['chamadas_media']:.2f} | {m['segundos_llm_media']:.1f} |")
    niveis = sorted({n for m in metricas.values() for n in m["niveis"]})
    if niveis:
        L += ["", "## Acurácia por nível de dificuldade", "",
              "Entre colchetes, o IC 95% de Wilson.", "",
              "| Config. | " + " | ".join(f"Nível {n}" for n in niveis) + " |",
              "|---|" + "---|" * len(niveis)]
        for c, m in metricas.items():
            celulas = []
            for n in niveis:
                a, t = m["niveis"].get(n, (0, 0))
                celulas.append(f"{_pct(a / t) if t else 'n/d'} ({a}/{t}) [{_ic(m['niveis_ic95'].get(n))}]")
            L.append(f"| {c} | " + " | ".join(celulas) + " |")
    L += ["", "## O que a verificação fez", "",
          "Transições entre a primeira tentativa e a resposta final (c = certo, e = errado).", "",
          "| Config. | c→c | e→c (corrigiu) | c→e (estragou) | e→e | Rejeições camada 1 | Rejeições camada 2 | Vereditos ilegíveis |",
          "|---|---|---|---|---|---|---|---|"]
    for c, m in metricas.items():
        t = m["transicoes"]
        L.append(f"| {c} | {t.get('cc', 0)} | {t.get('ec', 0)} | {t.get('ce', 0)} | {t.get('ee', 0)} | "
                 f"{m['rejeicoes_camada1']} | {m['rejeicoes_camada2']} | {m['vereditos_invalidos']} |")
    L += ["", "## O verificador como classificador", "",
          "q = rejeitou consulta correta; s = aceitou consulta errada. O verificador só ajuda se s + q < 1.",
          "As colunas q e s tratam as duas camadas juntas; q2 e s2 medem só a camada 2 (LLM), entre as",
          "tentativas que passaram pela camada 1. A acurácia prevista usa a equação de Zheng et al.",
          "com o p medido na primeira tentativa.", "",
          "| Config. | q | s | s + q | q2 | s2 | Corretas julgadas | Erradas julgadas | Acurácia prevista | Acurácia observada |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for c, m in metricas.items():
        if m["q"] is None and m["s"] is None:
            continue
        soma = (m["q"] or 0) + (m["s"] or 0)
        L.append(f"| {c} | {_pct(m['q'])} | {_pct(m['s'])} | {soma:.2f} | {_pct(m['q_camada2'])} | {_pct(m['s_camada2'])} | {m['n_corretas_julgadas']} | "
                 f"{m['n_erradas_julgadas']} | {_pct(m['prevista'])} | {_pct(m['ex'])} |")
    L += ["", "## Aviso de baixa confiança", "",
          "| Config. | Respostas com aviso | Acurácia sem aviso | Acurácia com aviso |", "|---|---|---|---|"]
    for c, m in metricas.items():
        if c == "C1":
            continue
        a1, t1 = m["ex_confiaveis"]
        a2, t2 = m["ex_baixas"]
        L.append(f"| {c} | {_pct(m['pct_baixa'])} | {_pct(a1 / t1) if t1 else 'n/d'} ({a1}/{t1}) | {_pct(a2 / t2) if t2 else 'n/d'} ({a2}/{t2}) |")
    if pares:
        L += ["", "## Comparações pareadas: diferença de acurácia e teste de McNemar exato (correção de Holm)", "",
              "Diferença = acurácia da 2ª configuração menos a da 1ª, com IC 95% de Newcombe para proporções pareadas.",
              "Um IC que inclui zero, ou um p não significativo, não indica ausência de efeito: com cerca de 100",
              "perguntas, o teste só detecta diferenças grandes.", "",
              "| Comparação | Perguntas | Só a 1ª acertou | Só a 2ª acertou | Diferença | IC 95% da diferença | p | p ajustado (Holm) |",
              "|---|---|---|---|---|---|---|---|"]
        for l in pares:
            dif = "n/d" if l["dif"] is None else _pp(l["dif"])
            ic = "n/d" if not l["dif_ic95"] else f"{_pp(l['dif_ic95'][0])} a {_pp(l['dif_ic95'][1])}"
            L.append(f"| {l['par']} | {l['n']} | {l['so_a']} | {l['so_b']} | {dif} | {ic} | {l['p']:.4f} | {l['p_holm']:.4f} |")
    L += ["", "## Revisão manual", "",
          "Respostas julgadas certas pela comparação automática, mas cuja SQL difere da referência na estrutura",
          "(tabelas, colunas, valores, agregações ou cláusulas). Podem ser falsos positivos: consultas diferentes",
          f"que devolvem, por coincidência, o mesmo resultado. Cada SQL distinta aparece uma vez em `{ARQUIVO_REVISAO}`;",
          "preencha a coluna `decisao` com `certa` ou `errada` e rode `relatorio` de novo. As marcadas como `errada`",
          "passam a contar como erro em todas as tabelas acima (inclusive nas transições, em q e em s).", "",
          "| Casos apontados | Revisados: certa | Revisados: errada | Pendentes |", "|---|---|---|---|",
          f"| {revisao['casos']} | {revisao['certa']} | {revisao['errada']} | {revisao['pendente']} |"]
    destino = pasta / "relatorio.md"
    destino.write_text("\n".join(L) + "\n", encoding="utf-8")

    with open(pasta / "por_pergunta.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "nivel", "configuracao", "correta_final", "correta_primeira", "confianca",
                    "tentativas", "chamadas", "segundos", "revisao_pendente", "pergunta", "sql_final", "sql_referencia"])
        for r in registros:
            pendente = int((r["id"], chave_sql(r["sql_final"])) in pendentes)
            w.writerow([r["id"], r["nivel"], r["configuracao"], int(r["correta_final"]), int(r["correta_primeira"]),
                        r["confianca"], r["n_tentativas"], r["chamadas"], r["segundos"], pendente, r["pergunta"],
                        r["sql_final"], r["sql_referencia"]])
    with open(pasta / "resumo.json", "w", encoding="utf-8") as f:
        json.dump({"metricas": metricas, "mcnemar": pares, "revisao_manual": revisao}, f,
                  ensure_ascii=False, indent=2, default=str)
    escrever_tabelas_latex(metricas, pares, pasta)
    return destino


def _pc(x, casas: int = 1) -> str:
    r"""Formata uma proporção como porcentagem para o LaTeX.

    Args:
        x: Proporção entre 0 e 1, ou None.
        casas: Casas decimais.

    Returns:
        Texto com vírgula decimal e ``\%``, como ``"82,0\%"``, ou ``"n/d"``.
    """
    return "n/d" if x is None else f"{100 * x:.{casas}f}".replace(".", ",") + "\\%"


def _ic_tex(par) -> str:
    r"""Formata um intervalo de confiança de proporção para o LaTeX.

    Args:
        par: Limites (inferior, superior) entre 0 e 1, ou None.

    Returns:
        Texto como ``"73,3--88,3"`` (em pontos percentuais), ou ``"n/d"``.
    """
    if not par:
        return "n/d"
    return f"{100 * par[0]:.1f}--{100 * par[1]:.1f}".replace(".", ",")


def _pp_tex(x) -> str:
    """Formata uma diferença de proporções em pontos percentuais, com sinal, para o LaTeX.

    Args:
        x: Diferença entre -1 e 1, ou None.

    Returns:
        Texto como ``"+32,0"`` ou ``"$-$4,0"``, ou ``"n/d"``.
    """
    if x is None:
        return "n/d"
    texto = f"{100 * abs(x):.1f}".replace(".", ",")
    return ("$-$" if x < 0 else "+") + texto


def _num(x, casas: int = 2) -> str:
    """Formata um número com vírgula decimal, para o LaTeX.

    Args:
        x: Número, ou None.
        casas: Casas decimais.

    Returns:
        Texto como ``"0,21"``, ou ``"n/d"``.
    """
    return "n/d" if x is None else f"{x:.{casas}f}".replace(".", ",")


def escrever_tabelas_latex(metricas: dict, pares: list[dict], pasta: Path) -> Path:
    """Escreve as tabelas do artigo em ``tabelas_artigo.tex``, no estilo booktabs.

    São três tabelas: acurácia por configuração e por nível, com o IC 95% de
    Wilson da acurácia final (``tab:resultados``), o verificador como
    classificador (``tab:verificador``) e as comparações pareadas, com a
    diferença de acurácia, o IC 95% de Newcombe e o teste de McNemar
    (``tab:mcnemar``). As duas últimas só aparecem quando há dados para elas.

    Args:
        metricas: Saída de `calcular_metricas`.
        pares: Saída de `comparacoes`.
        pasta: Pasta dos resultados.

    Returns:
        Caminho do arquivo gerado.
    """
    niveis = sorted({n for m in metricas.values() for n in m["niveis"]})
    L = ["% Gerado pelo SimJudge a partir de resultados/respostas.jsonl", ""]
    L += ["\\begin{table}[ht]", "\\centering", "\\caption{Acurácia de execução por configuração e por nível}",
          "\\label{tab:resultados}", "\\footnotesize",
          "\\begin{tabular}{@{}l" + "r" * (4 + len(niveis)) + "@{}}", "\\toprule",
          "\\textbf{Config.} & \\textbf{Final} & \\textbf{IC 95\\%} & \\textbf{1ª tent.} & "
          + " & ".join(f"\\textbf{{N{n}}}" for n in niveis) + " & \\textbf{Cham.} \\\\", "\\midrule"]
    for c, m in metricas.items():
        celulas = [_pc(a / t) if t else "n/d" for a, t in (m["niveis"].get(n, (0, 0)) for n in niveis)]
        L.append(f"{c} & {_pc(m['ex'])} & {_ic_tex(m.get('ex_ic95'))} & {_pc(m['p'])} & " + " & ".join(celulas)
                 + f" & {_num(m['chamadas_media'])} \\\\")
    L += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]
    com_juiz = {c: m for c, m in metricas.items() if m["q"] is not None or m["s"] is not None}
    if com_juiz:
        L += ["\\begin{table}[ht]", "\\centering", "\\caption{O que a verificação fez e o verificador como classificador}",
              "\\label{tab:verificador}", "\\footnotesize",
              "\\begin{tabular}{@{}lrrrrrrrr@{}}", "\\toprule",
              "\\textbf{Config.} & \\textbf{e$\\rightarrow$c} & \\textbf{c$\\rightarrow$e} & $q$ & $s$ & $q_2$ & $s_2$ & \\textbf{Prevista} & \\textbf{Observada} \\\\",
              "\\midrule"]
        for c, m in com_juiz.items():
            t = m["transicoes"]
            L.append(f"{c} & {t.get('ec', 0)} & {t.get('ce', 0)} & {_num(m['q'])} & {_num(m['s'])} & "
                     f"{_num(m['q_camada2'])} & {_num(m['s_camada2'])} & {_pc(m['prevista'])} & {_pc(m['ex'])} \\\\")
        L += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]
    if pares:
        L += ["\\begin{table}[ht]", "\\centering", "\\caption{Comparações pareadas: diferença de acurácia (B $-$ A, em p.p.), IC 95\\% de Newcombe e teste de McNemar exato com correção de Holm}",
              "\\label{tab:mcnemar}", "\\footnotesize",
              "\\begin{tabular}{@{}lrrrrrr@{}}", "\\toprule",
              "\\textbf{Comparação (A x B)} & \\textbf{Só A acertou} & \\textbf{Só B acertou} & \\textbf{Diferença} & \\textbf{IC 95\\%} & $p$ & $p$ \\textbf{(Holm)} \\\\", "\\midrule"]
        for l in pares:
            ic = l.get("dif_ic95")
            ic_txt = f"{_pp_tex(ic[0])} a {_pp_tex(ic[1])}" if ic else "n/d"
            L.append(f"{l['par']} & {l['so_a']} & {l['so_b']} & {_pp_tex(l.get('dif'))} & {ic_txt} & "
                     f"{_num(l['p'], 3)} & {_num(l['p_holm'], 3)} \\\\")
        L += ["\\bottomrule", "\\end{tabular}", "\\end{table}", ""]
    destino = pasta / "tabelas_artigo.tex"
    destino.write_text("\n".join(L), encoding="utf-8")
    return destino


def registrar_ambiente(cfg: Config, sistema, pasta: Path) -> Path:
    """Guarda em ``ambiente.json`` o ambiente da execução, para o artigo.

    Registra data, versão do Python, sistema, processador, placa de vídeo (pelo
    nvidia-smi, se houver), versão do Ollama e modelos instalados, versões das
    bibliotecas, parâmetros usados e metadados da base com o total de óbitos.

    Args:
        cfg: Configuração.
        sistema: Sistema avaliado.
        pasta: Pasta dos resultados.

    Returns:
        Caminho do arquivo gerado.
    """
    import platform
    import subprocess
    import sys

    ambiente = {"quando": datetime.now().isoformat(timespec="seconds"),
                "python": sys.version.split()[0], "sistema": platform.platform(),
                "processador": platform.processor()}
    try:
        saida = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
                               capture_output=True, text=True, timeout=10)
        ambiente["gpu"] = [l.strip() for l in saida.stdout.splitlines() if l.strip()]
    except (OSError, subprocess.SubprocessError):
        ambiente["gpu"] = []
    llm = sistema.llm
    if hasattr(llm, "versao"):
        try:
            ambiente["ollama"] = llm.versao()
            ambiente["modelos"] = llm.modelos_detalhados()
        except ErroLLM as e:
            ambiente["ollama"] = f"indisponível: {e}"
    try:
        from importlib.metadata import version
        ambiente["bibliotecas"] = {p: version(p) for p in ("langgraph", "duckdb", "sqlglot", "pyreaddbc", "dbfread")}
    except Exception:  # noqa: BLE001
        pass
    ambiente["parametros"] = {
        "gerador": cfg.gerador, "juiz_mesmo": cfg.juiz_mesmo, "juiz_outro": cfg.juiz_outro,
        "embeddings": cfg.embeddings, "k": cfg.k, "n_exemplos": cfg.n_exemplos, "contexto": cfg.contexto,
        "temperatura": 0, "semente": 42, "tempo_limite_sql_s": cfg.tempo_limite_sql,
        "linhas_para_juiz": cfg.linhas_para_juiz, "comparacao_tolerante": cfg.comparacao_tolerante,
    }
    ambiente["base"] = dict(sistema.banco.metadados)
    ambiente["base"]["total_obitos"] = sistema.banco.total_obitos
    destino = pasta / "ambiente.json"
    destino.write_text(json.dumps(ambiente, ensure_ascii=False, indent=2), encoding="utf-8")
    return destino


def avaliar(cfg: Config, configuracoes: list[str], limite: int | None = None, niveis: list[int] | None = None,
            novo: bool = False, sistema=None, log=print) -> Path:
    """Roda a avaliação completa e escreve o relatório.

    Lê as perguntas de teste, aplica os filtros, registra o ambiente, roda as
    configurações pedidas e escreve os arquivos de resultado com todas as
    respostas gravadas para essas perguntas, inclusive as de execuções
    anteriores. Se o Ollama falhar no meio, a avaliação para, avisa e mesmo
    assim escreve o relatório com o que já foi feito.

    Args:
        cfg: Configuração.
        configuracoes: Configurações a rodar.
        limite: Usa só as primeiras perguntas, para um teste rápido.
        niveis: Usa só os níveis indicados.
        novo: Guarda o ``respostas.jsonl`` atual com data e hora no nome e
            começa do zero.
        sistema: Sistema já montado. None monta um com `criar_sistema`.
        log: Função para as mensagens de progresso.

    Returns:
        Caminho do ``relatorio.md``.
    """
    from .grafo import criar_sistema

    sistema = sistema or criar_sistema(cfg)
    if getattr(sistema.banco, "sintetica", False):
        log("ATENÇÃO: a base é SINTÉTICA. Use os resultados só para testar o programa.")
    if sistema.recuperador.aviso:
        log(sistema.recuperador.aviso)
    perguntas = ler_perguntas(cfg.pasta_conjuntos / "perguntas_teste.csv")
    if niveis:
        perguntas = [q for q in perguntas if q["nivel"] in niveis]
    if limite:
        perguntas = perguntas[:limite]
    avaliador = Avaliador(sistema, cfg, log)
    if novo and avaliador.arquivo.exists():
        antigo = avaliador.arquivo.with_name(f"respostas_{datetime.now():%Y%m%d_%H%M%S}.jsonl")
        avaliador.arquivo.rename(antigo)
        log(f"Resultados anteriores guardados em {antigo.name}")
    try:
        registrar_ambiente(cfg, sistema, avaliador.pasta)
    except Exception as e:  # noqa: BLE001 (não pode impedir a avaliação)
        log(f"(não consegui registrar o ambiente: {e})")
    log(f"Avaliando {len(perguntas)} perguntas nas configurações {', '.join(configuracoes)}.")
    try:
        avaliador.rodar(configuracoes, perguntas)
    except ErroLLM as e:
        log(f"\nParei: {e}\nO que já foi feito está salvo; rode de novo para continuar de onde parou.")
    ids = {q["id"] for q in perguntas}
    registros = [r for r in carregar_registros(avaliador.arquivo) if r["id"] in ids]
    relatorio = escrever_relatorio(registros, avaliador.pasta, cfg.k)
    log(f"\nRelatório: {relatorio}")
    return relatorio
