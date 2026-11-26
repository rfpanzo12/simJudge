"""LLM simulado para testar o SimJudge sem o Ollama.

O gerador acerta a SQL de referência com probabilidade p ou erra de um jeito
típico do SIM. O revisor rejeita uma consulta correta com probabilidade q e
aceita uma errada com probabilidade s. Com isso dá para conferir se as
métricas e a equação de Zheng et al. se comportam como esperado. Os sorteios
dependem só da semente, da pergunta e da tentativa, então os testes são
repetíveis.

Attributes:
    ERROS: Trocas que estragam uma consulta certa (município de ocorrência,
        ano errado, faixa de causas, valor sem acento, tabela inexistente e
        outras), como pares (padrão, substituição).
"""

from __future__ import annotations

import hashlib
import json
import random
import re

from simjudge.agentes import extrair_sql
from simjudge.avaliacao import resultados_iguais
from simjudge.llm import RespostaLLM

ERROS = [
    (r"cod_mun_res", "cod_mun_ocor"),
    (r"ano_obito = (\d{4})", lambda m: f"ano_obito = {int(m.group(1)) - 1}"),
    (r"BETWEEN 'I00' AND 'I99'", "BETWEEN 'I00' AND 'I52'"),
    (r"'Feminino'", "'Masculino'"),
    (r"idade_anos >= 60", "idade_anos > 60"),
    (r"COUNT\(\*\)", "COUNT(DISTINCT cod_mun_res)"),
    (r"'Domicílio'", "'Domicilio'"),
    (r"causa_basica = 'B342'", "causa_basica = 'U071'"),
    (r"FROM obitos", "FROM obito"),
    (r"BETWEEN '([A-Z]\d\d)' AND '([A-Z]\d\d)'", lambda m: f"BETWEEN '{m.group(1)}' AND '{m.group(1)}'"),
]


def estragar(sql: str, semente: int) -> str:
    """Estraga uma consulta com um dos erros de `ERROS`.

    Os erros são tentados numa ordem sorteada, e o primeiro que se aplica é
    usado. Se nenhum se aplicar, a consulta ganha ``LIMIT 0``.

    Args:
        sql: Consulta correta.
        semente: Semente do sorteio.

    Returns:
        A consulta com um erro.
    """
    rng = random.Random(semente)
    ordem = list(range(len(ERROS)))
    rng.shuffle(ordem)
    for i in ordem:
        padrao, troca = ERROS[i]
        novo, n = re.subn(padrao, troca, sql, count=1)
        if n and novo != sql:
            return novo
    return sql + " LIMIT 0"


class LLMSimulado:
    """Substituto do `ClienteOllama` com acertos e erros controlados.

    Tem a mesma interface usada pelo sistema: ``conversar``, ``embeddings`` e
    ``modelos_instalados``. Sem ``formato``, a chamada é tratada como geração;
    com ``formato``, como veredito.

    Attributes:
        ref: Perguntas indexadas pelo texto, com a SQL de referência.
        banco: Base usada para saber se uma consulta está certa.
        p: Probabilidade de o gerador acertar na primeira tentativa.
        q: Probabilidade de o revisor rejeitar uma consulta correta.
        s: Probabilidade de o revisor aceitar uma consulta errada.
        conserto: Probabilidade de acertar numa nova tentativa.
        semente: Semente base dos sorteios.
        chamadas: Número de chamadas a ``conversar``.
    """
    def __init__(self, perguntas: list[dict], banco, p=0.6, q=0.15, s=0.3, conserto=0.7, semente=7):
        """Prepara o simulador.

        Args:
            perguntas: Perguntas com ``pergunta``, ``id``, ``sql`` e ``ordenado``.
            banco: Base do SIM.
            p: Probabilidade de acerto na primeira tentativa.
            q: Taxa de rejeição de consultas corretas.
            s: Taxa de aceitação de consultas erradas.
            conserto: Probabilidade de acerto nas novas tentativas.
            semente: Semente base.
        """
        self.ref = {x["pergunta"]: x for x in perguntas}
        self.banco = banco
        self.p, self.q, self.s, self.conserto = p, q, s, conserto
        self.semente = semente
        self.chamadas = 0
        self._cache_ref = {}

    def _rng(self, *partes) -> random.Random:
        """Cria um gerador aleatório determinístico para uma situação.

        Args:
            *partes: O que identifica a situação (tipo, pergunta, tentativa).

        Returns:
            Gerador com semente tirada do hash da semente base e das partes.
        """
        h = hashlib.sha256(json.dumps([self.semente, *partes], ensure_ascii=False).encode()).hexdigest()
        return random.Random(int(h[:12], 16))

    def _pergunta(self, mensagens) -> str:
        """Acha a pergunta dentro da conversa enviada ao gerador.

        Args:
            mensagens: Conversa no formato do Ollama.

        Returns:
            O texto da seção ``## Pergunta``, ou texto vazio.
        """
        texto = mensagens[1]["content"] if len(mensagens) > 1 else ""
        if "## Pergunta\n" in texto:
            trecho = texto.split("## Pergunta\n", 1)[1]
            return trecho.split("\n## ", 1)[0].strip()
        return ""

    def _correta(self, pergunta: str, sql: str) -> bool:
        """Diz se uma consulta acerta a pergunta, comparando com a referência.

        Args:
            pergunta: Texto da pergunta.
            sql: Consulta a conferir.

        Returns:
            True se a consulta roda e o resultado bate com o da referência.
        """
        q = self.ref[pergunta]
        if q["id"] not in self._cache_ref:
            r = self.banco.executar(q["sql"], tempo_limite=60, max_linhas=20000)
            self._cache_ref[q["id"]] = (r.colunas, r.linhas)
        cols, linhas = self._cache_ref[q["id"]]
        r = self.banco.executar(sql, tempo_limite=10, max_linhas=20000)
        return r.ok and resultados_iguais(linhas, r.colunas, r.linhas, q["ordenado"], True, len(cols))

    # interface igual à do ClienteOllama
    def modelos_instalados(self):
        """Finge que os modelos usados pelo sistema estão instalados.

        Returns:
            Nomes do gerador, do Judge da C3b e do modelo de embeddings.
        """
        return ["qwen2.5-coder:14b", "gemma3:12b", "bge-m3:latest"]

    def embeddings(self, modelo, textos):
        """Gera vetores simples a partir das palavras de cada texto.

        Cada palavra soma 1 numa das 64 posições, escolhida pelo hash da palavra.
        Textos com palavras em comum ficam parecidos.

        Args:
            modelo: Ignorado.
            textos: Textos a codificar.

        Returns:
            Um vetor de 64 posições por texto.
        """
        vetores = []
        for t in textos:
            v = [0.0] * 64
            for palavra in re.findall(r"\w+", t.lower()):
                v[int(hashlib.md5(palavra.encode()).hexdigest(), 16) % 64] += 1.0
            vetores.append(v)
        return vetores

    def conversar(self, modelo, mensagens, formato=None) -> RespostaLLM:
        """Responde como o gerador ou como o revisor.

        Args:
            modelo: Nome do modelo (entra no sorteio do veredito).
            mensagens: Conversa no formato do Ollama.
            formato: None para gerar uma consulta; qualquer esquema para dar um
                veredito.

        Returns:
            A resposta, com contagens de tokens fixas e duração zero.
        """
        self.chamadas += 1
        if formato is None:
            return RespostaLLM(f"```sql\n{self._gerar(mensagens)}\n```", 100, 30, 0.0)
        return RespostaLLM(json.dumps(self._julgar(modelo, mensagens), ensure_ascii=False), 200, 60, 0.0)

    def _gerar(self, mensagens) -> str:
        """Gera uma consulta para a pergunta da conversa.

        Conta as consultas já presentes na conversa para saber se é a primeira
        tentativa (acerta com probabilidade p) ou uma nova (acerta com
        probabilidade conserto).

        Args:
            mensagens: Conversa com o gerador.

        Returns:
            A SQL de referência ou uma versão estragada. Para perguntas fora do
            conjunto, uma contagem simples.
        """
        pergunta = self._pergunta(mensagens)
        q = self.ref.get(pergunta)
        if q is None:
            return "SELECT COUNT(*) AS obitos FROM obitos"
        tentativa = sum(1 for m in mensagens if m["role"] == "assistant" and "```sql" in m["content"])
        rng = self._rng("gerar", pergunta, tentativa)
        if tentativa == 0:
            certo = rng.random() < self.p
        else:
            certo = rng.random() < self.conserto
        return q["sql"] if certo else estragar(q["sql"], rng.randint(0, 10_000))

    def _julgar(self, modelo, mensagens) -> dict:
        """Dá um veredito sobre a última consulta.

        Funciona tanto para o pedido do Judge (com ``## Consulta a verificar``)
        quanto para a revisão própria da C2 (a consulta é a última resposta do
        gerador na conversa).

        Args:
            modelo: Nome do modelo, que entra no sorteio.
            mensagens: Conversa recebida.

        Returns:
            Veredito no mesmo formato pedido ao modelo real.
        """
        pergunta = self._pergunta(mensagens) if "## Consulta a verificar" not in mensagens[-1]["content"] else ""
        if "## Consulta a verificar" in mensagens[-1]["content"]:
            texto = mensagens[-1]["content"]
            pergunta = texto.split("## Pergunta\n", 1)[1].split("\n\n## ", 1)[0].strip()
            sql = extrair_sql(texto.split("## Consulta a verificar", 1)[1])
        else:
            sql = extrair_sql(next(m["content"] for m in reversed(mensagens) if m["role"] == "assistant"))
        correta = pergunta in self.ref and self._correta(pergunta, sql)
        rng = self._rng("julgar", modelo, pergunta, sql)
        rejeita = rng.random() < self.q if correta else rng.random() >= self.s
        if rejeita:
            return {"justificativa": "O filtro de lugar ou de causa não segue o dicionário.", "decisao": "rejeitar",
                    "tipo_erro": "filtro_lugar", "clausula": "WHERE", "sugestao": "Revise os filtros conforme o dicionário."}
        return {"justificativa": "A consulta responde à pergunta.", "decisao": "aprovar",
                "tipo_erro": "nenhum", "clausula": "", "sugestao": ""}
