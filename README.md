<div align="center">

<img src="docs/images/greysearch-logo.png" alt="Grey Search" width="640">

# Grey Search

**Web research on your own machine. Ask a question and get the answer, everything it found, and where it came from.**

It asks many search engines, reads the pages, picks the sentences that answer you and checks which sites agree. It needs no API key, no account and no graphics card.

[![Version](https://img.shields.io/badge/version-1.2.0-ffb000)](pyproject.toml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.10_to_3.14-informational)](pyproject.toml)
[![MCP](https://img.shields.io/badge/MCP-server-1a1a2e)](#use-it-from-an-ai-agent)

[Install](#install) · [Features](#features) · [Overview](#overview) · [Command line](#command-line) · [AI agents](#use-it-from-an-ai-agent) · [How it works](#how-it-works) · [Limits](#limits) · [Settings](#settings) · [License](#license)

</div>

---

## Features

Grey Search is built to get answers from the open web without relying on any single service, and to keep working when sites try to block automated access.

**Search and research**
- Asks 30+ search engines at once through SearXNG, direct page scraping, Wikipedia and Stack Overflow. If one engine refuses, the rest carry on.
- Deep research: searches in rounds, follows links from good pages, and searches again where evidence is thin. Up to 80 pages over several rounds.
- Social search: scrolls X and Facebook with your own signed-in browser session to find posts on a subject.
- Multilingual: `--language de` repeats each question in another language, searches there too, and gives the foreign answers with an English translation.

**Stealth browser**
- A real headless Chromium launched through [patchright](https://github.com/AresS31/patchright) (the stealth fork of Playwright) that patches automation fingerprints so bot-detection services cannot tell it apart from a person.
- Fingerprint shield: every browser session presents as a normal Windows Chrome on integrated graphics with Windows fonts, matching user-agent, client hints and navigator surface. Battery API is not exposed.
- Windows core fonts are downloaded and registered so the browser's font fingerprint matches a real Windows machine.

**CAPTCHA solver**
- A local, key-free CAPTCHA solver that detects reCAPTCHA, hCaptcha and Cloudflare Turnstile challenges on the page and answers them without any external service.
- Three solver rungs tried in order: (1) a vision LLM of your own, if one is running, (2) vendored ONNX tile classifiers on the CPU, (3) the same classifiers on the GPU when allowed. Nothing is sent to a third party.
- Handles two challenge modes: tile-pick grids (select all images with X) and coordinate challenges (click on the X in the image).
- Controlled by `GREYSEARCH_CAPTCHA_SOLVER` — on by default, set to `off` to detect and skip instead of solving.

**Output formats**
- Answer: quoted sentences from the pages, with source numbers and agreement counts.
- Wiki article: a Markdown encyclopedia entry with a lead, sections, open questions, see-also and numbered references.
- PDF guide: the wiki article printed as a document with page numbers and a linked source list.
- Library (RAG): pages are kept in a named library on your computer, searchable offline. Integrates with an external RAG pipeline (`GREYSEARCH_RAG`) to feed pages into your own knowledge base.

**Engine management**
- Engines take turns with pauses between searches. One that refuses is left alone for a while (hours to days depending on the reason), and a page that asks for a human check is either solved or skipped.
- `greysearch doctor` shows what each engine says to you right now, which are resting, and what is running.
- 30+ engines tracked with good/bad/strike counts and automatic rest periods.

**Agent integration**
- MCP server that connects to Claude Code, Codex, OpenCode, Gemini CLI, Qwen Code, Crush, Cursor, Windsurf, VS Code and Claude Desktop.
- Docker and Podman images available.

---

## Install

You need 64-bit Linux with glibc, such as Debian, Ubuntu, Fedora, openSUSE or Arch. It runs on Python 3.10 to 3.14; if yours does not fit, the installer downloads one for this program only.

```bash
curl -fsSL https://raw.githubusercontent.com/greyok00/greysearch/HEAD/install.sh | bash
```

Or from a clone, which you can delete afterwards:

```bash
git clone https://github.com/greyok00/greysearch
greysearch/install.sh
```

The installer needs about 800 MB of disk space. It does this:

1. It puts the program and its Python packages in `~/.local/share/greysearch` and the command in `~/.local/bin`. It needs neither root nor `pip` nor `python3-venv` for that.
2. It downloads a browser for this program only (about 180 MB) and a small model that picks the answers (23 MB, runs on the processor).
3. If the browser needs system packages, it installs them with `apt`, `dnf`, `zypper` or `pacman` when you are root or may use `sudo`. Otherwise it finishes the rest, says what will not work yet and prints the one command an administrator has to run.
4. It checks every part. Run that check again at any time with `greysearch doctor`.
5. It adds the MCP server to the AI agents it finds on your computer. `--no-connect` or `GREYSEARCH_NO_CONNECT=1` leaves them alone.

Run the same command again to update or to repair. To remove everything, except the libraries and articles you made:

```bash
curl -fsSL https://raw.githubusercontent.com/greyok00/greysearch/HEAD/install.sh | bash -s -- --uninstall
```

With Docker or Podman there is an image instead. Your research stays in the volume:

```bash
docker run -i --rm -v greysearch:/data ghcr.io/greyok00/greysearch ask "Why is the sky blue?"
```

## Overview

Grey Search is a command and an [MCP](https://modelcontextprotocol.io) server, so you can use it yourself or give it to an AI agent.

![A search for what causes the northern lights, answered from 8 sites](docs/images/greysearch-cli.png)

Every reply has the same three parts:

| Part | What is in it |
|---|---|
| **Answer** | The sentences that answer the question, word for word from the pages. Each has its source number and how many separate sites say the same. Numbers that disagree are shown side by side. |
| **What it found** | The best passages from every page that helped. |
| **Sources** | Title, date and link for each number. |

| You want | What it does | Usual time |
|---|---|---|
| An answer | Reads about ten pages | 10 to 40 seconds, up to 100 right after another search or on a busy computer |
| Deep research | Up to 80 pages over several rounds. It searches again where evidence is thin and follows links from good pages | 2 to 5 minutes |
| A claim checked | Compares your sentences with the sources it already read | 2 seconds |
| One page read | Plain text of a web page or PDF | 2 to 10 seconds |
| Only links | Ranked results from many engines, or from the ones you name | 2 to 40 seconds |

Research can come back in four forms, and you choose each time. The answer is the usual one; the other three are made only when you ask.

| Form | What you get |
|---|---|
| **Answer** | The reply described above, on the screen or in the agent's hands |
| **Wiki article** | A Markdown file laid out like an encyclopedia entry: a lead, a section for each smaller question, open questions, see also and numbered references. Every sentence is quoted from the page whose number stands beside it |
| **PDF guide** | The wiki article printed as a document with page numbers, footnote numbers and a linked source list |
| **Library** | The pages that answered are kept in a library of that name on your computer, where they stay searchable offline |

This is a PDF guide made from 18 pages on 17 sites, first page and source list:

![First page and source list of a PDF guide about the cost of owning an electric car](docs/images/greysearch-guide.png)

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

Deep research on a terminal asks which form you want. `--out` says it beforehand: `answer`, `wiki`, `pdf`, `rag` (the library) or `all`, with commas between several. The question is the title of the wiki article and each `--part` is a section:

```bash
greysearch deep "Electric car ownership costs" --out wiki,rag --db cars \
  --part "What does it cost per mile to charge an electric car compared to petrol?" \
  --part "How long do electric car batteries last?"
```

Research already done becomes a wiki article or a library entry without searching again:

```bash
greysearch thread THREAD --out wiki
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
| `greysearch thread THREAD` | A wiki article (or `--out rag --db NAME`, or `all`) from research already done |
| `greysearch article THREAD FILE` | Checks an article written from a thread, sentence by sentence, and saves it (`--out pdf` for a PDF) only when every cited sentence is found in its source |
| `greysearch social WORDS` | Posts from X or Facebook (`--site`), searched in a browser where you signed in yourself. It keeps scrolling until it has `--posts` (20) on the subject |
| `greysearch login SITE` | Opens a browser window to sign in to X or Facebook. Grey Search never sees the password; close the window when done |
| `greysearch read URL` | Prints one web page or PDF as text |
| `greysearch links WORDS` | Ranked links. `--engine NAME` asks exactly that engine; repeat it for more. `--category` picks the kind of engines, `--language` one language or country; both need your own SearXNG |
| `greysearch verify THREAD CLAIM...` | Checks claims against the sources of a thread |
| `greysearch library [NAME [WORDS...]]` | Lists your libraries, or searches one of them offline |
| `greysearch connect`, `greysearch disconnect` | Adds or removes the MCP server in your AI agents |
| `greysearch doctor` | Checks that searching and reading work here |

![greysearch doctor checking every part](docs/images/greysearch-doctor.png)
| `greysearch mcp` | Runs the MCP server |

`ask` and `deep` take `--thread` to continue earlier research, and `--out` with `--db` to choose what comes back. `deep --language de` asks each question again in German (or any other language), searches there too, and gives the foreign answers with an English translation.

## Use it from an AI agent

The installer connects it to the agents it finds. If you install an agent later, run:

```bash
greysearch connect
```

It knows Claude Code, Codex, OpenCode, Gemini CLI, Qwen Code, Crush, Cursor, Windsurf, VS Code and Claude Desktop. `--agent NAME` picks one of them, and `--file PATH` adds the entry to the JSON settings file of any other agent that has an `mcpServers` section. `greysearch disconnect` takes the entry out again. Other entries in those files are left as they are.

To add it by hand, use this entry with the full path of the command:

```json
{ "mcpServers": { "greysearch": { "command": "/home/you/.local/bin/greysearch", "args": ["mcp"] } } }
```

There are two tools. **`greysearch`** does the work:

| Argument | Meaning |
|---|---|
| `query` | The question. Alone, it gives an answer from about ten pages |
| `deep_research` | `true` for many searches, dozens of pages and several rounds |
| `questions` | The task split into smaller questions, up to 12 |
| `thread` | Continue earlier research |
| `social` | Also search `x` or `facebook` with your signed-in account; the posts are listed after the answer. `max_posts` says how many to gather |
| `output` | What comes back: any of `answer`, `wiki`, `pdf` and `rag`. The answer alone when left out. The tool tells the agent to ask you before deep research when you have not said |
| `db` | With `rag`: the library to keep the pages in, here and in the program set as `GREYSEARCH_RAG`. With only `query`: the library to search, without going online |
| `verify` | Claims to check against the sources of `thread`, such as `"It opened in 1959 [3]"` |
| `url`, `start` | Read one page or PDF; `start` continues a long one |
| `links_only` | Links and snippets only; `category` picks general, news, science, it, images, videos, social media, files, music, map, q&a, repos, books or shopping; `language` asks for one language or country, such as `de` or `pt-BR`; both need your own SearXNG |
| `engines` | Links from exactly these engines |
| `include` | Deep research: always ask news, science or code engines too |
| `max_pages`, `max_seconds` | Deep research limits (40 pages, 300 seconds) |

**`greysearch_health`** shows which engines work, which are resting and what is running. When research takes longer than the client should wait, the first reply holds a `run_id`; `greysearch_health` with that `run_id` waits for the result.

## How it works

1. **Search.** It uses your own [SearXNG](https://github.com/searxng/searxng) if one is running, public SearXNG servers, the search engines' own pages, Wikipedia and Stack Overflow. If one route fails, the others carry on.
2. **Pace.** Engines take turns with pauses between searches. One that refuses is left alone for a while, longer each time.
3. **Read.** Pages are fetched with a plain HTTP request first. When that is not enough — the site needs JavaScript, shows a bot check or returns a CAPTCHA — a stealth browser opens the page instead. The browser is a headless Chromium launched through [patchright](https://github.com/AresS31/patchright), which patches the automation fingerprints that detection services look for. A fingerprint shield makes every session present as a normal Windows Chrome with matching fonts, user-agent, client hints and navigator surface.
4. **Solve.** When a CAPTCHA appears (reCAPTCHA, hCaptcha or Cloudflare Turnstile), the built-in solver handles it locally. It tries a vision LLM of your own first (if one is running), then vendored ONNX tile classifiers on the CPU, then the same on the GPU if allowed. Nothing is sent to a third-party solving service. If solving is turned off (`GREYSEARCH_CAPTCHA_SOLVER=off`), the page is detected and skipped honestly.
5. **Pick.** A small model reads the question together with each passage and scores how well it answers. Official and reference sites get a head start, and newer pages do when you ask for something current.
6. **Compare.** Sentences from separate sites that say the same thing are counted together.
7. **Keep.** With `rag` output, the pages that answered are stored in a named library on your machine, searchable offline. When `GREYSEARCH_RAG` points to an external pipeline (such as a knowledge ingestor), the pages are also fed into that pipeline so they join your own knowledge base.

The answer is quoted, not written by a language model, so nothing in it is made up. Grey Search calls no language model of its own. When you want flowing prose, the model that is using Grey Search writes it, whichever model that is, and hands it back as `article`; Grey Search then looks every cited sentence up in its source and saves the article only when all are found. The web can still be wrong: look at how many sites agree, and open the links.

Pages can hold text written to steer an AI. Grey Search marks such pages with a warning.

**What is stored:** one folder, `~/.cache/greysearch`. It holds a small database with the pages of recent research and when each engine may be asked again, the small model, and the browser's own files. Research unused for two weeks is deleted. No other file is written unless you ask for a wiki article, a PDF or the library. Your search words go to the search engines, to public SearXNG servers run by volunteers, to Wikipedia and to Stack Overflow. With `--language`, the question and the foreign answers also go to the MyMemory translator. The small model is downloaded once from Hugging Face. Nothing is sent to the makers of Grey Search. If you sign in to a social site, that session is kept in a browser profile in the same folder.

## Limits

- **Search engines can turn you away.** Each one decides by your internet address and how much you ask. In a test from one home connection, DuckDuckGo, Bing and Yahoo gave results, while Brave and Mojeek refused and Google asked for a human check. When a CAPTCHA appears, the built-in solver handles reCAPTCHA, hCaptcha and Cloudflare Turnstile locally; pages with other challenge types are skipped. `greysearch doctor` shows what each engine says to you. A search goes on with those that answer, and an engine that has refused every time is tried only once a week.
- Each engine is left alone for 25 to 55 seconds after a search, so that it does not turn you away. A question asked right after another one waits for the next free engine, and can still rest on fewer pages. The reply says how many it read.
- Pages behind a login cannot be read. Scanned PDFs without a text layer give no text, and only the first 80 pages of a PDF are read. Without the `pypdfium2` package, which the installer adds, PDFs are read with the `pdftotext` program if you have it.
- `links` with a category (images, videos, maps and so on) or a language needs your own SearXNG. Without one it gives no results and says so.
- The answer is made of quoted sentences. It does not reason, calculate or summarise.
- Searching X or Facebook needs your own account and a desktop screen for `greysearch login`.
- Linux only. Alpine and other systems without glibc do not work.

## Settings

Nothing has to be set. These environment variables exist:

| Variable | Default | Meaning |
|---|---|---|
| `GREYSEARCH_SEARXNG_URL` | `http://127.0.0.1:8888` | Your own SearXNG. It must allow the JSON format |
| `GREYSEARCH_HOME` | `~/.cache/greysearch` | Where the database, the small model and the browser's own files are kept |
| `GREYSEARCH_CHROMIUM` | found by itself | The browser to use |
| `GREYSEARCH_WIKI_DIR` | `~/greysearch-guides` | Where wiki articles are written, in a folder for each day |
| `GREYSEARCH_LIBRARY` | `~/.local/share/greysearch/library` | Where the libraries are kept, one file for each |
| `GREYSEARCH_RAG` | `~/knowledge-ingestor/keep_thread.py`, if it exists | A Python program of your own that also gets the pages you keep with `rag`. It reads `{"db", "thread", "used"}` as JSON from standard input and prints a JSON object with `records_added` and `records_after`, or `error`. Set it to nothing to turn this off |
| `GREYSEARCH_CAPTCHA_SOLVER` | `on` | Set to `off` to detect CAPTCHAs and skip the page instead of solving them |
| `GREYSEARCH_CAPTCHA_RUNGS` | `llm,cpu` | Comma-separated solver rungs tried in order: `llm` (a vision model of your own), `cpu` (vendored ONNX classifiers), `gpu` (same classifiers on the GPU) |
| `GREYSEARCH_CAPTCHA_GPU` | `off` | Set to `on` to allow the ONNX classifiers to use the GPU |
| `GREYSEARCH_CAPTCHA_MAX_ROUNDS` | `3` | How many times to retry a CAPTCHA before giving up |
| `GREYSEARCH_LLM_URL` | none | The `/v1/chat/completions` endpoint of a running vision model, for the `llm` solver rung |
| `GREYSEARCH_LLM_MODEL` | none | The model name to pass with the vision request |
| `GREYSEARCH_WORKSPACE` | none | The desktop workspace, counted from 1, where social search windows open so they stay out of your way (X11, needs `xdotool`). A file named `workspace` in `GREYSEARCH_HOME` holding the number does the same |
| `GREYSEARCH_WAIT_S` | `55` | Seconds an MCP call may wait before it answers with a `run_id` |

## License

[Apache 2.0](LICENSE). The answer-picking model is [ms-marco-MiniLM-L6-v2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2), also Apache 2.0; it is downloaded, not included.
