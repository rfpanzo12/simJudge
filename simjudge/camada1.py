"""Camada 1 do Judge: checagens determinísticas, sem LLM.

A consulta passa por estas etapas, nesta ordem, e para na primeira falha:

1. análise com o SQLGlot (uma única consulta de leitura);
2. tabelas existentes;
3. códigos da CID-10 existentes;
4. valores de texto existentes nas colunas categóricas;
5. execução no DuckDB, com tempo-limite;
6. plausibilidade do resultado (vazio, contagem impossível, proporção fora
   de 0 a 100).

Na configuração C1 só as etapas 1 e 5 rodam.

Attributes:
    RE_CODIGO: Expressão de um código da CID-10 sem ponto (``I21``, ``I219``,
        ``A09X``).
    RE_PREFIXO_LIKE: Expressão de um prefixo de código usado com LIKE
        (``I2%``).
    MENSAGENS: Mensagem padrão de cada tipo de erro.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from .banco import Banco, ResultadoExecucao

RE_CODIGO = re.compile(r"^[A-Z][0-9]{2}[0-9X]?$")
RE_PREFIXO_LIKE = re.compile(r"^([A-Z][0-9]{0,3})[%_]+$")

MENSAGENS = {
    "sem_sql": "O gerador não devolveu nenhuma consulta SQL.",
    "sintaxe": "A consulta tem erro de sintaxe.",
    "nao_select": "Só é permitida uma única consulta SELECT.",
    "tabela_ou_coluna": "A consulta usa tabela ou coluna que não existe.",
    "codigo_cid": "A consulta usa código da CID-10 que não existe.",
    "valor_inexistente": "A consulta compara uma coluna com um valor que não existe na base.",
    "tempo_limite": "A consulta demorou demais.",
    "execucao": "A consulta falhou ao executar.",
    "resultado_vazio": "A consulta não devolveu nenhuma linha.",
    "resultado_implausivel": "O resultado não é plausível.",
}


@dataclass
class ResultadoCamada1:
    """Resultado da camada 1 para uma consulta.

    Attributes:
        ok: Se a consulta passou em todas as checagens.
        tipo_erro: Chave de `MENSAGENS` do problema encontrado, ou None.
        mensagem: Explicação do problema, que volta para o gerador.
        execucao: Resultado da execução, vazio se a consulta nem chegou a rodar.
    """
    ok: bool
    tipo_erro: str | None = None
    mensagem: str | None = None
    execucao: ResultadoExecucao = field(default_factory=ResultadoExecucao)

    def como_dict(self) -> dict:
        """Converte o resultado para um dicionário serializável.

        Usado no estado do grafo, na demonstração e no registro da avaliação. Guarda
        no máximo 200 linhas do resultado.

        Returns:
            Dicionário com situação, erro, colunas, linhas, total de linhas e duração.
        """
        return {
            "ok": self.ok,
            "tipo_erro": self.tipo_erro,
            "mensagem": self.mensagem,
            "colunas": self.execucao.colunas,
            "linhas": [list(l) for l in self.execucao.linhas[:200]],
            "total_linhas": self.execucao.total_linhas,
            "segundos": round(self.execucao.segundos, 3),
        }


def _sem_acento(s: str) -> str:
    """Tira acentos e passa o texto para minúsculas.

    Args:
        s: Texto original.

    Returns:
        O texto normalizado, usado para comparar valores e nomes de colunas.
    """
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn").lower()


def _normalizar_codigo(v: str) -> str:
    """Normaliza um código da CID-10.

    Tira pontos e espaços, passa para maiúsculas e troca códigos de 4
    caracteres terminados em X pela categoria (``A09X`` vira ``A09``).

    Args:
        v: Código como aparece na consulta.

    Returns:
        O código normalizado.
    """
    v = v.strip().upper().replace(".", "")
    if len(v) == 4 and v.endswith("X"):
        v = v[:3]
    return v


def _cte_nomes(arvore: exp.Expression) -> set[str]:
    """Coleta os nomes das CTEs (cláusulas WITH) da consulta.

    Args:
        arvore: Árvore da consulta.

    Returns:
        Nomes das CTEs, em minúsculas, para não confundi-las com tabelas.
    """
    return {cte.alias_or_name.lower() for cte in arvore.find_all(exp.CTE)}


def analisar(sql: str) -> tuple[str | None, str | None, exp.Expression | None]:
    """Analisa a SQL com o SQLGlot, no dialeto do DuckDB.

    Se o SQLGlot não entender a consulta, a árvore volta None e a decisão fica
    para o DuckDB na execução, porque ele é a referência de sintaxe.

    Args:
        sql: Consulta escrita pelo gerador.

    Returns:
        Tupla (tipo_erro, mensagem, árvore). Sem problema, os dois primeiros são
        None. Uma consulta vazia, mais de uma instrução ou uma instrução que não
        é de leitura voltam com o tipo do erro.
    """
    if not sql or not sql.strip():
        return "sem_sql", MENSAGENS["sem_sql"], None
    try:
        arvores = [a for a in sqlglot.parse(sql, read="duckdb") if a is not None]
    except sqlglot.errors.SqlglotError:
        return None, None, None
    if len(arvores) != 1:
        return "nao_select", "Envie exatamente uma consulta (sem ponto e vírgula separando várias).", None
    if not isinstance(arvores[0], exp.Query):
        return "nao_select", MENSAGENS["nao_select"], arvores[0]
    return None, None, arvores[0]


def checar_tabelas(arvore: exp.Expression, banco: Banco) -> tuple[str | None, str | None]:
    """Confere se as tabelas usadas existem na base.

    As CTEs definidas na própria consulta não contam como tabelas.

    Args:
        arvore: Árvore da consulta.
        banco: Base com o catálogo.

    Returns:
        Tupla (tipo_erro, mensagem), com None nos dois quando tudo existe. A
        mensagem lista as tabelas disponíveis.
    """
    ctes = _cte_nomes(arvore)
    for tabela in arvore.find_all(exp.Table):
        nome = tabela.name.lower()
        if not nome or nome in ctes or not isinstance(tabela.this, exp.Identifier):
            continue
        if nome not in banco.tabelas:
            disponiveis = sorted(banco.tabelas - {"metadados", "cid10_codigos"})
            return "tabela_ou_coluna", f"A tabela '{tabela.name}' não existe. Tabelas disponíveis: {', '.join(disponiveis)}."
    return None, None


def checar_codigos_cid(arvore: exp.Expression, banco: Banco) -> tuple[str | None, str | None]:
    """Confere se os códigos da CID-10 citados existem.

    Considera literais de texto com formato de código e prefixos usados em LIKE.
    Um código de 3 caracteres precisa ser uma categoria válida; um de 4 precisa
    estar entre os códigos aceitos pela base.

    Args:
        arvore: Árvore da consulta.
        banco: Base com as categorias e os códigos aceitos.

    Returns:
        Tupla (tipo_erro, mensagem), com None nos dois quando tudo existe. A
        mensagem lista os códigos inválidos.
    """
    invalidos = []
    for lit in arvore.find_all(exp.Literal):
        if not lit.is_string:
            continue
        bruto = lit.this.strip().upper()
        if RE_CODIGO.match(bruto):
            cod = _normalizar_codigo(bruto)
            validos = banco.categorias_cid if len(cod) == 3 else banco.codigos_cid
            if cod not in validos:
                invalidos.append(bruto)
            continue
        m = RE_PREFIXO_LIKE.match(bruto)
        if m and isinstance(lit.parent, (exp.Like, exp.ILike)):
            prefixo = m.group(1)
            if not any(c.startswith(prefixo) for c in banco.codigos_cid):
                invalidos.append(bruto)
    if invalidos:
        return "codigo_cid", f"{MENSAGENS['codigo_cid']} Códigos: {', '.join(sorted(set(invalidos)))}."
    return None, None


def checar_valores(arvore: exp.Expression, banco: Banco) -> tuple[str | None, str | None]:
    """Compara os literais de texto com os valores existentes nas colunas categóricas.

    Olha comparações de igualdade e diferença e listas IN. Quando o valor não
    existe, a mensagem sugere a grafia certa se a diferença for só de acento e,
    para colunas com poucos valores, lista os valores existentes.

    Args:
        arvore: Árvore da consulta.
        banco: Base com os valores de cada coluna categórica.

    Returns:
        Tupla (tipo_erro, mensagem), com None nos dois quando tudo existe. A
        mensagem junta até três problemas.
    """
    problemas = []

    def conferir(coluna: exp.Column, literal: exp.Literal):
        """Confere um par coluna e literal e anota o problema, se houver.

        Args:
            coluna: Coluna comparada.
            literal: Valor comparado com a coluna.
        """
        nome = coluna.name
        if nome not in banco.valores_categoricos or not literal.is_string:
            return
        validos = banco.valores_categoricos[nome]
        valor = literal.this
        if valor in validos:
            return
        parecido = [v for v in validos if _sem_acento(v) == _sem_acento(valor)]
        dica = f" Talvez: '{parecido[0]}'." if parecido else ""
        if nome != "nome" and len(validos) <= 12:
            dica += f" Valores existentes: {', '.join(repr(v) for v in sorted(validos))}."
        problemas.append(f"'{valor}' não existe na coluna {nome}.{dica}")

    for no in arvore.find_all(exp.EQ, exp.NEQ):
        a, b = no.left, no.right
        if isinstance(a, exp.Column) and isinstance(b, exp.Literal):
            conferir(a, b)
        elif isinstance(b, exp.Column) and isinstance(a, exp.Literal):
            conferir(b, a)
    for no in arvore.find_all(exp.In):
        if isinstance(no.this, exp.Column):
            for item in no.expressions:
                if isinstance(item, exp.Literal):
                    conferir(no.this, item)
    if problemas:
        return "valor_inexistente", " ".join(problemas[:3])
    return None, None


def _indices_contagem(arvore: exp.Expression) -> list[int]:
    """Acha as colunas do SELECT que são contagens.

    Args:
        arvore: Árvore da consulta.

    Returns:
        Posições das colunas com COUNT. Lista vazia se a consulta não for um
        SELECT simples ou usar ``*``.
    """
    if not isinstance(arvore, exp.Select):
        return []
    selects = arvore.selects
    if any(isinstance(s, exp.Star) or isinstance(s.unalias(), exp.Star) for s in selects):
        return []
    return [i for i, s in enumerate(selects) if isinstance(s.unalias(), exp.Count)]


def checar_plausibilidade(arvore: exp.Expression | None, execucao: ResultadoExecucao, banco: Banco) -> tuple[str | None, str | None]:
    """Confere se o resultado faz sentido.

    Rejeita resultado sem linhas, contagem negativa ou maior que o total de
    óbitos da base e coluna de proporção ou porcentagem com valor fora de 0 a
    100 (colunas de variação ficam de fora).

    Args:
        arvore: Árvore da consulta, ou None se o SQLGlot não a entendeu.
        execucao: Resultado da execução.
        banco: Base, para o total de óbitos e os anos cobertos.

    Returns:
        Tupla (tipo_erro, mensagem), com None nos dois quando o resultado é
        plausível.
    """
    if execucao.total_linhas == 0:
        return "resultado_vazio", (
            f"{MENSAGENS['resultado_vazio']} Confira os filtros: anos (a base cobre {_anos(banco)}), "
            "nomes de municípios com acento, valores de texto e códigos da CID-10."
        )
    for i in (_indices_contagem(arvore) if arvore is not None else []):
        if i >= len(execucao.colunas):
            continue
        for linha in execucao.linhas:
            v = linha[i]
            if isinstance(v, (int, float)) and (v < 0 or v > banco.total_obitos):
                return "resultado_implausivel", (
                    f"A contagem {v} na coluna '{execucao.colunas[i]}' é impossível: "
                    f"a base tem {banco.total_obitos} óbitos no total. Verifique as junções."
                )
    for j, nome in enumerate(execucao.colunas):
        n = _sem_acento(nome)
        if ("propor" in n or "percent" in n or n.startswith("pct")) and "varia" not in n:
            for linha in execucao.linhas:
                v = linha[j]
                if isinstance(v, (int, float)) and not (0 <= v <= 100):
                    return "resultado_implausivel", (
                        f"A proporção {v} na coluna '{nome}' está fora do intervalo de 0 a 100."
                    )
    return None, None


def _anos(banco: Banco) -> str:
    """Descreve os anos cobertos pela base, para as mensagens.

    Args:
        banco: Base com os metadados.

    Returns:
        Os anos gravados nos metadados, ou ``"2018 a 2022"``.
    """
    anos = banco.metadados.get("anos", "")
    return anos.replace(",", ", ") if anos else "2018 a 2022"


def verificar(sql: str, banco: Banco, tempo_limite: float = 10.0, completo: bool = True) -> ResultadoCamada1:
    """Roda a camada 1 sobre uma consulta.

    Args:
        sql: Consulta escrita pelo gerador.
        banco: Base onde a consulta será executada.
        tempo_limite: Tempo máximo de execução, em segundos.
        completo: Com False (configuração C1), só analisa e executa, sem as
            checagens de tabelas, códigos, valores e plausibilidade.

    Returns:
        O resultado da camada 1, com a execução quando a consulta chegou a rodar.
    """
    tipo, msg, arvore = analisar(sql)
    if tipo:
        return ResultadoCamada1(False, tipo, msg)
    if completo and arvore is not None:
        for checagem in (checar_tabelas, checar_codigos_cid, checar_valores):
            tipo, msg = checagem(arvore, banco)
            if tipo:
                return ResultadoCamada1(False, tipo, msg)
    execucao = banco.executar(sql, tempo_limite=tempo_limite)
    if not execucao.ok:
        detalhe = f"{MENSAGENS.get(execucao.tipo_erro, 'Erro.')} Detalhe: {execucao.erro}"
        return ResultadoCamada1(False, execucao.tipo_erro, detalhe, execucao)
    if completo:
        tipo, msg = checar_plausibilidade(arvore, execucao, banco)
        if tipo:
            return ResultadoCamada1(False, tipo, msg, execucao)
    return ResultadoCamada1(True, execucao=execucao)
