# Dicionário de convenções (SIM, residentes em Santa Catarina, 2018 a 2022)

## Regras gerais
- Cada linha de `obitos` é um óbito de residente em Santa Catarina. Não filtre a UF de residência: todos já são de SC.
- Ano é o ano do óbito (`ano_obito`); mês é `mes_obito` (1 a 12); trimestre é `quarter(data_obito)`.
- "No período" ou sem ano na pergunta significa todos os anos da base (2018 a 2022).

## Causa do óbito
- Por padrão, use a causa básica: `causa_basica_categoria` (3 caracteres) ou `causa_basica` (código completo).
- Use `causas_mencionadas` só quando a pergunta disser "mencionada", "em alguma linha", "em qualquer linha" ou "causa associada". Nesse caso, junte por `id_obito` e conte óbitos distintos: `COUNT(DISTINCT id_obito)`.
- Faixas de códigos incluem os dois extremos: `causa_basica_categoria BETWEEN 'I00' AND 'I99'`.
- "Homicídios" e "suicídios" seguem os grupos de causas abaixo. Use a coluna `circunstancia` só quando a pergunta falar em "circunstância".

## Lugar
- Município, por padrão, é o de residência (`cod_mun_res`). Expressões como "de", "moradores de" e "residentes em" indicam residência.
- Use o município de ocorrência (`cod_mun_ocor`) só quando a pergunta disser "ocorreu em", "ocorreram em", "município de ocorrência" ou "onde ocorreram".
- Para filtrar pelo nome, junte `municipios` pelo código (`m.cod_mun = o.cod_mun_res` ou `o.cod_mun_ocor`) e use o nome com acentos e a UF: `m.nome = 'Florianópolis' AND m.uf = 'SC'`.
- Região de saúde é a do município de residência: junte `municipios` por `m.cod_mun = o.cod_mun_res` e use `m.regiao_saude` (escreva o nome exatamente como aparece na lista de valores do esquema). "Por região de saúde" agrupa por `m.regiao_saude`.
- Óbitos fora de Santa Catarina: `cod_mun_ocor NOT LIKE '42%'`. Em outro estado específico, junte `municipios` pelo `cod_mun_ocor` e filtre `m.uf`.

## Idade e sexo
- Idade em `idade_anos`: menores de 1 ano têm 0; NULL é idade ignorada.
- "Óbitos infantis" ou "menores de 1 ano": `idade_anos = 0`. "Crianças menores de 5 anos": `idade_anos < 5`.
- "Idosos": 60 anos ou mais. "De A a B anos": `BETWEEN A AND B`.
- "Homens" = `sexo = 'Masculino'`; "mulheres" = `sexo = 'Feminino'`.

## Cálculos
- Proporção é porcentagem de 0 a 100: `ROUND(100.0 * parte / total, 2)`.
- Variação percentual de A (antes) para B (depois): `ROUND(100.0 * (B - A) / A, 2)`.
- Razão: `ROUND(1.0 * a / b, 2)`. Média: `ROUND(AVG(...), 2)`.
- "Os N mais/maiores": `ORDER BY ... DESC LIMIT N`. Em empates, desempate pelo nome ou código.
- A base não tem população: não é possível calcular taxas por habitante.

## Grupos de causas (categorias da causa básica, extremos incluídos)
- Doenças infecciosas e parasitárias (capítulo I): A00 a B99
- COVID-19: `causa_basica = 'B342'`. Menção de COVID-19 nas linhas: códigos 'B342' ou 'U071'
- Neoplasias ou tumores (capítulo II): C00 a D48
- Neoplasias malignas ou câncer: C00 a C97
- Câncer de traqueia, brônquios e pulmões: C33 a C34
- Câncer de mama: C50. Câncer de próstata: C61
- Doenças endócrinas, nutricionais e metabólicas (capítulo IV): E00 a E90
- Diabetes: E10 a E14
- Transtornos mentais e comportamentais (capítulo V): F00 a F99
- Doenças do sistema nervoso (capítulo VI): G00 a G99. Doença de Alzheimer: G30
- Doenças do aparelho circulatório (capítulo IX): I00 a I99
- Doenças hipertensivas: I10 a I15
- Doenças isquêmicas do coração: I20 a I25
- Doenças cerebrovasculares: I60 a I69
- Doenças do aparelho respiratório (capítulo X): J00 a J99
- Pneumonia: J12 a J18
- Doenças crônicas das vias aéreas inferiores: J40 a J47
- Doenças do aparelho digestivo (capítulo XI): K00 a K93
- Doenças do aparelho geniturinário (capítulo XIV): N00 a N99
- Gravidez, parto e puerpério, ou óbitos maternos (capítulo XV): O00 a O99
- Afecções perinatais (capítulo XVI): P00 a P96
- Malformações congênitas (capítulo XVII): Q00 a Q99
- Causas mal definidas (capítulo XVIII): R00 a R99
- Causas externas (capítulo XX): V01 a Y98
- Acidentes de transporte: V01 a V99
- Quedas: W00 a W19
- Afogamento: W65 a W74
- Lesões autoprovocadas intencionalmente: X60 a X84
- Agressões ou homicídios: X85 a Y09
- Outros capítulos: tabela `cid10_capitulos` (juntar com `causa_basica_categoria BETWEEN categoria_inicial AND categoria_final`).
