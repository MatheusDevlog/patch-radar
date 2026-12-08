# Patch Radar

Agente em Python para monitoramento automatizado de releases no GitHub (emuladores, ports nativos, drivers e ferramentas do ecossistema Linux) e consulta semântica de changelogs históricos via **RAG**.

---

## Problema e Solução

Acompanhar atualizações em múltiplos projetos open source exige visitar diversos repositórios e interpretar changelogs extensos para identificar mudanças relevantes (correções no Wayland, ganhos de performance, suporte a controles, compatibilidade com drivers).

O **Patch Radar** automatiza esse fluxo com dois modos principais:

- **Modo Radar (`check`):** consulta a GitHub Releases API para repositórios cadastrados, verifica no **SQLite** o que ainda não foi lido, resume e classifica o impacto de cada release em português usando **Google Gemini + Pydantic (Structured Outputs)** e indexa o conteúdo para buscas futuras.
- **Modo Pergunta (`ask`):** responde dúvidas sobre versões anteriores via **RAG** (busca vetorial com **ChromaDB**), citando exatamente a versão e a fonte de origem.

---

## Arquitetura

O projeto segue **Clean Architecture** (`domain`, `use_cases`, `adapters`, `interfaces`), isolando as regras de negócio de detalhes de infraestrutura (HTTP, banco de dados, LLM, banco vetorial e interface), permitindo evoluir da CLI para a interface web (Streamlit) reutilizando os mesmos casos de uso e o mesmo grafo **LangGraph**.

- Especificação detalhada, diagramas Mermaid e contratos: [`docs/architecture.md`](docs/architecture.md)
- Acompanhamento de entregas e checklist de fases: [`docs/roadmap.md`](docs/roadmap.md)
- Diretrizes de engenharia e colaboração: [`AGENTS.md`](AGENTS.md)

---

## Stack Tecnológica

- **Linguagem e Container:** Python 3.12, Docker, Docker Compose, `uv`
- **APIs e Contratos:** `httpx`, `pydantic` v2
- **IA Aplicada e Orquestração:** `google-genai` (Google Gemini), `chromadb` (RAG), `langgraph` (`StateGraph`)
- **Persistência:** SQLite (`sqlite3` com SQL explícito)
- **Interfaces:** `typer` + `rich` (CLI) e `streamlit` (UI Web)
- **Qualidade e CI/CD:** `pytest`, `pytest-cov`, `ruff`, GitHub Actions

---

## Configuração e Execução com Docker

Todo o ambiente de desenvolvimento, CLI, testes e lint roda isolado dentro de container Docker, sem instalar dependências Python no host.

### 1. Pré-requisitos e variáveis de ambiente

Copie o arquivo de exemplo e configure sua chave do Gemini:

```bash
cp .env.example .env
```

Variáveis em `.env`:

| Variável | Obrigatória | Descrição |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | Sim (para `check` e `ask`) | Chave da API do Google Gemini (resumos estruturados e embeddings). |
| `GITHUB_TOKEN` | Não | Personal Access Token do GitHub para ampliar o rate limit da API REST. |
| `PATCH_RADAR_DB_PATH` | Não | Caminho do banco SQLite (padrão: `data/patch_radar.db`). |
| `PATCH_RADAR_CHROMA_PATH` | Não | Diretório de persistência do ChromaDB (padrão: `data/chroma`). |

### 2. Build da imagem

```bash
make build
```

Ou diretamente com Docker Compose:

```bash
docker compose build
```

### 3. Atalhos para executar a CLI

Você pode invocar a CLI diretamente pelo Docker Compose, usar os alvos do `Makefile` ou criar um `alias` na sua sessão de terminal:

```bash
# Diretamente via Docker Compose
docker compose run --rm app patch-radar --help

# Atalhos via Makefile
make radar ARGS="--help"
make list-repos
make check
make check ARGS="--repo zortos293/Lichii --limit 5"
make stats

# Alias opcional no shell (~/.bashrc ou ~/.zshrc)
alias patch-radar='docker compose run --rm app patch-radar'
```

---

## Guia de Comandos da CLI

Categorias aceitas no cadastro: `emulador`, `port`, `linux`, `windows`, `mac`, `driver`, `ferramenta`.

### Cadastrar e listar repositórios

```bash
docker compose run --rm app patch-radar add-repo zortos293/Lichii --category port
docker compose run --rm app patch-radar add-repo PCSX2/pcsx2 --category emulador
docker compose run --rm app patch-radar list-repos
docker compose run --rm app patch-radar list-repos --category port
```

### Verificar novos releases (`check`)

```bash
docker compose run --rm app patch-radar check
docker compose run --rm app patch-radar check --repo zortos293/Lichii --limit 5
docker compose run --rm app patch-radar check --category emulador
```

### Consultar changelogs via RAG (`ask`)

```bash
docker compose run --rm app patch-radar ask "O que mudou no renderizador Vulkan?"
docker compose run --rm app patch-radar ask "Teve correção de áudio?" --repo zortos293/Lichii --top-k 3
```

### Visualizar estatísticas (`stats`)

```bash
docker compose run --rm app patch-radar stats
```

---

## Exemplos de Saída no Terminal

### `check`

```text
Repositórios verificados: 2 | Novos releases: 1 | Ignorados (já processados): 2
╭──────────────── zortos293/Lichii — build-457 ────────────────╮
│ Impacto: alto                                                │
│ Categorias: Vulkan, Linux                                    │
│                                                              │
│ Correções críticas de estabilidade no renderizador Vulkan.   │
│                                                              │
│ Destaques:                                                   │
│ - Menos travamentos ao compilar shaders                      │
╰──────────────────────────────────────────────────────────────╯
```

### `ask`

```text
╭──────────────────── Resposta do Patch Radar ────────────────────╮
│ O pipeline Vulkan recebeu correções de estabilidade na          │
│ build-457, reduzindo travamentos durante a compilação de        │
│ shaders.                                                        │
│                                                                 │
│ Versões citadas: build-457                                      │
│                                                                 │
│ Fontes:                                                         │
│ - https://github.com/zortos293/Lichii/releases/tag/build-457    │
╰─────────────────────────────────────────────────────────────────╯
```

### `stats`

```text
   Estatísticas do Patch Radar
┏━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ Métrica                  ┃ Valor ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━┩
│ Repositórios monitorados │     2 │
│ Releases processados     │     3 │
│ Impacto alto             │     1 │
│ Impacto médio            │     1 │
│ Impacto baixo            │     1 │
└──────────────────────────┴───────┘
```

---

## Interface Web (Streamlit)

Além da CLI, o **Patch Radar** disponibiliza uma interface web em **Streamlit** na porta `8501`, executada isoladamente dentro do Docker sem instalar dependências no host e consumindo os mesmos casos de uso e grafo **LangGraph**.

### Subir a interface web

```bash
make ui
```

Ou diretamente via Docker Compose:

```bash
docker compose --profile ui up ui
```

Após inicializar o serviço, acesse no navegador:

- `http://localhost:8501`

### Abas disponíveis

1. **Repositórios e Métricas:** painel de estatísticas (`stats`), cadastro de novos repositórios (`owner/name` + categoria) e tabela filtrável por categoria.
2. **Radar e Histórico:** execução sob demanda de verificação de novidades (`check`) por repositório/categoria e histórico persistido em cards filtráveis por repositório e nível de impacto (`alto`, `medio`, `baixo`).
3. **Chat RAG:** consulta semântica em linguagem natural (`ask`) com filtro opcional por repositório, controle de trechos recuperados (`top_k`), histórico na sessão, versões citadas e links para as fontes.

---

## Testes, Qualidade e CI

A suíte automatizada cobre três camadas sem depender de internet ou cota real da API do Gemini:

- `tests/unit/`: domínio, clientes externos com transporte/SDK simulados, casos de uso com fakes, CLI e smoke tests da UI (`tests/unit/test_ui.py`).
- `tests/integration/`: SQLite real em `:memory:`, ChromaDB local e grafo de estados LangGraph.
- `tests/e2e/`: fluxo ponta a ponta via `CliRunner` integrando CLI → LangGraph → SQLite → ChromaDB (simulando apenas as fronteiras HTTP GitHub/Gemini).

Comandos de validação no Docker:

```bash
make lint
make format
make test
make cov
```

Ou via Docker Compose:

```bash
docker compose run --rm app uv run --no-sync ruff check .
docker compose run --rm app uv run --no-sync ruff format --check .
docker compose run --rm app uv run --no-sync pytest --cov=patch_radar --cov-report=term-missing --cov-fail-under=90
```

O pipeline de CI em [`.github/workflows/ci.yml`](.github/workflows/ci.yml) executa `ruff check .`, `ruff format --check .` e `pytest --cov=patch_radar` exigindo cobertura mínima de **90%**.

---

## Status do Projeto

Em desenvolvimento incremental por fases. Acompanhe o progresso atualizado em [`docs/roadmap.md`](docs/roadmap.md).

---

## Licença

Distribuído sob a licença **MIT**. Consulte [`LICENSE`](LICENSE) para mais detalhes.
