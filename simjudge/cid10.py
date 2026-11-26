"""Tabelas internas da CID-10 e códigos das UFs.

São usadas quando o pacote oficial da CID-10 não está disponível e na
preparação da base.

Attributes:
    CAPITULOS: Capítulos da CID-10: algarismo romano, número, primeira e
        última categoria e descrição.
    GRUPOS: Grupos citados no dicionário de convenções (um subconjunto dos
        grupos oficiais), com a faixa de categorias e a descrição.
    CATEGORIAS_DO_DICIONARIO: Categorias citadas no dicionário que precisam
        existir na tabela de categorias.
    UF_POR_CODIGO: Sigla da UF por código IBGE de 2 dígitos.
    CODIGO_POR_UF: Código IBGE de 2 dígitos por sigla da UF.
"""

CAPITULOS = [
    ("I", 1, "A00", "B99", "Algumas doenças infecciosas e parasitárias"),
    ("II", 2, "C00", "D48", "Neoplasias (tumores)"),
    ("III", 3, "D50", "D89", "Doenças do sangue e dos órgãos hematopoéticos e alguns transtornos imunitários"),
    ("IV", 4, "E00", "E90", "Doenças endócrinas, nutricionais e metabólicas"),
    ("V", 5, "F00", "F99", "Transtornos mentais e comportamentais"),
    ("VI", 6, "G00", "G99", "Doenças do sistema nervoso"),
    ("VII", 7, "H00", "H59", "Doenças do olho e anexos"),
    ("VIII", 8, "H60", "H95", "Doenças do ouvido e da apófise mastoide"),
    ("IX", 9, "I00", "I99", "Doenças do aparelho circulatório"),
    ("X", 10, "J00", "J99", "Doenças do aparelho respiratório"),
    ("XI", 11, "K00", "K93", "Doenças do aparelho digestivo"),
    ("XII", 12, "L00", "L99", "Doenças da pele e do tecido subcutâneo"),
    ("XIII", 13, "M00", "M99", "Doenças do sistema osteomuscular e do tecido conjuntivo"),
    ("XIV", 14, "N00", "N99", "Doenças do aparelho geniturinário"),
    ("XV", 15, "O00", "O99", "Gravidez, parto e puerpério"),
    ("XVI", 16, "P00", "P96", "Algumas afecções originadas no período perinatal"),
    ("XVII", 17, "Q00", "Q99", "Malformações congênitas, deformidades e anomalias cromossômicas"),
    ("XVIII", 18, "R00", "R99", "Sintomas, sinais e achados anormais não classificados em outra parte (causas mal definidas)"),
    ("XIX", 19, "S00", "T98", "Lesões, envenenamentos e algumas outras consequências de causas externas"),
    ("XX", 20, "V01", "Y98", "Causas externas de morbidade e de mortalidade"),
    ("XXI", 21, "Z00", "Z99", "Fatores que influenciam o estado de saúde e o contato com os serviços de saúde"),
    ("XXII", 22, "U00", "U99", "Códigos para propósitos especiais"),
]

# Grupos usados no dicionário de convenções (subconjunto dos grupos oficiais).
GRUPOS = [
    ("C00", "C97", "Neoplasias malignas"),
    ("C33", "C34", "Neoplasia maligna da traqueia, brônquios e pulmões"),
    ("E10", "E14", "Diabetes mellitus"),
    ("I10", "I15", "Doenças hipertensivas"),
    ("I20", "I25", "Doenças isquêmicas do coração"),
    ("I60", "I69", "Doenças cerebrovasculares"),
    ("J09", "J18", "Influenza e pneumonia"),
    ("J12", "J18", "Pneumonia"),
    ("J40", "J47", "Doenças crônicas das vias aéreas inferiores"),
    ("V01", "V99", "Acidentes de transporte"),
    ("W00", "W19", "Quedas"),
    ("W65", "W74", "Afogamento e submersão acidentais"),
    ("X60", "X84", "Lesões autoprovocadas intencionalmente"),
    ("X85", "Y09", "Agressões"),
]

# Categorias citadas no dicionário (garante que existam na tabela de categorias).
CATEGORIAS_DO_DICIONARIO = ["B34", "C50", "C61", "G30", "U07"]

UF_POR_CODIGO = {
    "11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO",
    "21": "MA", "22": "PI", "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL",
    "28": "SE", "29": "BA", "31": "MG", "32": "ES", "33": "RJ", "35": "SP", "41": "PR",
    "42": "SC", "43": "RS", "50": "MS", "51": "MT", "52": "GO", "53": "DF",
}
CODIGO_POR_UF = {v: k for k, v in UF_POR_CODIGO.items()}
