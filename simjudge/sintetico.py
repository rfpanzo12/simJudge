"""Gera arquivos SINTÉTICOS no formato do SIM (DBF), só para testar o programa.

Os números não correspondem à realidade. Para o artigo, use os dados do
DATASUS. A geração é determinística: cada ano usa uma semente fixa, então os
mesmos arquivos saem toda vez.

Attributes:
    TOTAL_POR_ANO: Número de registros gerados por ano (multiplicado pela
        escala).
    CAUSAS: Para cada grupo de causas, os códigos possíveis e seus pesos.
    PESOS_POR_IDADE: Peso de cada grupo de causas por faixa etária.
    COVID_POR_ANO: Probabilidade base de um óbito por COVID-19 em cada ano.
    PESO_MES_COVID: Distribuição mensal dos óbitos por COVID-19 em cada ano.
    ASSOCIADAS: Códigos usados como causas associadas nas linhas da
        declaração.
    CAMPOS_DBF: Nome e largura de cada campo do DBF gerado.
"""

from __future__ import annotations

import csv
import datetime as dt
import random
import struct
from pathlib import Path

from .config import RECURSOS

TOTAL_POR_ANO = {2018: 46000, 2019: 47500, 2020: 53000, 2021: 62000, 2022: 52000}

# (código, peso) por grupo de causa
CAUSAS = {
    "circulatorio": [("I219", 30), ("I64X", 15), ("I10X", 10), ("I509", 10), ("I251", 10), ("I639", 10), ("I119", 5), ("I48X", 5), ("I678", 5)],
    "neoplasia": [("C349", 15), ("C509", 8), ("C189", 8), ("C61X", 6), ("C169", 6), ("C259", 6), ("C220", 4), ("C719", 3), ("C159", 3), ("C800", 5), ("D469", 2)],
    "respiratorio": [("J189", 35), ("J449", 25), ("J960", 10), ("J841", 5), ("J690", 5), ("J981", 5), ("J459", 5), ("J80X", 10)],
    "externa": [("V892", 20), ("X954", 15), ("X700", 12), ("W010", 8), ("W189", 8), ("X599", 10), ("W699", 5), ("Y349", 7), ("V031", 5), ("X993", 5)],
    "endocrino": [("E149", 50), ("E119", 20), ("E43X", 10), ("E46X", 10), ("E86X", 10)],
    "digestivo": [("K746", 30), ("K922", 15), ("K566", 15), ("K859", 10), ("K703", 15), ("K631", 15)],
    "nervoso": [("G309", 50), ("G20X", 20), ("G931", 15), ("G122", 15)],
    "infeccioso": [("A419", 60), ("B24X", 20), ("A162", 10), ("A90X", 10)],
    "mal_definida": [("R99X", 60), ("R688", 20), ("R092", 20)],
    "geniturinario": [("N189", 60), ("N390", 40)],
    "perinatal": [("P220", 40), ("P369", 30), ("P071", 30)],
    "malformacao": [("Q249", 60), ("Q909", 40)],
    "materna": [("O149", 50), ("O720", 50)],
    "mental": [("F102", 60), ("F03X", 40)],
    "covid": [("B342", 100)],
}

PESOS_POR_IDADE = {
    "infantil": {"perinatal": 55, "malformacao": 20, "infeccioso": 8, "respiratorio": 8, "externa": 4, "mal_definida": 5},
    "crianca": {"externa": 30, "neoplasia": 15, "respiratorio": 15, "malformacao": 10, "nervoso": 10, "infeccioso": 10, "mal_definida": 10},
    "jovem": {"externa": 60, "neoplasia": 8, "infeccioso": 6, "circulatorio": 5, "mental": 4, "nervoso": 5, "mal_definida": 6, "materna": 2, "respiratorio": 4},
    "adulto": {"neoplasia": 26, "circulatorio": 24, "externa": 14, "digestivo": 8, "endocrino": 5, "respiratorio": 6, "infeccioso": 5, "mental": 3, "mal_definida": 5, "nervoso": 2, "geniturinario": 1, "materna": 1},
    "idoso": {"circulatorio": 32, "neoplasia": 20, "respiratorio": 14, "endocrino": 7, "nervoso": 7, "digestivo": 4, "geniturinario": 4, "mal_definida": 5, "externa": 3, "infeccioso": 3, "mental": 1},
}

COVID_POR_ANO = {2020: 0.10, 2021: 0.22, 2022: 0.03}
PESO_MES_COVID = {2020: [0, 0, 1, 2, 3, 6, 10, 12, 10, 9, 12, 14], 2021: [8, 9, 20, 18, 12, 9, 6, 4, 3, 2, 2, 2], 2022: [6, 10, 5, 2, 2, 3, 4, 3, 2, 1, 2, 4]}

ASSOCIADAS = ["I10X", "E149", "J969", "R092", "I509", "N179", "A419", "J189", "E86X", "I48X"]


def _escolher(rng: random.Random, pares):
    """Sorteia um código conforme os pesos.

    Args:
        rng: Gerador de números aleatórios.
        pares: Pares (código, peso).

    Returns:
        O código sorteado.
    """
    codigos, pesos = zip(*pares)
    return rng.choices(codigos, weights=pesos, k=1)[0]


def _faixa(idade: int) -> str:
    """Classifica a idade numa faixa etária usada nos pesos das causas.

    Args:
        idade: Idade em anos.

    Returns:
        ``infantil`` (0), ``crianca`` (1 a 14), ``jovem`` (15 a 29), ``adulto``
        (30 a 59) ou ``idoso`` (60 ou mais).
    """
    if idade == 0:
        return "infantil"
    if idade < 15:
        return "crianca"
    if idade < 30:
        return "jovem"
    if idade < 60:
        return "adulto"
    return "idoso"


def _idade(rng: random.Random) -> int:
    """Sorteia uma idade com distribuição parecida com a dos óbitos reais.

    Args:
        rng: Gerador de números aleatórios.

    Returns:
        Idade em anos, de 0 a 105.
    """
    r = rng.random()
    if r < 0.015:
        return 0
    if r < 0.018:
        return rng.randint(1, 4)
    if r < 0.024:
        return rng.randint(5, 14)
    if r < 0.075:
        return rng.randint(15, 29)
    if r < 0.30:
        return rng.randint(30, 59)
    return min(105, int(rng.gauss(78, 10)) if rng.random() < 0.97 else rng.randint(60, 104))


def _codigo_idade(rng: random.Random, idade: int) -> str:
    """Codifica a idade no formato do campo IDADE do SIM.

    O primeiro dígito é a unidade (0 a 3 para menores de 1 ano, 4 para anos,
    5 para 100 anos ou mais) e os dois seguintes são a quantidade. Uma pequena
    parte vira ``"999"`` (ignorada).

    Args:
        rng: Gerador de números aleatórios.
        idade: Idade em anos.

    Returns:
        O código de três dígitos.
    """
    if rng.random() < 0.002:
        return "999"
    if idade == 0:
        unidade = rng.choice("0123")
        return f"{unidade}{rng.randint(1, 11 if unidade == '3' else 23):02d}"
    if idade >= 100:
        return f"5{idade - 100:02d}"
    return f"4{max(idade, 1):02d}"


def _circunstancia(causa: str) -> str:
    """Define a circunstância de um óbito por causa externa.

    Usa o módulo ``random`` global nos casos sem categoria definida pela faixa
    de códigos; a semente é fixada em `gerar_arquivos`.

    Args:
        causa: Código da causa básica.

    Returns:
        ``"1"`` (acidente) para V e W, ``"2"`` (suicídio) de X60 a X84, ``"3"``
        (homicídio) de X85 a Y09, um valor sorteado para os demais X e Y e
        texto vazio para causas que não são externas.
    """
    if causa[0] in "VW":
        return "1"
    if "X60" <= causa[:3] <= "X84":
        return "2"
    if "X85" <= causa[:3] <= "Y09":
        return "3"
    if causa[0] in "XY":
        return random.choice(["1", "4", "9"])
    return ""


def gerar_registros(ano: int, municipios: list[dict], rng: random.Random, escala: float = 1.0) -> list[dict]:
    """Gera os registros sintéticos de um ano.

    Sorteia município de residência (pelo peso de cada município de SC), idade,
    sexo, grupo de causa (com COVID-19 conforme o ano), causa, data, local e
    município de ocorrência, além das linhas da declaração.

    Args:
        ano: Ano dos óbitos.
        municipios: Lista de municípios de exemplo, com ``cod_mun``, ``nome``,
            ``uf`` e ``peso``.
        rng: Gerador de números aleatórios.
        escala: Fator aplicado a `TOTAL_POR_ANO`.

    Returns:
        Um dicionário por óbito, com os campos do SIM como texto.
    """
    sc = [m for m in municipios if m["uf"] == "SC"]
    fora = [m for m in municipios if m["uf"] != "SC"]
    polos = [m for m in sc if m["nome"] in ("Florianópolis", "Joinville", "Blumenau", "Chapecó", "Criciúma", "Itajaí", "Lages")]
    pesos = [float(m["peso"]) for m in sc]
    n = int(TOTAL_POR_ANO.get(ano, 50000) * escala)
    registros = []
    for _ in range(n):
        res = rng.choices(sc, weights=pesos, k=1)[0]
        idade = _idade(rng)
        faixa = _faixa(idade)
        sexo = "1" if rng.random() < (0.62 if faixa in ("jovem", "adulto") else 0.52) else "2"
        if rng.random() < 0.001:
            sexo = "0"
        if idade >= 60 and rng.random() < COVID_POR_ANO.get(ano, 0) * 1.1 or (15 <= idade < 60 and rng.random() < COVID_POR_ANO.get(ano, 0) * 0.6):
            grupo = "covid"
        else:
            grupo = _escolher(rng, PESOS_POR_IDADE[faixa].items())
            if grupo == "materna" and sexo != "2":
                grupo = "circulatorio" if faixa != "jovem" else "externa"
        causa = _escolher(rng, CAUSAS[grupo])
        if grupo == "covid":
            mes = rng.choices(range(1, 13), weights=PESO_MES_COVID[ano], k=1)[0]
        else:
            mes = rng.choices(range(1, 13), weights=[8, 8, 8, 8, 9, 10, 10, 10, 9, 8, 8, 8], k=1)[0]
        dia = rng.randint(1, 28)
        data = dt.date(ano, mes, dia)
        if grupo == "externa":
            local = _escolher(rng, [("1", 45), ("3", 15), ("4", 30), ("5", 9), ("9", 1)])
        else:
            local = _escolher(rng, [("1", 68), ("2", 5), ("3", 22), ("5", 3), ("6", 0.3), ("9", 1)])
        r = rng.random()
        if r < 0.80:
            ocor = res
        elif r < 0.965:
            ocor = rng.choice(polos)
        elif r < 0.99:
            ocor = rng.choice(sc)
        else:
            ocor = rng.choice(fora)
        linhas = {"LINHAA": "", "LINHAB": "", "LINHAC": "", "LINHAD": "", "LINHAII": ""}
        cadeia = ["LINHAA", "LINHAB", "LINHAC"][: rng.randint(1, 3)]
        linhas[cadeia[-1]] = "*" + causa
        for campo in cadeia[:-1]:
            linhas[campo] = "*" + rng.choice(ASSOCIADAS)
        if grupo == "covid":
            linhas["LINHAA"] = "*J80X" if len(cadeia) > 1 else linhas["LINHAA"]
            linhas[cadeia[-1]] = "*B342*U071"
        if rng.random() < 0.5:
            linhas["LINHAII"] = "".join("*" + rng.choice(ASSOCIADAS) for _ in range(rng.randint(1, 2)))
        registros.append({
            "TIPOBITO": "2",
            "DTOBITO": data.strftime("%d%m%Y"),
            "CAUSABAS": causa,
            "CODMUNRES": res["cod_mun"],
            "CODMUNOCOR": ocor["cod_mun"],
            "IDADE": _codigo_idade(rng, idade),
            "SEXO": sexo,
            "RACACOR": _escolher(rng, [("1", 85), ("4", 9), ("2", 4), ("3", 0.3), ("5", 0.3), ("", 1.4)]),
            "ESC": "",
            "ESC2010": _escolher(rng, [("0", 6), ("1", 30), ("2", 20), ("3", 18), ("4", 3), ("5", 9), ("9", 14)]),
            "ESTCIV": _escolher(rng, [("1", 18), ("2", 34), ("3", 26), ("4", 8), ("5", 6), ("9", 8)]) if idade >= 15 else "1",
            "LOCOCOR": local,
            "CIRCOBITO": _circunstancia(causa) if grupo == "externa" else "",
            **linhas,
        })
    return registros


CAMPOS_DBF = [("TIPOBITO", 1), ("DTOBITO", 8), ("CAUSABAS", 4), ("CODMUNRES", 6), ("CODMUNOCOR", 6),
              ("IDADE", 3), ("SEXO", 1), ("RACACOR", 1), ("ESC", 1), ("ESC2010", 1), ("ESTCIV", 1),
              ("LOCOCOR", 1), ("CIRCOBITO", 1), ("LINHAA", 20), ("LINHAB", 20), ("LINHAC", 20),
              ("LINHAD", 20), ("LINHAII", 20)]


def escrever_dbf(caminho: Path, registros: list[dict], campos=CAMPOS_DBF) -> None:
    """Escreve um DBF (dBase III) só com campos de texto, como os arquivos do SIM.

    Args:
        caminho: Arquivo a criar.
        registros: Registros com os campos do SIM.
        campos: Nome e largura de cada campo. Valores mais longos são cortados.
    """
    hoje = dt.date.today()
    tam_cabecalho = 32 + 32 * len(campos) + 1
    tam_registro = 1 + sum(t for _, t in campos)
    with open(caminho, "wb") as f:
        f.write(struct.pack("<BBBBIHH20x", 0x03, hoje.year - 1900, hoje.month, hoje.day,
                            len(registros), tam_cabecalho, tam_registro))
        for nome, tamanho in campos:
            f.write(struct.pack("<11sc4xBB14x", nome.encode("ascii"), b"C", tamanho, 0))
        f.write(b"\r")
        for r in registros:
            f.write(b" ")
            for nome, tamanho in campos:
                valor = str(r.get(nome, "") or "")[:tamanho]
                f.write(valor.encode("latin-1").ljust(tamanho, b" "))
        f.write(b"\x1a")


def gerar_arquivos(pasta: Path, anos: list[int], uf: str = "SC", escala: float = 1.0, log=print) -> list[Path]:
    """Gera um DBF sintético por ano na pasta indicada.

    Arquivos que já existem são mantidos.

    Args:
        pasta: Pasta de destino.
        anos: Anos a gerar.
        uf: Sigla da UF, usada no nome do arquivo.
        escala: Fator aplicado ao número de registros.
        log: Função para as mensagens de progresso.

    Returns:
        Os arquivos de cada ano, gerados agora ou já existentes.
    """
    with open(RECURSOS / "municipios_exemplo.csv", encoding="utf-8") as f:
        municipios = list(csv.DictReader(f, delimiter=";"))
    pasta.mkdir(parents=True, exist_ok=True)
    caminhos = []
    for ano in anos:
        destino = pasta / f"DO{uf}{ano}.dbf"
        if destino.exists():
            caminhos.append(destino)
            continue
        rng = random.Random(1000 + ano)
        random.seed(2000 + ano)
        registros = gerar_registros(ano, municipios, rng, escala)
        escrever_dbf(destino, registros)
        log(f"  {ano}: {len(registros)} registros sintéticos")
        caminhos.append(destino)
    return caminhos
