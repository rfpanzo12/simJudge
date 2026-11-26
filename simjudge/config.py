"""Configuração do SimJudge e caminhos usados pelo programa.

Os valores padrão ficam na classe `Config` e podem ser trocados pelo arquivo
``config.toml`` da pasta base. O módulo também define onde o programa guarda os
dados, os conjuntos de perguntas e os resultados, tanto ao rodar pelo código
quanto pelo executável gerado com o PyInstaller.

Attributes:
    PACOTE: Pasta do pacote ``simjudge``.
    RECURSOS: Pasta com os arquivos que acompanham o pacote (dicionário,
        perguntas, configuração padrão e lista de municípios de exemplo).
    WEB: Pasta com a página da demonstração.
    BASE: Pasta base do projeto, calculada por `pasta_base`.
    CONFIGURACOES: Nome e descrição de cada configuração avaliada
        (C1, C2, C3a e C3b).
"""

from __future__ import annotations

import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PACOTE = Path(__file__).resolve().parent
RECURSOS = PACOTE / "recursos"
WEB = PACOTE / "web"


def pasta_base() -> Path:
    """Devolve a pasta onde ficam config.toml, dados/, conjuntos/ e resultados/.

    No executável gerado pelo PyInstaller, é a pasta do .exe. Rodando pelo
    código-fonte, é a pasta acima do pacote.

    Returns:
        Caminho absoluto da pasta base.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return PACOTE.parent


BASE = pasta_base()

CONFIGURACOES = {
    "C1": "Só o Data Agent, sem verificação",
    "C2": "Data Agent com autocorreção (o próprio gerador revisa)",
    "C3a": "Data Agent com Judge do mesmo modelo",
    "C3b": "Data Agent com Judge de outra família",
}


@dataclass
class Config:
    """Parâmetros do sistema e da avaliação.

    Cada atributo tem um valor padrão e pode ser trocado em ``config.toml``
    (veja `carregar`).

    Attributes:
        gerador: Modelo do Ollama usado pelo Data Agent.
        juiz_mesmo: Modelo do Judge na C3a (o mesmo do gerador).
        juiz_outro: Modelo do Judge na C3b (de outra família).
        embeddings: Modelo de embeddings usado para escolher os exemplos.
        endereco: Endereço da API HTTP do Ollama.
        contexto: Tamanho do contexto, em tokens (``num_ctx``).
        tempo_limite_llm: Tempo máximo de cada chamada ao Ollama, em segundos.
        manter_carregado: Por quanto tempo o Ollama mantém o modelo na memória
            depois de uma chamada (``keep_alive``).
        k: Número máximo de novas tentativas depois de uma rejeição.
        n_exemplos: Quantos exemplos de desenvolvimento entram no prompt.
        tempo_limite_sql: Tempo máximo de execução de uma consulta, em segundos.
        linhas_para_juiz: Quantas linhas do resultado o Judge recebe.
        anos: Anos de óbito incluídos na base.
        uf: Sigla da UF de residência.
        banco: Caminho do arquivo DuckDB, absoluto ou relativo à pasta base.
        comparacao_tolerante: Se a avaliação aceita colunas a mais no resultado.
        porta: Porta preferida da demonstração.
    """
    gerador: str = "qwen2.5-coder:14b"
    juiz_mesmo: str = "qwen2.5-coder:14b"
    juiz_outro: str = "gemma3:12b"
    embeddings: str = "bge-m3"
    endereco: str = "http://localhost:11434"
    contexto: int = 8192
    tempo_limite_llm: int = 600
    manter_carregado: str = "30m"
    k: int = 2
    n_exemplos: int = 3
    tempo_limite_sql: float = 10.0
    linhas_para_juiz: int = 10
    anos: list[int] = field(default_factory=lambda: [2018, 2019, 2020, 2021, 2022])
    uf: str = "SC"
    banco: str = "dados/sim_sc.duckdb"
    comparacao_tolerante: bool = True
    porta: int = 8765

    # caminhos derivados
    @property
    def caminho_banco(self) -> Path:
        """Caminho absoluto do arquivo DuckDB.

        Returns:
            O caminho de `banco`, resolvido a partir da pasta base quando relativo.
        """
        p = Path(self.banco)
        return p if p.is_absolute() else BASE / p

    @property
    def pasta_dados(self) -> Path:
        """Pasta que contém o arquivo DuckDB e os caches.

        Returns:
            A pasta de `caminho_banco`.
        """
        return self.caminho_banco.parent

    @property
    def pasta_conjuntos(self) -> Path:
        """Pasta editável com o dicionário e os conjuntos de perguntas.

        Returns:
            ``BASE / "conjuntos"``.
        """
        return BASE / "conjuntos"

    @property
    def pasta_resultados(self) -> Path:
        """Pasta onde a avaliação grava respostas, relatórios e tabelas.

        Returns:
            ``BASE / "resultados"``.
        """
        return BASE / "resultados"

    def modelo_juiz(self, configuracao: str) -> str:
        """Escolhe o modelo do Judge para uma configuração.

        Args:
            configuracao: Código da configuração (C1, C2, C3a ou C3b).

        Returns:
            `juiz_outro` na C3b e `juiz_mesmo` nas demais.
        """
        return self.juiz_outro if configuracao == "C3b" else self.juiz_mesmo


def carregar(caminho: Path | None = None) -> Config:
    """Lê a configuração de ``config.toml``.

    Se o arquivo não existir, ele é criado a partir de
    ``recursos/config_padrao.toml``. Só as chaves conhecidas são lidas; as
    outras são ignoradas, e as que faltam ficam com o valor padrão de `Config`.

    Args:
        caminho: Arquivo a ler. Quando omitido, usa ``config.toml`` da pasta base.

    Returns:
        A configuração preenchida.
    """
    caminho = caminho or BASE / "config.toml"
    if not caminho.exists():
        padrao = RECURSOS / "config_padrao.toml"
        if padrao.exists():
            shutil.copy(padrao, caminho)
    cfg = Config()
    if not caminho.exists():
        return cfg
    with open(caminho, "rb") as f:
        dados = tomllib.load(f)
    mapa = {
        ("modelos", "gerador"): "gerador",
        ("modelos", "juiz_mesmo"): "juiz_mesmo",
        ("modelos", "juiz_outro"): "juiz_outro",
        ("modelos", "embeddings"): "embeddings",
        ("ollama", "endereco"): "endereco",
        ("ollama", "contexto"): "contexto",
        ("ollama", "tempo_limite_s"): "tempo_limite_llm",
        ("ollama", "manter_carregado"): "manter_carregado",
        ("sistema", "k"): "k",
        ("sistema", "n_exemplos"): "n_exemplos",
        ("sistema", "tempo_limite_sql_s"): "tempo_limite_sql",
        ("sistema", "linhas_para_juiz"): "linhas_para_juiz",
        ("sistema", "porta"): "porta",
        ("dados", "anos"): "anos",
        ("dados", "uf"): "uf",
        ("dados", "banco"): "banco",
        ("avaliacao", "comparacao_tolerante"): "comparacao_tolerante",
    }
    for (secao, chave), atributo in mapa.items():
        if secao in dados and chave in dados[secao]:
            setattr(cfg, atributo, dados[secao][chave])
    return cfg


def garantir_conjuntos(cfg: Config) -> None:
    """Copia o dicionário e os conjuntos de perguntas para a pasta editável.

    Só copia os arquivos que ainda não existem em ``conjuntos/``, para não
    apagar revisões feitas pelos autores.

    Args:
        cfg: Configuração com a pasta de destino.
    """
    destino = cfg.pasta_conjuntos
    destino.mkdir(parents=True, exist_ok=True)
    for nome in ("dicionario.md", "perguntas_dev.csv", "perguntas_teste.csv"):
        alvo = destino / nome
        if not alvo.exists():
            shutil.copy(RECURSOS / nome, alvo)
