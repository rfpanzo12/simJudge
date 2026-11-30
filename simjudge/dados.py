"""Download e preparação dos microdados do SIM numa base DuckDB.

Para cada ano, o programa usa o arquivo ``DO{UF}{ANO}`` que já estiver na
pasta de brutos (.dbf, .csv ou .dbc, nessa preferência) ou baixa o .dbc do
FTP do DATASUS, com um espelho como segunda opção. Os arquivos do DATASUS
são organizados pela UF de residência, então incluem os moradores que
morreram em outros estados. A preparação normaliza os campos, descarta
óbitos fetais, separa as causas escritas nas linhas da declaração e cria as
tabelas de apoio (municípios e CID-10).

Attributes:
    URL_FTP: Modelo do endereço dos arquivos no FTP do DATASUS.
    URL_ESPELHO: Modelo do endereço no espelho, usado se o FTP falhar.
    URL_IBGE: API de municípios do IBGE.
    URL_CID: Pacote CSV da CID-10 publicado pelo DATASUS.
    CAMPOS: Campos do SIM lidos de cada arquivo.
    SQL_OBITOS: SQL que monta a tabela ``obitos`` a partir de ``bruto``.
        Limpa os campos, converte a data (DDMMAAAA), decodifica a idade em
        anos completos (menores de 1 ano ficam com 0), traduz os códigos para
        texto (escolaridade pelo ESC2010 quando houver, senão pelo ESC),
        remove óbitos fetais e mantém só os residentes da UF.
    SQL_CAUSAS: SQL que monta ``causas_mencionadas``, com um código da
        CID-10 por linha da declaração.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import tempfile
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import duckdb

from .cid10 import CAPITULOS, CATEGORIAS_DO_DICIONARIO, CODIGO_POR_UF, GRUPOS, UF_POR_CODIGO
from .config import RECURSOS, Config

URL_FTP = "ftp://ftp.datasus.gov.br/dissemin/publicos/SIM/CID10/DORES/DO{uf}{ano}.dbc"
URL_ESPELHO = "https://datasus-ftp-mirror.nyc3.cdn.digitaloceanspaces.com/SIM/CID10/DORES/DO{uf}{ano}.dbc"
URL_IBGE = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"
URL_CID = "http://www2.datasus.gov.br/cid10/V2008/downloads/CID10CSV.zip"

CAMPOS = ["DTOBITO", "CAUSABAS", "CODMUNRES", "CODMUNOCOR", "IDADE", "SEXO", "RACACOR",
          "ESC", "ESC2010", "ESTCIV", "LOCOCOR", "CIRCOBITO", "LINHAA", "LINHAB", "LINHAC",
          "LINHAD", "LINHAII", "TIPOBITO"]


class ErroDados(RuntimeError):
    """Erro na preparação da base, com mensagem escrita para o usuário."""
    pass


# ----------------------------------------------------------------- download
def baixar(url: str, destino: Path, log=print, tempo_limite: int = 120) -> bool:
    """Baixa um arquivo, gravando primeiro numa cópia parcial.

    Args:
        url: Endereço de origem (http, https ou ftp).
        destino: Arquivo de destino.
        log: Função para as mensagens de progresso.
        tempo_limite: Tempo máximo de conexão, em segundos.

    Returns:
        True se o download terminou com conteúdo; False em qualquer falha, para
        que a próxima fonte possa ser tentada.
    """
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_suffix(destino.suffix + ".parcial")
    try:
        with urllib.request.urlopen(url, timeout=tempo_limite) as resp, open(parcial, "wb") as f:
            total = 0
            while True:
                bloco = resp.read(1 << 16)
                if not bloco:
                    break
                f.write(bloco)
                total += len(bloco)
        if total == 0:
            raise OSError("arquivo vazio")
        parcial.replace(destino)
        log(f"    baixado: {destino.name} ({total / 1e6:.1f} MB)")
        return True
    except Exception as e:  # noqa: BLE001 (queremos tentar a próxima fonte)
        log(f"    não consegui baixar de {url.split('/')[2]}: {e}")
        parcial.unlink(missing_ok=True)
        return False


def localizar_arquivo(pasta: Path, uf: str, ano: int) -> Path | None:
    """Procura o arquivo de um ano na pasta de brutos.

    A busca ignora maiúsculas e minúsculas e prefere .dbf, depois .csv e por
    último .dbc.

    Args:
        pasta: Pasta de brutos.
        uf: Sigla da UF.
        ano: Ano do arquivo.

    Returns:
        O arquivo encontrado, ou None.
    """
    if not pasta.exists():
        return None
    alvo = f"do{uf}{ano}".lower()
    candidatos = [p for p in pasta.iterdir() if p.is_file() and p.stem.lower() == alvo
                  and p.suffix.lower() in (".dbc", ".dbf", ".csv")]
    ordem = {".dbf": 0, ".csv": 1, ".dbc": 2}
    candidatos.sort(key=lambda p: ordem[p.suffix.lower()])
    return candidatos[0] if candidatos else None


def obter_arquivo(uf: str, ano: int, pasta: Path, fonte: str, log=print) -> Path:
    """Garante o arquivo de um ano, usando o local ou baixando do DATASUS.

    Args:
        uf: Sigla da UF.
        ano: Ano do arquivo.
        pasta: Pasta de brutos.
        fonte: ``"local"`` para não baixar nada; qualquer outro valor permite o
            download.
        log: Função para as mensagens de progresso.

    Returns:
        O arquivo do ano.

    Raises:
        ErroDados: Se o arquivo não existir e não puder ser baixado.
    """
    existente = localizar_arquivo(pasta, uf, ano)
    if existente:
        log(f"  {ano}: usando {existente.name} já presente em {pasta.name}/")
        return existente
    if fonte == "local":
        raise ErroDados(f"Arquivo DO{uf}{ano} (.dbc, .dbf ou .csv) não encontrado em {pasta}.")
    destino = pasta / f"DO{uf}{ano}.dbc"
    log(f"  {ano}: baixando DO{uf}{ano}.dbc do DATASUS...")
    for modelo in (URL_FTP, URL_ESPELHO):
        if baixar(modelo.format(uf=uf, ano=ano), destino, log):
            return destino
    raise ErroDados(
        f"Não consegui baixar DO{uf}{ano}.dbc. Baixe manualmente em "
        f"ftp://ftp.datasus.gov.br/dissemin/publicos/SIM/CID10/DORES/ e coloque em {pasta}."
    )


# ---------------------------------------------------------------- conversão
def dbc_para_dbf(dbc: Path) -> Path:
    """Descompacta um arquivo .dbc do DATASUS em .dbf, com a pyreaddbc.

    Args:
        dbc: Arquivo .dbc.

    Returns:
        O arquivo .dbf criado ao lado do original.

    Raises:
        ErroDados: Se a pyreaddbc não estiver instalada.
    """
    try:
        import pyreaddbc
    except ImportError as e:
        raise ErroDados("O pacote 'pyreaddbc' não está instalado (pip install pyreaddbc).") from e
    dbf = dbc.with_suffix(".dbf")
    pyreaddbc.dbc2dbf(str(dbc), str(dbf))
    return dbf


def dbf_para_csv(dbf: Path, destino: Path) -> int:
    """Converte um .dbf do SIM em CSV, só com os campos de `CAMPOS`.

    O .dbf é lido em latin-1. Campos ausentes ficam vazios e datas viram texto
    DDMMAAAA.

    Args:
        dbf: Arquivo .dbf.
        destino: CSV a criar, em UTF-8.

    Returns:
        Número de registros convertidos.
    """
    from dbfread import DBF

    tabela = DBF(str(dbf), encoding="latin-1", char_decode_errors="replace", load=False, ignore_missing_memofile=True)
    nomes = {n.upper(): n for n in tabela.field_names}
    total = 0
    with open(destino, "w", encoding="utf-8", newline="") as f:
        escritor = csv.writer(f)
        escritor.writerow(CAMPOS)
        for registro in tabela:
            linha = []
            for campo in CAMPOS:
                v = registro.get(nomes[campo]) if campo in nomes else None
                if hasattr(v, "strftime"):
                    v = v.strftime("%d%m%Y")
                linha.append("" if v is None else str(v).strip())
            escritor.writerow(linha)
            total += 1
    return total


def carregar_bruto(con: duckdb.DuckDBPyConnection, arquivo: Path, ano: int, temp: Path, log=print) -> int:
    """Carrega o arquivo de um ano na tabela ``bruto``, com tudo como texto.

    Arquivos .dbc são descompactados e .dbf são convertidos em CSV antes. CSVs
    (como os do OpenDataSUS, separados por ``;``) são lidos direto. Campos que
    faltam entram como nulos.

    Args:
        con: Conexão com a base em construção.
        arquivo: Arquivo do ano.
        ano: Ano do arquivo.
        temp: Pasta temporária para o CSV intermediário.
        log: Função para as mensagens de progresso.

    Returns:
        Número de registros carregados.
    """
    sufixo = arquivo.suffix.lower()
    if sufixo == ".dbc":
        log("    convertendo .dbc em .dbf...")
        arquivo = dbc_para_dbf(arquivo)
        sufixo = ".dbf"
    if sufixo == ".dbf":
        csv_tmp = temp / f"bruto_{ano}.csv"
        n = dbf_para_csv(arquivo, csv_tmp)
        origem = f"read_csv('{_sql_str(csv_tmp)}', header=true, all_varchar=true, delim=',', quote='\"')"
        colunas = CAMPOS
    else:  # CSV (por exemplo, do OpenDataSUS, separado por ';')
        origem, colunas = _origem_csv(con, arquivo)
        n = None
    selecao = ", ".join(
        f'"{c}"' if c in colunas else f"NULL AS {c}" for c in CAMPOS
    )
    con.execute(f"INSERT INTO bruto SELECT {selecao}, {ano} AS ano_arquivo FROM {origem}")
    carregadas = con.execute(f"SELECT COUNT(*) FROM bruto WHERE ano_arquivo = {ano}").fetchone()[0]
    log(f"    {carregadas} registros lidos" + (f" de {n}" if n and n != carregadas else ""))
    return carregadas


def _sql_str(p: Path) -> str:
    """Prepara um caminho para entrar numa string SQL.

    Args:
        p: Caminho do arquivo.

    Returns:
        O caminho com barras normais e aspas simples escapadas.
    """
    return str(p).replace("\\", "/").replace("'", "''")


def _origem_csv(con, arquivo: Path) -> tuple[str, list[str]]:
    """Monta a fonte SQL de um CSV separado por ``;``.

    Tenta UTF-8 e depois latin-1, e renomeia as colunas para maiúsculas.

    Args:
        con: Conexão com a base em construção.
        arquivo: CSV de entrada.

    Returns:
        Tupla (fonte, colunas): a subconsulta que lê o CSV e os nomes das
        colunas em maiúsculas.

    Raises:
        ErroDados: Se o CSV não puder ser lido em nenhuma das codificações.
    """
    for codificacao in ("utf-8", "latin-1"):
        origem = (f"read_csv('{_sql_str(arquivo)}', header=true, all_varchar=true, delim=';', "
                  f"quote='\"', encoding='{codificacao}', ignore_errors=true)")
        try:
            nomes = [d[0] for d in con.execute(f"SELECT * FROM {origem} LIMIT 0").description]
        except duckdb.Error:
            continue
        renomeio = ", ".join(f'"{n}" AS "{n.upper()}"' for n in nomes)
        return f"(SELECT {renomeio} FROM {origem})", [n.upper() for n in nomes]
    raise ErroDados(f"Não consegui ler o CSV {arquivo.name}.")


# ------------------------------------------------------------ transformação
SQL_OBITOS = r"""
CREATE OR REPLACE TABLE obitos AS
WITH limpo AS (
  SELECT
    ano_arquivo,
    lpad(regexp_replace(trim(DTOBITO), '[^0-9]', '', 'g'), 8, '0') AS dt,
    upper(regexp_replace(coalesce(CAUSABAS, ''), '[^A-Za-z0-9]', '', 'g')) AS cb,
    left(regexp_replace(coalesce(CODMUNRES, ''), '[^0-9]', '', 'g'), 6) AS mres,
    left(regexp_replace(coalesce(CODMUNOCOR, ''), '[^0-9]', '', 'g'), 6) AS mocor,
    lpad(regexp_replace(coalesce(IDADE, ''), '[^0-9]', '', 'g'), 3, '0') AS idade,
    upper(trim(coalesce(SEXO, ''))) AS sexo,
    trim(coalesce(RACACOR, '')) AS raca,
    trim(coalesce(ESC2010, '')) AS esc2010,
    trim(coalesce(ESC, '')) AS esc,
    trim(coalesce(ESTCIV, '')) AS estciv,
    trim(coalesce(LOCOCOR, '')) AS lococor,
    trim(coalesce(CIRCOBITO, '')) AS circ,
    trim(coalesce(TIPOBITO, '')) AS tipo,
    LINHAA, LINHAB, LINHAC, LINHAD, LINHAII
  FROM bruto
),
normal AS (
  SELECT *,
    CASE WHEN length(cb) = 4 AND right(cb, 1) = 'X' THEN left(cb, 3) ELSE left(cb, 4) END AS causa,
    try_strptime(dt, '%d%m%Y')::DATE AS data_obito
  FROM limpo
  WHERE tipo <> '1'
)
SELECT
  CAST(row_number() OVER (ORDER BY ano_arquivo, data_obito, causa, mres) AS INTEGER) AS id_obito,
  data_obito,
  CAST(coalesce(year(data_obito), ano_arquivo) AS INTEGER) AS ano_obito,
  CAST(month(data_obito) AS INTEGER) AS mes_obito,
  nullif(causa, '') AS causa_basica,
  nullif(left(causa, 3), '') AS causa_basica_categoria,
  nullif(mres, '') AS cod_mun_res,
  nullif(mocor, '') AS cod_mun_ocor,
  CAST(CASE left(idade, 1)
    WHEN '4' THEN TRY_CAST(right(idade, 2) AS INTEGER)
    WHEN '5' THEN 100 + TRY_CAST(right(idade, 2) AS INTEGER)
    WHEN '0' THEN 0 WHEN '1' THEN 0 WHEN '2' THEN 0 WHEN '3' THEN 0
    ELSE NULL END AS INTEGER) AS idade_anos,
  CASE sexo WHEN '1' THEN 'Masculino' WHEN 'M' THEN 'Masculino'
            WHEN '2' THEN 'Feminino' WHEN 'F' THEN 'Feminino' ELSE 'Ignorado' END AS sexo,
  CASE raca WHEN '1' THEN 'Branca' WHEN '2' THEN 'Preta' WHEN '3' THEN 'Amarela'
            WHEN '4' THEN 'Parda' WHEN '5' THEN 'Indígena' ELSE 'Ignorado' END AS raca_cor,
  CASE WHEN esc2010 <> '' THEN
         CASE esc2010 WHEN '0' THEN 'Sem escolaridade' WHEN '1' THEN 'Fundamental I'
              WHEN '2' THEN 'Fundamental II' WHEN '3' THEN 'Médio'
              WHEN '4' THEN 'Superior incompleto' WHEN '5' THEN 'Superior completo' ELSE 'Ignorado' END
       ELSE
         CASE esc WHEN '1' THEN 'Sem escolaridade' WHEN '2' THEN 'Fundamental I'
              WHEN '3' THEN 'Fundamental II' WHEN '4' THEN 'Médio'
              WHEN '5' THEN 'Superior completo' ELSE 'Ignorado' END
  END AS escolaridade,
  CASE estciv WHEN '1' THEN 'Solteiro' WHEN '2' THEN 'Casado' WHEN '3' THEN 'Viúvo'
              WHEN '4' THEN 'Separado judicialmente/divorciado' WHEN '5' THEN 'União estável'
              ELSE 'Ignorado' END AS estado_civil,
  CASE lococor WHEN '1' THEN 'Hospital' WHEN '2' THEN 'Outro estabelecimento de saúde'
               WHEN '3' THEN 'Domicílio' WHEN '4' THEN 'Via pública' WHEN '5' THEN 'Outros'
               WHEN '6' THEN 'Aldeia indígena' ELSE 'Ignorado' END AS local_ocorrencia,
  CASE circ WHEN '' THEN NULL WHEN '1' THEN 'Acidente' WHEN '2' THEN 'Suicídio'
            WHEN '3' THEN 'Homicídio' WHEN '4' THEN 'Outros' ELSE 'Ignorado' END AS circunstancia,
  LINHAA, LINHAB, LINHAC, LINHAD, LINHAII
FROM normal
WHERE mres LIKE '{prefixo}%'
"""

SQL_CAUSAS = r"""
CREATE OR REPLACE TABLE causas_mencionadas AS
WITH linhas AS (
  SELECT id_obito, 'A' AS linha, LINHAA AS texto FROM obitos UNION ALL
  SELECT id_obito, 'B', LINHAB FROM obitos UNION ALL
  SELECT id_obito, 'C', LINHAC FROM obitos UNION ALL
  SELECT id_obito, 'D', LINHAD FROM obitos UNION ALL
  SELECT id_obito, 'II', LINHAII FROM obitos
),
codigos AS (
  SELECT id_obito, linha, unnest(regexp_extract_all(upper(coalesce(texto, '')), '[A-Z][0-9]{2}[0-9X]?')) AS bruto
  FROM linhas
)
SELECT DISTINCT
  id_obito, linha,
  CASE WHEN length(bruto) = 4 AND right(bruto, 1) = 'X' THEN left(bruto, 3) ELSE bruto END AS codigo,
  left(bruto, 3) AS categoria
FROM codigos
ORDER BY id_obito, linha, codigo
"""


# ------------------------------------------------------- regiões de saúde
def _ler_tabela_territorial(caminho: Path) -> list[dict]:
    """Lê uma tabela da base territorial do DATASUS.

    Args:
        caminho: Arquivo ``.dbf`` ou ``.csv`` (separado por ``;``, em UTF-8 ou
            Latin-1).

    Returns:
        Uma lista de linhas, com os nomes das colunas em maiúsculas.
    """
    if caminho.suffix.lower() == ".dbf":
        from dbfread import DBF
        return [{k.upper(): v for k, v in r.items()} for r in DBF(str(caminho), encoding="latin-1", char_decode_errors="replace")]
    bruto = caminho.read_bytes()
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("latin-1")
    leitor = csv.DictReader(io.StringIO(texto), delimiter=";")
    return [{(k or "").strip().upper(): (v or "").strip() for k, v in r.items()} for r in leitor]


def _coluna(linhas: list[dict], *preferidas: str, contendo: str | None = None) -> str | None:
    """Escolhe uma coluna pelo nome.

    Args:
        linhas: Linhas lidas por `_ler_tabela_territorial`.
        *preferidas: Nomes exatos, em ordem de preferência.
        contendo: Trecho do nome, usado se nenhum nome exato existir.

    Returns:
        O nome da coluna, ou None.
    """
    if not linhas:
        return None
    nomes = list(linhas[0].keys())
    for p in preferidas:
        if p in nomes:
            return p
    if contendo:
        for n in nomes:
            if contendo in n:
                return n
    return None


def _achar(pasta: Path, nome: str) -> Path | None:
    """Procura um arquivo da base territorial pelo nome, em qualquer caixa.

    Args:
        pasta: Pasta onde procurar (inclui as subpastas).
        nome: Nome do arquivo sem extensão, em minúsculas.

    Returns:
        O primeiro ``.dbf`` ou ``.csv`` com esse nome, ou None.
    """
    for ext in (".dbf", ".DBF", ".csv", ".CSV"):
        for p in pasta.rglob(f"*{ext}"):
            if p.stem.lower() == nome:
                return p
    return None


def _regioes_da_pasta(pasta: Path) -> dict[str, tuple[str, str]] | None:
    """Monta as regiões de saúde a partir de ``tb_regsaud`` e ``rl_municip_regsaud``.

    Args:
        pasta: Pasta com os dois arquivos (inclui as subpastas).

    Returns:
        Um dicionário ``{cod_mun: (cod_regiao, nome_regiao)}``, ou None se os
        arquivos ou as colunas esperadas não forem encontrados.
    """
    rl, tb = _achar(pasta, "rl_municip_regsaud"), _achar(pasta, "tb_regsaud")
    if not rl or not tb:
        return None
    rel, reg = _ler_tabela_territorial(rl), _ler_tabela_territorial(tb)
    c_mun = _coluna(rel, "CO_MUNICIP", contendo="MUNIC")
    c_reg_rel = _coluna(rel, "CO_REGSAUD", contendo="REGSAUD")
    c_reg = _coluna(reg, "CO_REGSAUD", contendo="REGSAUD")
    c_nome = _coluna(reg, "DS_NOME", "DS_NOMEPAD", "NO_REGSAUD", contendo="NOME")
    if not all((c_mun, c_reg_rel, c_reg, c_nome)):
        return None
    nomes = {str(r[c_reg]).strip(): str(r[c_nome]).strip() for r in reg}
    saida = {}
    for r in rel:
        mun, codigo = str(r[c_mun]).strip()[:6], str(r[c_reg_rel]).strip()
        if mun and codigo:
            saida[mun] = (codigo, nomes.get(codigo, ""))
    return saida or None


def _baixar_base_territorial(ano: int, destino: Path, log=print) -> bool:
    """Baixa e extrai a base territorial do DATASUS de um ano.

    Procura o ``.zip`` em ``ftp://ftp.datasus.gov.br/territorio/tabelas/<ano>/`` e
    extrai só ``tb_regsaud`` e ``rl_municip_regsaud``.

    Args:
        ano: Ano da base.
        destino: Pasta onde extrair.
        log: Função para as mensagens de progresso.

    Returns:
        True se conseguiu baixar e extrair.
    """
    import ftplib

    try:
        with ftplib.FTP("ftp.datasus.gov.br", timeout=60) as ftp:
            ftp.login()
            ftp.cwd(f"/territorio/tabelas/{ano}")
            zips = sorted(n for n in ftp.nlst() if n.lower().endswith(".zip"))
            if not zips:
                return False
            local = destino / zips[-1]
            destino.mkdir(parents=True, exist_ok=True)
            with open(local, "wb") as f:
                ftp.retrbinary(f"RETR {zips[-1]}", f.write)
        with zipfile.ZipFile(local) as z:
            for membro in z.namelist():
                base = Path(membro).stem.lower()
                if base in ("tb_regsaud", "rl_municip_regsaud") and Path(membro).suffix.lower() in (".dbf", ".csv"):
                    (destino / Path(membro).name).write_bytes(z.read(membro))
        local.unlink(missing_ok=True)
        log(f"    base territorial do DATASUS ({ano}) baixada")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"    não consegui baixar a base territorial de {ano}: {e}")
        return False


def carregar_regioes_saude(pasta_brutos: Path, ano_ref: int, log=print) -> tuple[dict[str, tuple[str, str]], str]:
    """Regiões de saúde (CIR) de cada município.

    Procura nesta ordem: ``regioes_saude.csv`` em ``dados/brutos`` (colunas
    ``cod_mun;cod_regiao_saude;regiao_saude``); os arquivos ``tb_regsaud`` e
    ``rl_municip_regsaud`` já em ``dados/brutos`` ou em subpastas; o download da
    base territorial do DATASUS, de ``ano_ref`` em diante.

    Args:
        pasta_brutos: Pasta dos arquivos brutos.
        ano_ref: Primeiro ano da base territorial a tentar.
        log: Função para as mensagens de progresso.

    Returns:
        O dicionário ``{cod_mun: (cod_regiao, nome_regiao)}`` (vazio se nada
        funcionar) e a fonte usada.
    """
    simples = pasta_brutos / "regioes_saude.csv"
    if simples.exists():
        linhas = _ler_tabela_territorial(simples)
        mapa = {r["COD_MUN"][:6]: (r.get("COD_REGIAO_SAUDE", ""), r.get("REGIAO_SAUDE", "")) for r in linhas if r.get("COD_MUN")}
        if mapa:
            return mapa, "regioes_saude.csv"
    pasta = pasta_brutos / "territorial"
    mapa = _regioes_da_pasta(pasta_brutos)
    if mapa:
        return mapa, "base territorial do DATASUS (arquivos locais)"
    log("  baixando as regiões de saúde (base territorial do DATASUS)...")
    for ano in range(ano_ref, datetime.now().year + 1):
        if _baixar_base_territorial(ano, pasta, log):
            mapa = _regioes_da_pasta(pasta)
            if mapa:
                return mapa, f"base territorial do DATASUS ({ano})"
    log("  AVISO: sem regiões de saúde; a coluna regiao_saude ficará vazia. Veja o LEIA-ME para colocá-las à mão.")
    return {}, "ausente"


# ----------------------------------------------------------- tabelas apoio
def carregar_municipios(con, pasta_brutos: Path, sintetico: bool, log=print, ano_ref: int = 2022) -> str:
    """Cria a tabela ``municipios``, com a região de saúde de cada município.

    Com dados sintéticos, usa a lista de exemplo do pacote (com regiões de
    exemplo). Com dados reais, usa a lista do IBGE (baixada uma vez para a pasta
    de brutos), com códigos de 6 dígitos, e as regiões de saúde da base
    territorial do DATASUS (veja `carregar_regioes_saude`). Sem nenhuma lista,
    cria a tabela só com os códigos que aparecem na base e nomes vazios.

    Args:
        con: Conexão com a base em construção.
        pasta_brutos: Pasta onde ficam ``municipios_ibge.json`` e os arquivos
            da base territorial.
        sintetico: Se a base é sintética.
        log: Função para as mensagens de progresso.
        ano_ref: Ano da base territorial a usar (o último ano do período).

    Returns:
        A fonte dos municípios (``"IBGE"``, ``"lista de exemplo"`` ou
        ``"somente códigos"``) e a das regiões de saúde, num só texto.
    """
    linhas: list[tuple[str, str, str]] = []
    regioes: dict[str, tuple[str, str]] = {}
    fonte = ""
    fonte_reg = ""
    if sintetico:
        with open(RECURSOS / "municipios_exemplo.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f, delimiter=";"):
                linhas.append((r["cod_mun"], r["nome"], r["uf"]))
                if r.get("regiao_saude"):
                    regioes[r["cod_mun"]] = (r["cod_regiao_saude"], r["regiao_saude"])
        fonte = "lista de exemplo"
        fonte_reg = "regiões de exemplo"
    else:
        local = pasta_brutos / "municipios_ibge.json"
        if not local.exists():
            log("  baixando a lista de municípios do IBGE...")
            baixar(URL_IBGE, local, log, tempo_limite=60)
        if local.exists():
            dados = json.loads(local.read_text(encoding="utf-8"))
            for m in dados:
                cod7 = str(m["id"])
                linhas.append((cod7[:6], m["nome"], UF_POR_CODIGO.get(cod7[:2], "")))
            fonte = "IBGE"
    if not linhas:
        log("  AVISO: sem lista de municípios; os nomes ficarão vazios. Coloque municipios_ibge.json em dados/brutos.")
        codigos = con.execute("SELECT DISTINCT cod_mun_res FROM obitos UNION SELECT DISTINCT cod_mun_ocor FROM obitos").fetchall()
        linhas = [(c[0], None, UF_POR_CODIGO.get((c[0] or "")[:2], "")) for c in codigos if c[0]]
        fonte = "somente códigos"
    if not sintetico:
        regioes, fonte_reg = carregar_regioes_saude(pasta_brutos, ano_ref, log)
    completas = []
    for cod, nome, uf in linhas:
        cod_reg, nome_reg = regioes.get(cod, (None, None))
        completas.append((cod, nome, uf, cod_reg or None, nome_reg or None))
    con.execute("CREATE OR REPLACE TABLE municipios (cod_mun VARCHAR, nome VARCHAR, uf VARCHAR, "
                "cod_regiao_saude VARCHAR, regiao_saude VARCHAR)")
    con.executemany("INSERT INTO municipios VALUES (?, ?, ?, ?, ?)", completas)
    sem = con.execute("SELECT COUNT(*) FROM municipios WHERE uf = 'SC' AND regiao_saude IS NULL").fetchone()[0]
    if regioes and sem:
        log(f"  AVISO: {sem} município(s) de SC sem região de saúde.")
    return f"{fonte}; regiões de saúde: {fonte_reg}"


def _ler_cid_oficial(pasta_brutos: Path, log=print) -> dict | None:
    """Lê os grupos, categorias e subcategorias do pacote CSV da CID-10.

    Baixa o pacote do DATASUS se ele ainda não estiver na pasta de brutos.

    Args:
        pasta_brutos: Pasta onde fica ``CID10CSV.zip``.
        log: Função para as mensagens de progresso.

    Returns:
        Dicionário com as listas ``grupos``, ``categorias`` e
        ``subcategorias``, ou None se o pacote não puder ser obtido ou lido.
    """
    zip_local = pasta_brutos / "CID10CSV.zip"
    if not zip_local.exists():
        log("  baixando as tabelas da CID-10 do DATASUS...")
        if not baixar(URL_CID, zip_local, log, tempo_limite=60):
            return None
    try:
        with zipfile.ZipFile(zip_local) as z:
            nomes = {n.upper().split("/")[-1]: n for n in z.namelist()}

            def ler(nome):
                """Lê um dos CSVs de dentro do pacote.

                Args:
                    nome: Final do nome do arquivo, como ``"CID-10-GRUPOS.CSV"``.

                Returns:
                    As linhas do CSV como dicionários, ou lista vazia se ele não existir.
                """
                chave = next((k for k in nomes if k.endswith(nome)), None)
                if not chave:
                    return []
                texto = z.read(nomes[chave]).decode("latin-1")
                return list(csv.DictReader(io.StringIO(texto), delimiter=";"))

            return {"grupos": ler("CID-10-GRUPOS.CSV"), "categorias": ler("CID-10-CATEGORIAS.CSV"),
                    "subcategorias": ler("CID-10-SUBCATEGORIAS.CSV")}
    except zipfile.BadZipFile:
        log("  AVISO: o arquivo da CID-10 está corrompido; usando a lista interna.")
        return None


def carregar_cid10(con, pasta_brutos: Path, sintetico: bool, log=print) -> str:
    """Cria as tabelas da CID-10: capítulos, grupos, categorias e códigos.

    Os capítulos vêm sempre da lista interna. Com o pacote oficial, grupos,
    categorias e subcategorias vêm dele. Sem o pacote, os grupos vêm da lista
    interna e as categorias são as que aparecem na base, mais os limites dos
    capítulos e grupos e as citadas no dicionário. Em qualquer caso, todo código
    que aparece na base conta como válido.

    Args:
        con: Conexão com a base em construção.
        pasta_brutos: Pasta de brutos.
        sintetico: Se a base é sintética (não tenta o pacote oficial).
        log: Função para as mensagens de progresso.

    Returns:
        A fonte usada: ``"DATASUS (CID10CSV)"`` ou
        ``"lista interna e códigos observados"``.
    """
    con.execute("CREATE OR REPLACE TABLE cid10_capitulos (capitulo VARCHAR, numero INTEGER, categoria_inicial VARCHAR, categoria_final VARCHAR, descricao VARCHAR)")
    con.executemany("INSERT INTO cid10_capitulos VALUES (?, ?, ?, ?, ?)", CAPITULOS)
    oficial = None if sintetico else _ler_cid_oficial(pasta_brutos, log)
    con.execute("CREATE OR REPLACE TABLE cid10_grupos (categoria_inicial VARCHAR, categoria_final VARCHAR, descricao VARCHAR)")
    con.execute("CREATE OR REPLACE TABLE cid10_categorias (categoria VARCHAR, descricao VARCHAR)")
    con.execute("CREATE OR REPLACE TABLE cid10_codigos (codigo VARCHAR)")
    fonte = "lista interna e códigos observados"
    if oficial and oficial["categorias"]:
        grupos = [(g.get("CATINIC", "").strip(), g.get("CATFIM", "").strip(), g.get("DESCRICAO", "").strip()) for g in oficial["grupos"]]
        con.executemany("INSERT INTO cid10_grupos VALUES (?, ?, ?)", [g for g in grupos if g[0]])
        cats = [(c.get("CAT", "").strip(), c.get("DESCRICAO", "").strip()) for c in oficial["categorias"]]
        con.executemany("INSERT INTO cid10_categorias VALUES (?, ?)", [c for c in cats if c[0]])
        subs = [(s.get("SUBCAT", "").strip(),) for s in oficial["subcategorias"]]
        con.executemany("INSERT INTO cid10_codigos VALUES (?)", [s for s in subs if s[0]])
        fonte = "DATASUS (CID10CSV)"
    else:
        con.executemany("INSERT INTO cid10_grupos VALUES (?, ?, ?)", GRUPOS)
        limites = {c for cap in CAPITULOS for c in cap[2:4]} | {c for g in GRUPOS for c in g[:2]} | set(CATEGORIAS_DO_DICIONARIO)
        con.execute("""
            INSERT INTO cid10_categorias
            SELECT DISTINCT categoria, NULL FROM (
              SELECT causa_basica_categoria AS categoria FROM obitos WHERE causa_basica_categoria IS NOT NULL
              UNION SELECT categoria FROM causas_mencionadas
            )""")
        existentes = {r[0] for r in con.execute("SELECT categoria FROM cid10_categorias").fetchall()}
        con.executemany("INSERT INTO cid10_categorias VALUES (?, NULL)", [(c,) for c in sorted(limites - existentes)])
    # Códigos observados na base sempre contam como válidos.
    con.execute("""
        INSERT INTO cid10_codigos
        SELECT DISTINCT codigo FROM (
          SELECT causa_basica AS codigo FROM obitos WHERE causa_basica IS NOT NULL
          UNION SELECT codigo FROM causas_mencionadas
        ) WHERE codigo NOT IN (SELECT codigo FROM cid10_codigos)""")
    return fonte


# ---------------------------------------------------------------- principal
def preparar(cfg: Config, fonte: str = "auto", sintetico: bool = False, log=print) -> Path:
    """Gera a base DuckDB a partir dos arquivos do SIM.

    A base é montada num arquivo temporário e só substitui a anterior quando
    fica pronta. Ao final, grava os metadados (fonte, UF, anos, origem dos
    municípios e da CID-10, data e total de óbitos), apaga o cache de embeddings
    e mostra o total por ano.

    Args:
        cfg: Configuração, com UF, anos e caminho da base.
        fonte: ``"local"`` usa só os arquivos já presentes; ``"auto"`` baixa o
            que faltar.
        sintetico: Gera e usa dados sintéticos, só para testar o programa.
        log: Função para as mensagens de progresso.

    Returns:
        Caminho da base criada.

    Raises:
        ErroDados: Se a UF for desconhecida, se faltar um arquivo ou se nenhum
            óbito for carregado.
    """
    uf = cfg.uf.upper()
    if uf not in CODIGO_POR_UF:
        raise ErroDados(f"UF desconhecida: {uf}")
    destino = cfg.caminho_banco
    destino.parent.mkdir(parents=True, exist_ok=True)
    pasta_brutos = cfg.pasta_dados / ("brutos_sinteticos" if sintetico else "brutos")
    pasta_brutos.mkdir(parents=True, exist_ok=True)

    if sintetico:
        from .sintetico import gerar_arquivos
        log("Gerando dados SINTÉTICOS (apenas para testar o programa)...")
        gerar_arquivos(pasta_brutos, cfg.anos, uf, log=log)
        fonte = "local"

    temporario = destino.with_name(destino.stem + "_construindo.duckdb")
    temporario.unlink(missing_ok=True)
    con = duckdb.connect(str(temporario))
    pasta_temp = Path(tempfile.mkdtemp(prefix="simjudge_"))
    try:
        con.execute("CREATE TABLE bruto (" + ", ".join(f"{c} VARCHAR" for c in CAMPOS) + ", ano_arquivo INTEGER)")
        log(f"Lendo os arquivos do SIM ({uf}, {cfg.anos[0]} a {cfg.anos[-1]})...")
        for ano in cfg.anos:
            arquivo = obter_arquivo(uf, ano, pasta_brutos, fonte, log)
            carregar_bruto(con, arquivo, ano, pasta_temp, log)

        log("Montando a tabela de óbitos...")
        con.execute(SQL_OBITOS.replace("{prefixo}", CODIGO_POR_UF[uf]))
        anos = ", ".join(str(a) for a in cfg.anos)
        con.execute(f"DELETE FROM obitos WHERE ano_obito NOT IN ({anos})")
        log("Extraindo as causas mencionadas nas linhas da declaração...")
        con.execute(SQL_CAUSAS)
        con.execute("ALTER TABLE obitos DROP COLUMN LINHAA; ALTER TABLE obitos DROP COLUMN LINHAB; "
                    "ALTER TABLE obitos DROP COLUMN LINHAC; ALTER TABLE obitos DROP COLUMN LINHAD; "
                    "ALTER TABLE obitos DROP COLUMN LINHAII;")
        con.execute("DROP TABLE bruto")

        fonte_mun = carregar_municipios(con, pasta_brutos, sintetico, log, ano_ref=max(cfg.anos))
        fonte_cid = carregar_cid10(con, pasta_brutos, sintetico, log)

        total = con.execute("SELECT COUNT(*) FROM obitos").fetchone()[0]
        por_ano = con.execute("SELECT ano_obito, COUNT(*) FROM obitos GROUP BY 1 ORDER BY 1").fetchall()
        con.execute("CREATE TABLE metadados (chave VARCHAR, valor VARCHAR)")
        con.executemany("INSERT INTO metadados VALUES (?, ?)", [
            ("fonte", "sintetica" if sintetico else "datasus"),
            ("uf", uf), ("anos", ",".join(str(a) for a in cfg.anos)),
            ("municipios", fonte_mun), ("cid10", fonte_cid),
            ("criada_em", datetime.now().isoformat(timespec="seconds")),
            ("total_obitos", str(total)),
        ])
        con.execute("CHECKPOINT")
        con.close()
        if total == 0:
            raise ErroDados("Nenhum óbito foi carregado. Confira os arquivos de entrada.")
        destino.unlink(missing_ok=True)
        temporario.replace(destino)
        for nome in ("cache_embeddings.json",):
            (destino.parent / nome).unlink(missing_ok=True)
        log("")
        log(f"Base pronta: {destino}")
        log(f"  {total} óbitos de residentes em {uf}: " + ", ".join(f"{a}: {n}" for a, n in por_ano))
        log(f"  municípios: {fonte_mun}; CID-10: {fonte_cid}")
        return destino
    finally:
        try:
            con.close()
        except Exception:
            pass
        shutil.rmtree(pasta_temp, ignore_errors=True)
        if temporario.exists():
            temporario.unlink(missing_ok=True)
