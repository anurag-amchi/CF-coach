# How CF Coach is built

CF Coach reads a Codeforces user's public submission history, estimates their skill on each
topic, and builds a week of practice problems that climbs from easy to hard.

Live: https://cf-coach-three.vercel.app · Overview and setup: [README](README.md)

**Contents**

1. [The main idea](#1-the-main-idea)
2. [The system](#2-the-system)
3. [What happens when you ask for a plan](#3-what-happens-when-you-ask-for-a-plan)
4. [Syncing from Codeforces](#4-syncing-from-codeforces)
5. [Estimating skill](#5-estimating-skill)
6. [Choosing problems](#6-choosing-problems)
7. [The agent](#7-the-agent)
8. [The rules a plan must pass](#8-the-rules-a-plan-must-pass)
9. [Data model](#9-data-model)
10. [Streaming a run to the browser](#10-streaming-a-run-to-the-browser)
11. [Accounts and guests](#11-accounts-and-guests)
12. [Keeping the AI bill bounded](#12-keeping-the-ai-bill-bounded)
13. [Deployment](#13-deployment)
14. [Evals](#14-evals)
15. [Bugs that taught something](#15-bugs-that-taught-something)
16. [Known limits](#16-known-limits)

Comments in the code cite decision numbers such as `#30`. They point to a private design log;
the decisions that matter are explained here.

---

## 1. The main idea

**Code decides, the model explains.**

Language models are good at reading "I'm rusty, give me three easy ones, no geometry" and at
writing a sentence about why a problem is useful. They are bad at arithmetic, at remembering
which problems you have solved, and at following every rule every time.

So the work is split:

| Plain code (deterministic, tested) | The language model |
|---|---|
| Skill per topic | Reads the request into fields |
| Which problems are at your level | Picks between the problems offered |
| Which topics this week needs, at which levels | Writes one sentence of "why" per problem |
| Every number on a plan and a profile | Answers questions about your data |
| Whether a plan is allowed to be saved | |

A test of the split: if the AI is unavailable, the site still makes a plan. It uses the same
topics, levels and rules, with plain role lines ("Warm-up: DP at your level") instead of the
model's sentences ([`agent/code_plan.py`](src/cf_coach/agent/code_plan.py)).

## 2. The system

```mermaid
flowchart LR
    B[Browser]
    subgraph Vercel
        N[Next.js pages]
        P[proxy.ts<br/>forwards /api/*]
    end
    subgraph EC2["One EC2 server, Docker Compose"]
        C[Caddy<br/>HTTPS]
        A[FastAPI<br/>answers requests]
        W[Worker<br/>syncs + agent runs]
        R[(Redis)]
        D[(Postgres)]
    end
    CF[Codeforces API]
    G[Groq<br/>gpt-oss-120b]
    F[Firebase Auth]

    B --> N
    B --> P --> C --> A
    A -- "add a job" --> R -- "take a job" --> W
    A <--> D
    W <--> D
    W -- "run events" --> R -- "SSE" --> A
    W --> CF
    W --> G
    B -- "sign in" --> F
    A -- "verify" --> F
```

| Part | Why it exists |
|---|---|
| **FastAPI** ([`api/`](src/cf_coach/api)) | Short requests only. Anything slow becomes a job. |
| **Worker** ([`worker.py`](src/cf_coach/worker.py)) | Runs syncs and agent runs. Restarting the API doesn't kill a run halfway. |
| **Postgres** | Everything worth keeping: submissions, problems, plans, run logs. |
| **Redis** | Everything cheap to lose: the job queue, live run events, locks, rate limits, guest plans. It has no disk volume on purpose. |
| **Next.js** ([`frontend/`](frontend)) | Pages. It also forwards `/api/*`, so the browser sees one site and cookies just work. |

## 3. What happens when you ask for a plan

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant R as Redis
    participant W as Worker
    participant M as Model

    B->>A: POST /api/runs "3 hard dp problems"
    A->>A: budget left? run already going?
    A->>R: add the job
    A-->>B: 202, run id
    B->>A: GET /api/runs/{id}/events (stays open)
    R->>W: next job
    W->>M: turn the text into fields
    M-->>W: {count: 3, focus_tags: [dp], difficulty: harder}
    W->>W: code loads the tag profile
    loop until saved, or a limit is hit
        W->>M: messages so far + tool list
        M-->>W: tool calls
        W->>W: run the tools
        W->>R: step event
        R-->>B: "Found 6 DP problems"
    end
    W->>W: save_plan checks every rule again, then writes
    W->>R: plan, done
    R-->>B: the plan appears
```

A typical run makes **2 calls in the agent loop** after the request is parsed, uses **about 7k
tokens** and takes **5–10 seconds**.

## 4. Syncing from Codeforces

[`sync/`](src/cf_coach/sync)

**One shared rate limit.** Codeforces allows about one request every two seconds. Several
processes make requests, so the limit can't live in a Python variable: each process would have its
own copy. It is a token bucket in Redis. The "read, refill, take, save" steps run as one Lua
script, because Redis runs a script without interruption. Otherwise two processes could both read
"1 token left" and both take it.

**Incremental.** Submissions arrive newest first. The sync reads pages of 500 until it reaches the
last id it already has. The first sync of 537 submissions took 2 pages; the next one took 1.

**Safe to repeat.** Codeforces' own submission id is the primary key, and writes are
`INSERT ... ON CONFLICT DO UPDATE`. The submissions and the new position are saved in one
transaction, so a crash halfway leaves the old position and the next sync repeats the work.

**Unfinished verdicts.** If a submission is still being judged, the saved position stops just below
it, so the next sync reads it again and picks up the real verdict.

## 5. Estimating skill

[`analytics/elo.py`](src/cf_coach/analytics/elo.py),
[`analytics/attempts.py`](src/cf_coach/analytics/attempts.py)

Codeforces gives one rating for a person. Practice needs one per topic. Each problem is treated as
a match between your skill on a topic and the problem's rating:

```text
P(solve)  = 1 / (1 + 10^((rating - skill) / 400))
skill_new = skill + K * (outcome - P(solve))        K = 32, split between the problem's tags
```

`outcome` is 1.0 for a clean solve, minus 0.1 for each wrong submission, never below 0.5 for a
solve, and 0 for a problem given up on (tried, unsolved, untouched for 10 days).

**Example.** Skill on `dp` is 1415. You solve a 1500-rated problem tagged `dp` and `trees` after
one wrong answer.

```text
P(solve) = 1 / (1 + 10^(85/400)) = 0.38
K        = 32 / 2 tags           = 16
change   = 16 * (0.9 - 0.38)     = +8.3     ->  dp is now 1423
```

Decisions inside this:

- **One attempt per problem, not per submission.** Five wrong answers and then a solve is one hard
  solve, not five losses.
- **Compile errors, skipped and unjudged submissions don't count.** They say nothing about whether
  the idea was right.
- **K is split between tags.** A problem with six tags isn't six times the evidence.
- **Every tag starts at the user's current rating**, so a topic with few attempts stays close to it.
  A topic counts as *measured* only after 5 attempts, or 2% of all problems tried for heavy solvers.

Next to skill, [`signals.py`](src/cf_coach/analytics/signals.py) measures behaviour: how often a
topic is given up, contest problems never solved afterwards, and time per solve in contests.

## 6. Choosing problems

[`analytics/selection.py`](src/cf_coach/analytics/selection.py)

A problem is a candidate if it is unsolved, rated, not from a running contest, not from a special
round (April Fools and similar), has no avoided tag, and is inside the difficulty band. The band is
relative to the topic's skill rounded to 100:

| Difficulty | Band |
|---|---|
| easier | −100 to +100 |
| normal | 0 to +200 |
| harder | +100 to +300 |

Candidates are ranked by weakness (low skill, often given up, other weak tags on the same problem,
newer contests) and returned in **ladder order**: the best at the lowest level, then the best at
the next, and so on. The first N results therefore climb evenly for any N.

If the request names no topic, **code picks the week**: two problems from the weakest measured
topic and one from each of the next ones, each at a fixed level. A topic that can't fill every
level is skipped for the next weakest. Someone with too little history gets topics they have never
tried.

This used to be the model's job. It searched topic by topic, spent 23k tokens, and produced four
problems at the same level. As code, the search costs no model calls and the week always climbs.

## 7. The agent

[`agent/loop.py`](src/cf_coach/agent/loop.py), about 400 lines, no agent framework.

```text
messages = [system prompt, request + fixed constraints]
repeat, at most 10 times:
    reply = model(messages, tools)
    no tool calls?  stop
    run each tool call, append its result
    a plan was saved?  stop; code writes the closing summary
```

It is written by hand because the interesting parts are what happens when things go wrong, and a
framework would hide them.

| Tool | What it does |
|---|---|
| `get_tag_profile` | Skill, attempts and give-up rate per topic |
| `get_upsolve_backlog` | Contest problems tried and never solved |
| `find_problems` | Candidates for a topic, in ladder order |
| `get_progress_since` | Problems solved since a date, and how skills moved |
| `validate_plan` | Every rule the plan breaks |
| `save_plan` | Saves the plan that was just approved |

**Two model calls with different jobs.** Before the loop, one strict-JSON call turns the text into
fields: count, hours, topics, avoided topics, difficulty, plan or question. From then on those are
data that code enforces, not words the model may forget.

**Errors have two destinations.** If the model can fix it (bad arguments, unknown topic, a broken
rule), the error goes back as the tool's result and the loop continues. If it can't (a bug, the
database is down), the run stops. Retrying would only burn tokens.

**The model can't cheat by accident.**

- It names problems by id, and only ids a tool returned *in this run* are accepted. An invented
  problem can't be saved.
- It is never given the user's handle as a parameter, so it can't read or plan for anyone else.
- In a plan it writes words only. Every number on a card is computed by code and printed next to its
  sentence.
- A question gets only the read-only tools. The saving tool isn't in the list at all.

## 8. The rules a plan must pass

`plan_errors()` in [`agent/tools.py`](src/cf_coach/agent/tools.py) is one pure function: the same
plan and data always give the same list of errors.

- every id was returned by a tool in this run, with no duplicates
- not solved already, not from a running contest, not from a special round
- rating inside the difficulty band of the topic it practises
- exactly the number of problems asked for, and no more than the hours allow (60 minutes each)
- no avoided topic; at least one requested topic
- for a week picked by code: the right number per topic, at the right levels
- no two problems with the same reason

`validate_plan` shows the errors to the model. `save_plan` runs the rules **again** and refuses if
any fail, so nothing unchecked reaches the database whatever the model does.

**Running contests** are the one rule that is about fairness, not quality. Recommending a problem
from a live contest could help someone cheat, so it is checked when searching, validating, saving
and swapping.

## 9. Data model

[`db/models.py`](src/cf_coach/db/models.py), migrations in [`migrations/`](migrations)

```mermaid
erDiagram
    users ||--o{ submissions : has
    users ||--o{ tag_skills : has
    users ||--o{ plans : has
    users ||--o{ agent_runs : has
    plans |o--o{ agent_runs : "made by"

    users {
        string handle PK
        int rating
        bigint last_synced_sub_id
    }
    submissions {
        bigint id PK "Codeforces' own id"
        string handle FK
        int contest_id
        string idx
        string verdict
    }
    problems {
        int contest_id PK
        string idx PK
        int rating
        array tags
    }
    tag_skills {
        string handle PK
        string tag PK
        float skill
        int attempts
    }
    plans {
        int id PK
        string handle FK
        jsonb constraints
        jsonb items
        string status
    }
    agent_runs {
        int id PK
        int plan_id FK
        jsonb steps "every message and tool call"
        int input_tokens
        string outcome
    }
    accounts {
        string uid PK "Firebase's id"
        string email
        string handle
    }
```

- **No foreign key from `submissions` to `problems`.** Some submitted problems (gym, a few contests)
  aren't in Codeforces' problem list, and the insert would fail.
- **`users` and `accounts` are separate.** `users` is a synced Codeforces handle, which needs no
  sign-in. `accounts` is a person who signed in.
- **`agent_runs` keeps everything**, including failed runs. It is the debugger, the cost report and
  the source of "How this plan was made".

## 10. Streaming a run to the browser

[`api/run_job.py`](src/cf_coach/api/run_job.py)

The worker writes each step to a **Redis stream**. The API reads that stream and sends it to the
browser as server-sent events (SSE). A stream keeps its entries, so a browser that connects late or
reconnects gets everything from the last event it saw.

SSE rather than WebSockets, because data flows only one way, it is plain HTTP, and browsers
reconnect by themselves.

Every run ends with exactly one closing event, `done` or `error`, even after a crash. The browser is
never left waiting.

## 11. Accounts and guests

[`api/auth.py`](src/cf_coach/api/auth.py), [`api/guest.py`](src/cf_coach/api/guest.py)

**Sign-in.** The browser signs in with Firebase (email or Google) and sends the resulting token to
the API once. The API verifies it and sets a 5-day session cookie that page scripts can't read. This
server never sees a password.

Checking every request with Firebase took 330 ms. Now the signature is checked locally, and the
"was this session revoked?" record is cached in Redis for 60 seconds. That takes 17 ms, and logging
out still ends every session.

**Guests** can make one AI plan a day without an account. They are a random id in a cookie, and their
plan lives in Redis for 24 hours. If they sign in, it moves to their account.

**One plan per day per IP address, not per cookie**, because a new cookie is free. Behind Vercel the
API would see Vercel's address for everyone, so the frontend's proxy sends the visitor's address
along with a shared secret. The API believes the address only if the secret matches.

## 12. Keeping the AI bill bounded

[`api/budget.py`](src/cf_coach/api/budget.py)

The model's free tier allows 200k tokens a day, shared by every visitor.

| Limit | Value | What the user sees |
|---|---|---|
| Whole site | 150k tokens a day | a code-only plan |
| All guests together | 30% of that | "sign in to make one", or a code-only plan |
| One account | 40k tokens a day | a code-only plan |
| One run | 20k tokens, 10 model calls | the run stops |
| At once | 1 run per person | "wait for it to finish" |

"Used today" is a sum over `agent_runs`, so there is no second counter to drift. Runs are checked
**before** they start.

Swap, easier and harder on a saved plan are plain code and cost nothing, which is why they are
buttons and not a chat box.

## 13. Deployment

[`docker-compose.yml`](docker-compose.yml), [`deploy/`](deploy),
[`.github/workflows/ci.yml`](.github/workflows/ci.yml)

- **Backend:** one AWS EC2 `t4g.micro` running the same Compose file used in development.
  [Caddy](deploy/Caddyfile) gets and renews the HTTPS certificate and is the only way in: the API
  publishes no port, because a request that skipped Caddy could fake the visitor's address.
- **Frontend:** Vercel.
- **CI:** every push runs the backend tests, the frontend tests and a Docker build on a clean
  machine, with no secrets.

One server is a single point of failure. For this traffic that is a fair price for something simple,
cheap and understandable. The worker already shares a queue, so more workers can be added without a
code change.

## 14. Evals

[`evals/`](src/cf_coach/evals), reports in [`evals/results/`](evals/results)

Unit tests cover the code. Evals cover the part that isn't deterministic: they send real requests to
the real model and check the saved plan with code.

| Set | Date | Cases | Checks | Rejected calls | Average steps |
|---|---|---|---|---|---|
| 11 requests, one account (baseline) | 26 Oct | 2 of 11 | 79 of 101 | 9 | 5.4 |
| same, rules moved into code | 28 Oct | 11 of 11 | 116 of 116 | 0 | 2.5 |
| same | 7 Dec | 10 of 11 | 115 of 116 | 2 | 2.5 |
| same, after the `save_plan` fix ([section 15](#15-bugs-that-taught-something)) | 18 Dec | 11 of 11 | 116 of 116 | 0 | 2.3 |
| 4 requests on five other accounts | 29 Oct | 15 of 20 | 200 of 205 | 1 | 2.9 |
| same, later version | 5 Dec | 20 of 20 | 205 of 205 | 0 | 2.4 |

Each row is one run and the model varies between runs, so a green row is evidence, not proof. The
baseline has fewer checks because some were added later.

The baseline was measured **before** improving the agent. Most of the gain came from moving rules
out of the prompt and into code, not from better wording.

The second set runs on real accounts, from a first-contest beginner to someone with 5,800
solved problems. It found what one account never would: a beginner whose estimated skill was 407 got
a 400–600 band, where no problems exist.

## 15. Bugs that taught something

**The model shortened its own homework.** Some runs failed on `save_plan` with "failed to parse
arguments as JSON". The raw text showed why: `save_plan` took the same list the model had just sent
to `validate_plan`, and the model sometimes shortened the copy to `{"..."}`. Better wording wouldn't
have fixed it. Now `save_plan` takes no arguments and saves the plan that was approved. *Don't ask a
model to repeat data you already have.*

**The stream that arrived all at once.** Live steps worked on the API but appeared together at the
end in the browser. The frontend's proxy was compressing the response, and the compressor held every
event until the stream closed. The fix was one header: `Cache-Control: no-transform`.

**The limit that limited the wrong person.** After moving behind Vercel, the one-plan-a-day limit
counted Vercel's server as a single visitor. Nothing failed; the number was just wrong. It was found
by checking the counter on the live site after making a plan.

**The wait that always timed out.** The worker waits up to 5 seconds for a job, and the Redis client
also gave up after 5 seconds by default. The two raced, so an idle worker could crash.

## 16. Known limits

- **A linked handle isn't checked to be yours.** Only public Codeforces data is involved, but two
  accounts that link the same handle share its plans. A fix would be the usual check: submit a
  compile error to a given problem.
- **Answers to questions aren't checked by code.** The numbers come from the tools, but the model
  writes the text. Plans are checked; answers are not.
- **Skill estimates start from today's rating**, not the rating at the time, so a long history is
  replayed from a slightly wrong starting point.
- **Asking for problems from a running contest** gives a normal week without saying why.
- **Rejected model calls aren't counted in the budget**, because the provider returns no usage for
  them.
- **At the 800 floor, "easier" has no lower level to go to.**
- **IPv6 visitors are counted per address**, and one home can have many.
- **One server, one model provider.** If the provider is down, plans fall back to code-only and
  questions don't work.
