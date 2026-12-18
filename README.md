# CF Coach

**An AI coach for Codeforces: it finds your weak topics and builds a week of practice problems
that climbs from easy to hard.**

[**Try it live**](https://cf-coach-three.vercel.app) (no account needed) ·
[**How it's built**](ARCHITECTURE.md) ·
[Demo video](assets/demo.mp4)

[![CI](https://github.com/anurag-amchi/CF-coach/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/anurag-amchi/CF-coach/actions/workflows/ci.yml)

![Asking for a week with 4 hours and no geometry: the coach's steps appear live, then four problems from 1400 to 1600](assets/demo.gif)

*Recorded on the live site. Geometry is this user's weakest topic, but the request says "no
geometry", so it isn't in the plan.*

## What it does

1. **Reads your history.** Type any Codeforces username. It syncs every submission through the
   public API.
2. **Estimates your skill on each topic.** An Elo-style model treats each problem as a match between
   you and its rating, so "dp 1415, geometry 1392" instead of one number for everything.
3. **Plans your week.** Ask in plain words: *"I have 4 hours this week. No geometry please."* An AI
   agent picks the problems and says what each one is for. You watch each step as it happens.
4. **Lets you adjust it.** Swap a problem, or make it easier or harder, with one click and no AI
   cost. With an account you can also change the plan in words and ask about your data.

## It isn't a wrapper around a model

The model never decides whether a plan is good. **Code decides, the model explains.**

- Skill estimates, weak-topic detection, difficulty bands and problem ranking are plain, tested code.
- A plan is saved only if it passes every rule: unsolved, right difficulty, right count, no avoided
  topics, nothing from a contest that is running now.
- The model can only use problem ids a tool gave it, so it can't invent a problem.
- Every number on a plan is computed by code. The model writes one sentence per problem, in words.
- If the AI is unavailable, the site still makes a plan by the same rules.

The agent loop is about 400 lines of hand-written Python, with no agent framework.

## Does it work?

Fixed requests are sent to the real model, and code checks the saved plans.

| | Cases fully passed | Checks passed | Rejected tool calls |
|---|---|---|---|
| Before improving the agent (26 Oct) | 2 of 11 | 79 of 101 | 9 |
| Now (18 Dec) | **11 of 11** | **116 of 116** | 0 |
| Five other accounts, beginner to 5,800 solves (5 Dec) | **20 of 20** | **205 of 205** | 0 |

Models vary from run to run, so these are single runs, not guarantees.

The biggest gains came from moving rules out of the prompt and into code.
[More on the evals](ARCHITECTURE.md#14-evals) · [raw reports](evals/results)

## Stack

| | |
|---|---|
| Backend | Python 3.14, FastAPI, SQLAlchemy, Alembic |
| Data | PostgreSQL; Redis for the job queue, live events, locks and rate limits |
| AI | `gpt-oss-120b` on Groq, tool calling |
| Frontend | Next.js, TypeScript, Tailwind, Recharts |
| Sign-in | Firebase Authentication |
| Hosting | AWS EC2 (Docker Compose, Caddy) and Vercel |
| CI | GitHub Actions: backend tests, frontend tests, Docker build |

## Run it yourself

You need [uv](https://docs.astral.sh/uv/), Docker, and a free [Groq API key](https://console.groq.com/keys).

```bash
git clone https://github.com/anurag-amchi/CF-coach.git
cd CF-coach
cp .env.example .env                    # then put your key in GROQ_API_KEY
docker compose up -d                    # Postgres and Redis
uv sync
uv run python -m alembic upgrade head   # create the tables
```

**In the terminal** (the first run also downloads the list of ~11,500 problems, about a minute):

```bash
uv run python -m cf_coach plan <codeforces handle> "3 dp problems, I'm rusty"
```

Add `-v` to see every tool call. `--hours`, `--avoid` and `--difficulty` set limits the model can't
override.

**The website** also needs your own [Firebase](https://firebase.google.com) project, for sign-in:
put the path of its service-account key in `GOOGLE_APPLICATION_CREDENTIALS` in `.env`, and the four
`NEXT_PUBLIC_FIREBASE_*` values ([listed here](frontend/src/lib/firebase.ts)) in
`frontend/.env.local`. Then, in three terminals:

```bash
uv run python -m cf_coach.api.app       # the API, on http://127.0.0.1:8000/docs
uv run python -m cf_coach.worker        # runs syncs and agent runs
cd frontend && npm ci && npm run dev    # the site, on http://localhost:3000
```

On its first start the worker also makes two sample plans, about 15k tokens. Set
`SHOWCASE_HANDLES=` in `.env` to skip them.

**Tests** need no database, network or keys:

```bash
uv run python -m pytest
cd frontend && npm test
```

**Evals** call the real model (about 75k tokens for all 11 cases):

```bash
uv run python -m cf_coach.evals.run <codeforces handle>
uv run python -m cf_coach.evals.tool_use <codeforces handle>   # ~110k tokens, 20 cases
uv run python -m cf_coach.evals.backtest                       # no model, 0 tokens
```

## Use it from an MCP client

The same tools are available to any MCP client (Claude Desktop, Claude Code, an IDE) through
a local stdio server. The client's model does the planning, and this project's code still checks
every rule: problems only from what a tool returned, no running contests, the difficulty band,
the week's rules, and nothing saved that `validate_plan` didn't approve.

```json
{
  "mcpServers": {
    "cf-coach": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/cf-coach", "python", "-m", "cf_coach.mcp_server"]
    }
  }
}
```

It needs the same `.env` and the local Postgres + Redis as the CLI. Tools: `start_plan`
(syncs the handle and fixes the plan's limits), `get_tag_profile`, `get_upsolve_backlog`,
`find_problems`, `get_progress_since`, `validate_plan`, `save_plan`; each takes a `handle`.

## Where things are

```text
src/cf_coach/
  sync/        Codeforces API client, shared rate limiter, incremental sync
  analytics/   skill per topic, behaviour signals, problem selection
  agent/       request parser, tools, plan rules, the agent loop
  api/         routes, guests, accounts, live run events, budgets
  evals/       cases, checks, runners
  worker.py    the job queue's consumer
  mcp_server.py  the tools as an MCP server
frontend/      the website
migrations/    database migrations
deploy/        server setup and Caddy config
```

## Licence

[MIT](LICENSE). Not affiliated with Codeforces.
