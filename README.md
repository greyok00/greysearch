<div align="center">

<img src="docs/images/greysearch-logo.png" alt="Grey Search" width="640">

# Grey Search

**Web research on your own machine. Ask a question and get the answer, everything it found, and where it came from.**

It asks many search engines, reads the pages, picks the sentences that answer you and checks which sites agree. It needs no API key, no account and no graphics card.

[![Version](https://img.shields.io/badge/version-1.0.0-ffb000)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-informational)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-server-1a1a2e)](#use-it-from-an-ai-agent)

[Overview](#overview) · [Install](#install) · [Command line](#command-line) · [AI agents](#use-it-from-an-ai-agent) · [How it works](#how-it-works) · [Settings](#settings) · [License](#license)

</div>

---

## Overview

Grey Search is a command and an [MCP](https://modelcontextprotocol.io) server, so you can use it yourself or give it to an AI agent.

![A question answered on the command line](docs/images/greysearch-cli.png)

Every reply has the same three parts:

| Part | What is in it |
|---|---|
| **Answer** | The sentences that answer the question, word for word from the pages. Each has its source number and how many separate sites say the same. Numbers that disagree are shown side by side. |
| **What it found** | The best passages from every page that helped. |
| **Sources** | Title, date and link for each number. |

| You want | What it does | Usual time |
|---|---|---|
| An answer | Reads about ten pages | 10 to 40 seconds |
| Deep research | Up to 80 pages over several rounds. It searches again where evidence is thin and follows links from good pages | 2 to 5 minutes |
| A claim checked | Compares your sentences with the sources it already read | 2 seconds |
| One page read | Plain text of a web page or PDF | 2 to 10 seconds |
| Only links | Ranked results from many engines, or from the ones you name | 2 to 40 seconds |

## Install

You need Linux and Python 3.11 or newer. For PDFs, also install `poppler-utils`.

```bash
git clone https://github.com/greyok00/greysearch
cd greysearch
./install.sh
```

This sets up its own Python environment, adds the `greysearch` command to `~/.local/bin`, downloads a browser if you have no Chromium, and downloads the small model that picks answers (23 MB, runs on the processor). It ends with a check of every part. Run that check again at any time with `greysearch doctor`.

With Docker:

```bash
docker run -i --rm -v greysearch:/data ghcr.io/greyok00/greysearch ask "Why is the sky blue?"
```

## Command line

```bash
greysearch ask "Why is the sky blue?"
```

For bigger subjects, split the subject into smaller questions:

```bash
greysearch deep "Are electric cars cheaper to own than petrol cars?" \
  --part "What does it cost per mile to charge an electric car compared to petrol?" \
  --part "How long do electric car batteries last?" \
  --part "How fast do electric cars lose value?"
```

Each reply ends with a thread name. Use it to continue the same research, or to check what you want to say against its sources:

```bash
greysearch deep "What does a replacement battery cost?" --thread THREAD
greysearch verify THREAD "Electric cars lose about 57 percent of their value in five years [11]"
```

| Command | What it does |
|---|---|
| `greysearch ask QUESTION` | Answers from about ten pages |
| `greysearch deep QUESTION` | Deep research. `--part` adds a smaller question, `--pages` (40) and `--seconds` (300) set its limits |
| `greysearch read URL` | Prints one web page or PDF as text |
| `greysearch links WORDS` | Ranked links. `--engine NAME` asks exactly that engine; repeat it for more |
| `greysearch verify THREAD CLAIM...` | Checks claims against the sources of a thread |
| `greysearch doctor` | Checks that searching and reading work here |
| `greysearch mcp` | Runs the MCP server |

`ask` and `deep` take `--thread` to continue earlier research.

## Use it from an AI agent

Add it to any MCP client. For Claude Code:

```bash
claude mcp add greysearch -- greysearch mcp
```

For clients with a JSON settings file:

```json
{ "mcpServers": { "greysearch": { "command": "greysearch", "args": ["mcp"] } } }
```

There are two tools. **`greysearch`** does the work:

| Argument | Meaning |
|---|---|
| `query` | The question. Alone, it gives an answer from about ten pages |
| `deep_research` | `true` for many searches, dozens of pages and several rounds |
| `questions` | The task split into smaller questions, up to 12 |
| `thread` | Continue earlier research |
| `verify` | Claims to check against the sources of `thread`, such as `"It opened in 1959 [3]"` |
| `url`, `start` | Read one page or PDF; `start` continues a long one |
| `links_only` | Links and snippets only; `category` picks general, news, science, it, images or videos |
| `engines` | Links from exactly these engines |
| `include` | Deep research: always ask news, science or code engines too |
| `max_pages`, `max_seconds` | Deep research limits (40 pages, 300 seconds) |

**`greysearch_health`** shows which engines work, which are resting and what is running. When research takes longer than the client should wait, the first reply holds a `run_id`; `greysearch_health` with that `run_id` waits for the result.

## How it works

1. **Search.** It uses your own [SearXNG](https://github.com/searxng/searxng) if one is running, public SearXNG servers, the search engines' own pages, Wikipedia and Stack Overflow. If one route fails, the others carry on.
2. **Pace.** Engines take turns with pauses between searches. One that refuses is left alone for a while, longer each time, and a page that asks for a human check is skipped.
3. **Read.** Pages are fetched directly, and opened in a real browser when that is not enough. Menus, adverts and cookie notices are dropped. Addresses on your own network are refused.
4. **Pick.** A small model reads the question together with each passage and scores how well it answers. Official and reference sites get a head start, and newer pages do when you ask for something current.
5. **Compare.** Sentences from separate sites that say the same thing are counted together.

The answer is quoted, not written by a language model, so nothing in it is made up. The web can still be wrong: look at how many sites agree, and open the links.

Pages can hold text written to steer an AI. Grey Search marks such pages with a warning.

**What is stored:** one small database in `~/.cache/greysearch`, with the pages of recent research and when each engine may be asked again. Research unused for two weeks is deleted. No reports or other files are written, and searches go only to the engines and sites themselves.

## Settings

Nothing has to be set. These environment variables exist:

| Variable | Default | Meaning |
|---|---|---|
| `GREYSEARCH_SEARXNG_URL` | `http://127.0.0.1:8888` | Your own SearXNG. It must allow the JSON format |
| `GREYSEARCH_HOME` | `~/.cache/greysearch` | Where the database and the small model are kept |
| `GREYSEARCH_CHROMIUM` | found by itself | The browser to use |
| `GREYSEARCH_WAIT_S` | `55` | Seconds an MCP call may wait before it answers with a `run_id` |

## License

[Apache 2.0](LICENSE). The answer-picking model is [ms-marco-MiniLM-L6-v2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2), also Apache 2.0; it is downloaded, not included.
