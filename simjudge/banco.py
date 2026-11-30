"""Acesso somente leitura à base do SIM e execução segura das consultas.

A base é um arquivo DuckDB aberto em modo somente leitura, com o acesso a
arquivos externos desligado e a configuração travada. Assim nenhuma consulta
gerada pelo modelo consegue alterar os dados ou ler outros arquivos.

Attributes:
    COLUNAS_CATEGORICAS: Pares (tabela, coluna) de texto cujos valores a
        camada 1 confere.
    COMENTARIOS: Descrição de cada tabela e coluna, usada no esquema que vai
        para os prompts.
    TABELAS_DO_ESQUEMA: Tabelas mostradas ao modelo, na ordem em que aparecem.
"""

from __future__ import annotations

import datetime as dt
import decimal
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

# Colunas de texto cujos valores são conferidos pela camada 1.
COLUNAS_CATEGORICAS = {
    ("obitos", "sexo"),
    ("obitos", "raca_cor"),
    ("obitos", "escolaridade"),
    ("obitos", "estado_civil"),
    ("obitos", "local_ocorrencia"),
    ("obitos", "circunstancia"),
    ("municipios", "nome"),
    ("municipios", "uf"),
    ("municipios", "regiao_saude"),
    ("cid10_capitulos", "capitulo"),
    ("causas_mencionadas", "linha"),
}

COMENTARIOS = {
    "obitos": "Um óbito por linha: residentes em Santa Catarina, 2018 a 2022",
    "obitos.id_obito": "identificador do óbito",
    "obitos.data_obito": "data do óbito",
    "obitos.ano_obito": "ano do óbito",
    "obitos.mes_obito": "mês do óbito (1 a 12)",
    "obitos.causa_basica": "causa básica, código CID-10 sem ponto, 3 ou 4 caracteres (ex.: 'I219', 'B342', 'I10')",
    "obitos.causa_basica_categoria": "3 primeiros caracteres da causa básica (categoria CID-10, ex.: 'I21')",
    "obitos.cod_mun_res": "município de residência, código IBGE de 6 dígitos",
    "obitos.cod_mun_ocor": "município onde o óbito ocorreu, código IBGE de 6 dígitos",
    "obitos.idade_anos": "idade em anos completos (0 = menor de 1 ano; NULL = ignorada)",
    "obitos.sexo": "'Masculino', 'Feminino' ou 'Ignorado'",
    "obitos.raca_cor": "'Branca', 'Preta', 'Amarela', 'Parda', 'Indígena' ou 'Ignorado'",
    "obitos.escolaridade": "'Sem escolaridade', 'Fundamental I', 'Fundamental II', 'Médio', 'Superior incompleto', 'Superior completo' ou 'Ignorado'",
    "obitos.estado_civil": "'Solteiro', 'Casado', 'Viúvo', 'Separado judicialmente/divorciado', 'União estável' ou 'Ignorado'",
    "obitos.local_ocorrencia": "'Hospital', 'Outro estabelecimento de saúde', 'Domicílio', 'Via pública', 'Outros', 'Aldeia indígena' ou 'Ignorado'",
    "obitos.circunstancia": "circunstância de óbito não natural: 'Acidente', 'Suicídio', 'Homicídio', 'Outros', 'Ignorado'; NULL quando não se aplica",
    "causas_mencionadas": "Todas as causas escritas nas linhas da Declaração de Óbito (uma linha por código)",
    "causas_mencionadas.id_obito": "liga a obitos.id_obito",
    "causas_mencionadas.linha": "linha da declaração: 'A', 'B', 'C', 'D' ou 'II'",
    "causas_mencionadas.codigo": "código CID-10 sem ponto (3 ou 4 caracteres)",
    "causas_mencionadas.categoria": "3 primeiros caracteres do código",
    "municipios": "Municípios do Brasil (IBGE)",
    "municipios.cod_mun": "código IBGE de 6 dígitos (liga a cod_mun_res e cod_mun_ocor)",
    "municipios.nome": "nome oficial, com acentos (ex.: 'Florianópolis')",
    "municipios.uf": "sigla da UF (ex.: 'SC', 'PR')",
    "municipios.cod_regiao_saude": "código da região de saúde (CIR) na base territorial do DATASUS",
    "municipios.regiao_saude": "nome da região de saúde (CIR) do município, como na base territorial do DATASUS",
    "cid10_capitulos": "Capítulos da CID-10 com a faixa de categorias (extremos incluídos)",
    "cid10_capitulos.capitulo": "algarismo romano (ex.: 'IX')",
    "cid10_capitulos.numero": "número do capítulo (1 a 22)",
    "cid10_capitulos.categoria_inicial": "primeira categoria do capítulo (ex.: 'I00')",
    "cid10_capitulos.categoria_final": "última categoria do capítulo (ex.: 'I99')",
    "cid10_capitulos.descricao": "nome do capítulo",
    "cid10_grupos": "Grupos da CID-10 com a faixa de categorias (extremos incluídos)",
    "cid10_grupos.categoria_inicial": "primeira categoria do grupo",
    "cid10_grupos.categoria_final": "última categoria do grupo",
    "cid10_grupos.descricao": "nome do grupo",
    "cid10_categorias": "Categorias válidas da CID-10 (3 caracteres)",
    "cid10_categorias.categoria": "código de 3 caracteres (ex.: 'I21')",
    "cid10_categorias.descricao": "descrição (pode ser nula)",
}

TABELAS_DO_ESQUEMA = ["obitos", "causas_mencionadas", "municipios", "cid10_capitulos", "cid10_grupos", "cid10_categorias"]


@dataclass
class ResultadoExecucao:
    """Resultado da execução de uma consulta.

    Attributes:
        colunas: Nomes das colunas devolvidas.
        linhas: Linhas do resultado, já convertidas por `valor_json`.
        total_linhas: Número de linhas lidas. Pode passar de ``max_linhas`` em
            uma unidade, o que indica que o resultado foi cortado.
        erro: Mensagem de erro, ou None se a consulta rodou.
        tipo_erro: Categoria do erro: ``sintaxe``, ``tabela_ou_coluna``,
            ``nao_select``, ``tempo_limite`` ou ``execucao``.
        segundos: Duração da execução.
    """
    colunas: list[str] = field(default_factory=list)
    linhas: list[tuple] = field(default_factory=list)
    total_linhas: int = 0
    erro: str | None = None
    tipo_erro: str | None = None
    segundos: float = 0.0

    @property
    def ok(self) -> bool:
        """Diz se a consulta rodou sem erro.

        Returns:
            True quando `erro` é None.
        """
        return self.erro is None


def valor_json(v):
    """Converte um valor devolvido pelo DuckDB para algo serializável em JSON.

    Decimais viram float, datas e horas viram texto ISO, listas e tuplas são
    convertidas item a item e bytes viram hexadecimal.

    Args:
        v: Valor de uma célula do resultado.

    Returns:
        O valor convertido.
    """
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [valor_json(x) for x in v]
    if isinstance(v, bytes):
        return v.hex()
    return v


class Banco:
    """Conexão somente leitura com a base do SIM.

    Ao abrir, lê o catálogo (tabelas e colunas), o total de óbitos, os metadados
    da preparação e os valores das colunas categóricas e dos códigos da CID-10,
    que a camada 1 usa nas checagens. As execuções são feitas em cursores
    próprios, com tempo-limite.

    Attributes:
        caminho: Arquivo DuckDB.
        tabelas: Nomes das tabelas existentes.
        colunas: Para cada tabela, a lista de pares (coluna, tipo).
        total_obitos: Número de linhas da tabela ``obitos``.
        metadados: Chaves e valores gravados na preparação (fonte, anos, data).
        valores_categoricos: Para cada coluna categórica, os valores existentes.
        categorias_cid: Categorias válidas da CID-10 (3 caracteres).
        codigos_cid: Códigos aceitos: as categorias, as subcategorias oficiais
            (quando baixadas) e todos os códigos que aparecem na base.
    """

    def __init__(self, caminho: Path):
        """Abre a base e carrega o catálogo.

        Args:
            caminho: Arquivo DuckDB criado por ``preparar``.

        Raises:
            FileNotFoundError: Se a base ainda não foi preparada.
        """
        self.caminho = Path(caminho)
        if not self.caminho.exists():
            raise FileNotFoundError(
                f"A base {self.caminho} ainda não existe. Rode 'preparar_dados.bat' "
                "(dados reais) ou 'dados_exemplo.bat' (dados sintéticos)."
            )
        self._con = duckdb.connect(
            str(self.caminho), read_only=True,
            config={"enable_external_access": False, "lock_configuration": True},
        )
        self._lock = threading.Lock()
        self.tabelas = {r[0] for r in self._con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
        ).fetchall()}
        self.colunas = {}
        for tabela, coluna, tipo in self._con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall():
            self.colunas.setdefault(tabela, []).append((coluna, tipo))
        self.total_obitos = self._con.execute("SELECT COUNT(*) FROM obitos").fetchone()[0]
        self.metadados = {}
        if "metadados" in self.tabelas:
            self.metadados = dict(self._con.execute("SELECT chave, valor FROM metadados").fetchall())
        self.valores_categoricos: dict[str, set[str]] = {}
        for tabela, coluna in COLUNAS_CATEGORICAS:
            if tabela in self.tabelas:
                vals = self._con.execute(f'SELECT DISTINCT "{coluna}" FROM "{tabela}" WHERE "{coluna}" IS NOT NULL').fetchall()
                self.valores_categoricos.setdefault(coluna, set()).update(str(v[0]) for v in vals)
        self.regioes_sc: list[str] = []
        if "regiao_saude" in {c for c, _ in self.colunas.get("municipios", [])}:
            self.regioes_sc = [r[0] for r in self._con.execute(
                "SELECT DISTINCT regiao_saude FROM municipios WHERE uf = 'SC' AND regiao_saude IS NOT NULL ORDER BY 1"
            ).fetchall()]
        self.categorias_cid = {r[0] for r in self._con.execute("SELECT categoria FROM cid10_categorias").fetchall()}
        # Códigos de 4 caracteres aceitos: subcategorias oficiais (se baixadas)
        # mais todos os códigos que aparecem na base.
        self.codigos_cid = set(self.categorias_cid)
        if "cid10_codigos" in self.tabelas:
            self.codigos_cid |= {r[0] for r in self._con.execute("SELECT codigo FROM cid10_codigos").fetchall()}

    @property
    def sintetica(self) -> bool:
        """Diz se a base foi gerada com dados sintéticos.

        Returns:
            True quando os metadados indicam fonte ``sintetica``.
        """
        return self.metadados.get("fonte") == "sintetica"

    def esquema_texto(self) -> str:
        """Monta o esquema da base para os prompts.

        Cada tabela aparece como um ``CREATE TABLE`` com um comentário por coluna,
        tirado de `COMENTARIOS`.

        Returns:
            O texto do esquema.
        """
        partes = []
        for tabela in TABELAS_DO_ESQUEMA:
            if tabela not in self.colunas:
                continue
            linhas = [f"-- {COMENTARIOS.get(tabela, '')}", f"CREATE TABLE {tabela} ("]
            cols = self.colunas[tabela]
            for i, (col, tipo) in enumerate(cols):
                virgula = "," if i < len(cols) - 1 else ""
                coment = COMENTARIOS.get(f"{tabela}.{col}")
                if tabela == "municipios" and col == "regiao_saude" and self.regioes_sc:
                    coment = f"{coment}; em SC: " + ", ".join(f"'{r}'" for r in self.regioes_sc)
                linhas.append(f"  {col} {tipo}{virgula}" + (f"  -- {coment}" if coment else ""))
            linhas.append(");")
            partes.append("\n".join(linhas))
        return "\n\n".join(partes)

    def executar(self, sql: str, tempo_limite: float = 10.0, max_linhas: int = 5000) -> ResultadoExecucao:
        """Executa uma consulta com tempo-limite, sem nunca levantar exceção.

        Um temporizador interrompe o cursor quando o tempo acaba. Os erros do DuckDB
        são classificados e devolvidos no resultado.

        Args:
            sql: Consulta a executar.
            tempo_limite: Tempo máximo, em segundos.
            max_linhas: Número máximo de linhas guardadas no resultado.

        Returns:
            O resultado, com as linhas ou com o erro e o tipo do erro.
        """
        cursor = self._con.cursor()
        temporizador = threading.Timer(tempo_limite, cursor.interrupt)
        inicio = time.perf_counter()
        res = ResultadoExecucao()
        try:
            temporizador.start()
            rel = cursor.execute(sql)
            if rel.description is None:
                res.erro, res.tipo_erro = "A instrução não devolveu linhas.", "nao_select"
                return res
            res.colunas = [d[0] for d in rel.description]
            linhas = rel.fetchmany(max_linhas + 1)
            res.total_linhas = len(linhas)
            res.linhas = [tuple(valor_json(v) for v in l) for l in linhas[:max_linhas]]
        except duckdb.InterruptException:
            res.erro, res.tipo_erro = f"A consulta passou do tempo-limite de {tempo_limite:.0f} s.", "tempo_limite"
        except duckdb.ParserException as e:
            res.erro, res.tipo_erro = _limpar(e), "sintaxe"
        except duckdb.CatalogException as e:
            res.erro, res.tipo_erro = _limpar(e), "tabela_ou_coluna"
        except duckdb.BinderException as e:
            res.erro, res.tipo_erro = _limpar(e), "tabela_ou_coluna"
        except duckdb.PermissionException as e:
            res.erro, res.tipo_erro = _limpar(e), "nao_select"
        except duckdb.Error as e:
            res.erro, res.tipo_erro = _limpar(e), "execucao"
        finally:
            temporizador.cancel()
            res.segundos = time.perf_counter() - inicio
            try:
                cursor.close()
            except Exception:
                pass
        return res

    def fechar(self) -> None:
        """Fecha a conexão com a base."""
        self._con.close()


def _limpar(e: Exception) -> str:
    """Resume a mensagem de um erro do DuckDB.

    Args:
        e: Exceção levantada pelo DuckDB.

    Returns:
        A mensagem sem o trecho que repete a consulta, com até 500 caracteres.
    """
    msg = str(e).strip()
    return msg.split("\n\nLINE")[0][:500]
