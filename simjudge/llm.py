"""Cliente do Ollama para chat e embeddings, com cache das respostas em disco.

As chamadas usam temperatura 0 e semente fixa, então a mesma entrada produz a
mesma saída. Por isso as respostas podem ficar guardadas num SQLite e ser
reaproveitadas, o que torna a avaliação repetível e permite retomá-la.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


class ErroLLM(RuntimeError):
    """Erro ao falar com o Ollama.

    A mensagem já vem escrita para o usuário: modelo não instalado, Ollama fechado,
    resposta inesperada ou falha no download de um modelo.
    """
    pass


@dataclass
class RespostaLLM:
    """Resposta de uma chamada de chat.

    Attributes:
        texto: Conteúdo da mensagem devolvida pelo modelo.
        tokens_entrada: Tokens do prompt, segundo o Ollama.
        tokens_saida: Tokens gerados.
        segundos: Duração da chamada original. Numa resposta vinda do cache, é o
            tempo da chamada que a gerou.
        do_cache: Se a resposta veio do cache.
    """
    texto: str
    tokens_entrada: int = 0
    tokens_saida: int = 0
    segundos: float = 0.0
    do_cache: bool = False


class CacheLLM:
    """Cache das respostas do modelo num arquivo SQLite.

    Como as chamadas usam temperatura 0, repetir a mesma entrada dá a mesma
    resposta, e o cache evita chamar o modelo de novo. O acesso é protegido por
    uma trava, porque a demonstração atende pedidos em várias threads.

    Attributes:
        caminho: Arquivo SQLite do cache.
    """

    def __init__(self, caminho: Path):
        """Abre o cache e cria a tabela, se for preciso.

        Args:
            caminho: Arquivo SQLite. A pasta é criada se não existir.
        """
        self.caminho = Path(caminho)
        self.caminho.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._con() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS cache (chave TEXT PRIMARY KEY, texto TEXT,"
                " tokens_entrada INTEGER, tokens_saida INTEGER, segundos REAL)"
            )

    def _con(self):
        """Abre uma conexão com o arquivo do cache.

        Returns:
            Conexão SQLite com espera de até 30 s por travas.
        """
        return sqlite3.connect(self.caminho, timeout=30)

    @staticmethod
    def chave(*partes) -> str:
        """Calcula a chave de uma chamada.

        Args:
            *partes: Tudo o que define a chamada (tipo, modelo, mensagens, formato e
                opções). Precisa ser serializável em JSON.

        Returns:
            Hash SHA-256, em hexadecimal, do JSON das partes.
        """
        bruto = json.dumps(partes, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(bruto.encode("utf-8")).hexdigest()

    def obter(self, chave: str) -> RespostaLLM | None:
        """Busca uma resposta guardada.

        Args:
            chave: Chave calculada por `chave`.

        Returns:
            A resposta, marcada com ``do_cache=True``, ou None se não houver.
        """
        with self._lock, self._con() as con:
            linha = con.execute(
                "SELECT texto, tokens_entrada, tokens_saida, segundos FROM cache WHERE chave = ?",
                (chave,),
            ).fetchone()
        if not linha:
            return None
        return RespostaLLM(linha[0], linha[1] or 0, linha[2] or 0, linha[3] or 0.0, True)

    def guardar(self, chave: str, r: RespostaLLM) -> None:
        """Guarda uma resposta, substituindo a anterior com a mesma chave.

        Args:
            chave: Chave calculada por `chave`.
            r: Resposta a guardar.
        """
        with self._lock, self._con() as con:
            con.execute(
                "INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?, ?)",
                (chave, r.texto, r.tokens_entrada, r.tokens_saida, r.segundos),
            )


class ClienteOllama:
    """Cliente da API HTTP do Ollama que roda na própria máquina.

    Ignora os proxies configurados no sistema, porque o Ollama é local.

    Attributes:
        endereco: URL base da API, sem barra no final.
        contexto: Tamanho do contexto enviado em ``num_ctx``.
        tempo_limite: Tempo máximo padrão das requisições, em segundos.
        manter_carregado: Valor de ``keep_alive`` enviado ao Ollama.
        cache: Cache das respostas de chat, ou None para não usar cache.
    """

    def __init__(
        self,
        endereco: str = "http://localhost:11434",
        contexto: int = 8192,
        tempo_limite: int = 600,
        manter_carregado: str = "30m",
        cache: CacheLLM | None = None,
    ):
        """Prepara o cliente.

        Args:
            endereco: URL base da API do Ollama.
            contexto: Tamanho do contexto, em tokens.
            tempo_limite: Tempo máximo das requisições, em segundos.
            manter_carregado: Por quanto tempo o modelo fica na memória do Ollama.
            cache: Cache das respostas de chat. None desliga o cache.
        """
        self.endereco = endereco.rstrip("/")
        self.contexto = contexto
        self.tempo_limite = tempo_limite
        self.manter_carregado = manter_carregado
        self.cache = cache
        # Ignora proxies do sistema: o Ollama roda na própria máquina.
        self._abridor = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ HTTP
    def _requisitar(self, rota: str, corpo: dict | None = None, tempo_limite: float | None = None) -> dict:
        """Faz uma requisição à API e devolve o JSON da resposta.

        Usa GET quando não há corpo e POST quando há.

        Args:
            rota: Caminho da API, como ``"/api/chat"``.
            corpo: Corpo JSON da requisição, ou None.
            tempo_limite: Tempo máximo desta requisição. Quando omitido, usa o padrão
                do cliente.

        Returns:
            O JSON devolvido pelo Ollama.

        Raises:
            ErroLLM: Se o modelo não estiver instalado, se o Ollama responder com
                erro ou se não for possível conectar.
        """
        url = self.endereco + rota
        dados = None if corpo is None else json.dumps(corpo).encode("utf-8")
        req = urllib.request.Request(
            url, data=dados, headers={"Content-Type": "application/json"},
            method="GET" if corpo is None else "POST",
        )
        try:
            with self._abridor.open(req, timeout=tempo_limite or self.tempo_limite) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detalhe = e.read().decode("utf-8", "replace")[:300]
            if e.code == 404 and "not found" in detalhe.lower():
                modelo = (corpo or {}).get("model", "?")
                raise ErroLLM(
                    f"O modelo '{modelo}' não está instalado no Ollama. "
                    f"Rode: ollama pull {modelo}"
                ) from e
            raise ErroLLM(f"Ollama respondeu {e.code}: {detalhe}") from e
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise ErroLLM(
                f"Não consegui falar com o Ollama em {self.endereco}. "
                "Ele está aberto? (no Windows, procure o ícone do Ollama perto do relógio)"
            ) from e

    # ------------------------------------------------------------- consultas
    def disponivel(self) -> bool:
        """Diz se o Ollama está respondendo.

        Returns:
            True se a lista de modelos foi obtida em até 3 s.
        """
        try:
            self._requisitar("/api/tags", tempo_limite=3)
            return True
        except ErroLLM:
            return False

    def modelos_instalados(self) -> list[str]:
        """Lista os modelos instalados no Ollama.

        Returns:
            Nomes dos modelos, como ``"qwen2.5-coder:14b"``.

        Raises:
            ErroLLM: Se o Ollama não responder.
        """
        dados = self._requisitar("/api/tags", tempo_limite=5)
        return [m.get("name", "") for m in dados.get("models", [])]

    def versao(self) -> str:
        """Consulta a versão do Ollama.

        Returns:
            A versão informada pelo servidor, ou ``"?"``.

        Raises:
            ErroLLM: Se o Ollama não responder.
        """
        return self._requisitar("/api/version", tempo_limite=5).get("version", "?")

    def modelos_detalhados(self) -> list[dict]:
        """Lista os modelos instalados com tamanho e detalhes.

        Usado para registrar o ambiente da avaliação.

        Returns:
            Um dicionário por modelo, com nome, tamanho em GB, início do digest e os
            detalhes que o Ollama informar (família, parâmetros, quantização).

        Raises:
            ErroLLM: Se o Ollama não responder.
        """
        dados = self._requisitar("/api/tags", tempo_limite=5)
        return [{"nome": m.get("name"), "tamanho_gb": round((m.get("size") or 0) / 1e9, 2),
                 "digest": (m.get("digest") or "")[:12], **(m.get("details") or {})}
                for m in dados.get("models", [])]

    def tem_modelo(self, modelo: str, instalados: list[str] | None = None) -> bool:
        """Diz se um modelo está instalado.

        Um nome sem etiqueta, como ``"bge-m3"``, também casa com ``"bge-m3:latest"``.

        Args:
            modelo: Nome do modelo.
            instalados: Lista já obtida de `modelos_instalados`. Quando omitida, a
                lista é consultada no Ollama.

        Returns:
            True se o modelo estiver instalado.
        """
        instalados = instalados if instalados is not None else self.modelos_instalados()
        return modelo in instalados or (":" not in modelo and f"{modelo}:latest" in instalados)

    def baixar_modelo(self, modelo: str, progresso=None) -> None:
        """Baixa um modelo pelo Ollama.

        Args:
            modelo: Nome do modelo, como ``"gemma3:12b"``.
            progresso: Função opcional chamada a cada atualização com
                ``(status, baixado, total)``; os dois últimos podem ser None.

        Raises:
            ErroLLM: Se o download falhar ou o Ollama não responder.
        """
        corpo = json.dumps({"model": modelo, "stream": True}).encode("utf-8")
        req = urllib.request.Request(self.endereco + "/api/pull", data=corpo,
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self._abridor.open(req, timeout=self.tempo_limite) as resp:
                for linha in resp:
                    if not linha.strip():
                        continue
                    dados = json.loads(linha.decode("utf-8"))
                    if dados.get("error"):
                        raise ErroLLM(f"O Ollama não conseguiu baixar {modelo}: {dados['error']}")
                    if progresso:
                        progresso(dados.get("status", ""), dados.get("completed"), dados.get("total"))
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise ErroLLM(f"Falha ao baixar {modelo}: {e}") from e

    def conversar(self, modelo: str, mensagens: list[dict], formato: dict | None = None) -> RespostaLLM:
        """Envia uma conversa ao modelo e devolve a resposta.

        Usa temperatura 0, semente 42 e o contexto configurado. Com cache ligado,
        uma conversa idêntica já respondida não chama o modelo de novo.

        Args:
            modelo: Nome do modelo.
            mensagens: Mensagens no formato do Ollama
                (``{"role": ..., "content": ...}``).
            formato: Esquema JSON para saída estruturada, ou None para texto livre.

        Returns:
            A resposta, com contagem de tokens e duração.

        Raises:
            ErroLLM: Se a chamada falhar.
        """
        opcoes = {"temperature": 0, "seed": 42, "num_ctx": self.contexto}
        chave = None
        if self.cache is not None:
            chave = CacheLLM.chave("chat", modelo, mensagens, formato, opcoes)
            guardada = self.cache.obter(chave)
            if guardada is not None:
                return guardada
        corpo = {
            "model": modelo,
            "messages": mensagens,
            "stream": False,
            "options": opcoes,
            "keep_alive": self.manter_carregado,
        }
        if formato is not None:
            corpo["format"] = formato
        inicio = time.perf_counter()
        dados = self._requisitar("/api/chat", corpo)
        resposta = RespostaLLM(
            texto=(dados.get("message") or {}).get("content", ""),
            tokens_entrada=int(dados.get("prompt_eval_count") or 0),
            tokens_saida=int(dados.get("eval_count") or 0),
            segundos=time.perf_counter() - inicio,
        )
        if self.cache is not None and chave is not None:
            self.cache.guardar(chave, resposta)
        return resposta

    def embeddings(self, modelo: str, textos: list[str]) -> list[list[float]]:
        """Calcula os embeddings de uma lista de textos.

        Args:
            modelo: Modelo de embeddings, como ``"bge-m3"``.
            textos: Textos a codificar.

        Returns:
            Um vetor por texto, na mesma ordem.

        Raises:
            ErroLLM: Se a chamada falhar ou o número de vetores não bater.
        """
        dados = self._requisitar("/api/embed", {"model": modelo, "input": textos, "keep_alive": self.manter_carregado})
        vetores = dados.get("embeddings")
        if not vetores or len(vetores) != len(textos):
            raise ErroLLM("Resposta de embeddings inesperada do Ollama.")
        return vetores
