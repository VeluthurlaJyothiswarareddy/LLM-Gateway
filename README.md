# LLM Gateway POC

Three applications share one LLM gateway. The gateway controls which model each
application uses, how much it can spend, how fast it can send requests, and what
happens when a model fails.

The gateway is [LiteLLM](https://docs.litellm.ai/), an open-source product. This
repository contains its configuration, plus a small web app that uses it.

- [Architecture](#architecture)
- [Request flow](#request-flow)
- [Concepts](#concepts)
- [Run it](#run-it)
- [Change the policies](#change-the-policies)
- [Test it](#test-it)
- [API](#api)
- [Known limitations](#known-limitations)

## Architecture

```mermaid
flowchart TB
    user["Browser<br/>chat page"]

    subgraph host["Your machine"]
        app["FastAPI app, port 8000<br/>picks the application's key and route"]
        subgraph docker["Docker"]
            gateway["LiteLLM gateway, port 4000<br/>access, budgets, rate limits,<br/>routing, fallback, cost"]
            db[("Postgres<br/>keys, limits, spend")]
        end
    end

    subgraph azure["Azure OpenAI"]
        primary["Primary deployment"]
        backup["Backup deployment"]
    end

    user -->|"question + application name"| app
    app -->|"application's gateway key + route"| gateway
    gateway <--> db
    gateway -->|"Azure key"| primary
    gateway -.->|"only if the primary fails"| backup
```

| Part | Responsibility | Ready-made or custom |
| --- | --- | --- |
| Chat page | Asks questions, shows answers, cost and errors | Custom: `app/static/index.html` |
| FastAPI app | Validates input, uses the right key, translates errors | Custom: `app/main.py`, `app/config.py` |
| LiteLLM | Enforces every policy and calls the model | Ready-made, configured by `gateway/litellm.yaml` |
| Postgres | Stores the gateway's keys, limits and spend | Ready-made |
| Setup script | Starts the gateway and registers keys and limits. Not involved in requests | Custom: `scripts/setup_gateway.py` |

The Azure key is only given to the gateway. The app calls it with limited keys that
work nowhere else.

## Request flow

```mermaid
sequenceDiagram
    actor User
    participant App as FastAPI app
    participant GW as LiteLLM gateway
    participant DB as Postgres
    participant AI as Azure OpenAI

    User->>App: application + message
    App->>App: Validate input (422 if invalid)
    App->>GW: message, with the application's key and route
    GW->>DB: Look up the key, its limits and its spend
    Note over GW: The gateway can cache this lookup

    alt Key may not use this route
        GW-->>App: 403
        App-->>User: 502
    else Budget used up
        GW-->>App: 422 budget_exceeded
        App-->>User: 402
    else Too many requests
        GW-->>App: 429 + Retry-After
        App-->>User: 429 + Retry-After
    else Allowed
        GW->>AI: Call the primary deployment
        opt The primary fails
            GW->>AI: Retry once, then call the backup
        end
        AI-->>GW: Answer + token counts
        GW->>DB: Record the cost against the key
        GW-->>App: Answer + model, cost, fallback used
        App-->>User: 200 + answer
    end
```

Requests are refused before the model is called, so a blocked request costs nothing.

## Concepts

| Concept | What it does | Problem it solves |
| --- | --- | --- |
| **Virtual key** | Identifies one application to the gateway | Applications never hold the Azure key, and can be told apart |
| **Route** | A name, such as `code-assistant`, that maps to a real model | The model can change without changing the application |
| **Model access** | Lists the routes a key may use | An application cannot pick a more expensive model |
| **Budget** | Caps a key's spend per day | Prevents runaway cost |
| **Rate limit** | Caps a key's requests per minute | One application cannot flood the model |
| **Team** | Groups all the keys under one shared rate limit | Limits total traffic |
| **Retry** | Tries the same model once more | Hides brief errors |
| **Fallback** | Switches to the backup model | Keeps answering when a model is down |
| **Cost tracking** | Turns token counts into dollars per key | Shows who spent what, and makes budgets possible |

How they connect:

```mermaid
flowchart LR
    team["Team<br/>100 requests/min"] --> key["Virtual key<br/>one per application"]
    key --> budget["Daily budget"]
    key --> rate["Rate limit<br/>10 requests/min"]
    key --> access["Model access"]
    access --> route["Route"]
    route --> primary["Primary model"]
    primary -.->|fallback| backup["Backup model"]
    primary --> cost["Cost tracking"]
    backup --> cost
    cost -->|"adds to spend"| budget
```

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/) and an Azure OpenAI chat deployment.

1. Create your settings, then fill in the three `AZURE_OPENAI_*` values in `.env`:

   ```bash
   cp .env.example .env
   ```

2. Install the dependencies:

   ```bash
   uv sync
   ```

3. Start the gateway. This also generates its keys in `.env` and applies the limits:

   ```bash
   uv run python scripts/setup_gateway.py
   ```

4. Start the app, then open http://localhost:8000:

   ```bash
   uv run uvicorn app.main:app --reload
   ```

**Dashboard:** http://localhost:4000/ui shows keys, spend and logs. The user is `admin`;
the password is the value of `LITELLM_MASTER_KEY` in `.env`.

**Stop the gateway:** `docker compose stop`. Its data is kept. Run step 3 again to
start it, including after a reboot.

## Change the policies

| Application | Daily budget | Rate limit |
| --- | --- | --- |
| customer-support | $10 | 10 requests/min |
| document-summarizer | $20 | 10 requests/min |
| code-assistant | $30 | 10 requests/min |
| All together | none | 100 requests/min |

| To change | Edit | Then run |
| --- | --- | --- |
| Budgets and rate limits | Top of `scripts/setup_gateway.py` | `uv run python scripts/setup_gateway.py` |
| An application's model | `*_AZURE_DEPLOYMENT` in `.env` | `uv run python scripts/setup_gateway.py` |
| The backup model | `AZURE_BACKUP_*` in `.env` | `uv run python scripts/setup_gateway.py` |
| Routes, retries, fallback order | `gateway/litellm.yaml` | `docker compose restart litellm` |

## Test it

```bash
uv run pytest                            # simulated gateway, free
uv run python scripts/check_gateway.py   # real requests, well under one US cent
```

The second command checks each policy using temporary keys with tiny limits, so the
applications' own budgets are not used.

## API

```bash
curl localhost:8000/api/chat -H 'content-type: application/json' \
  -d '{"application": "customer-support", "message": "Explain Kubernetes"}'
```

```json
{
  "application": "customer-support",
  "route": "customer-support",
  "answer": "Kubernetes is ...",
  "input_tokens": 8,
  "output_tokens": 18,
  "model": "azure/gpt-5-mini",
  "cost_usd": 0.000038,
  "fallback_used": false
}
```

| Status | Meaning |
| --- | --- |
| 200 | Answered by the primary or backup model |
| 402 | The application's daily budget is used up |
| 422 | Unknown application, or empty or too long message |
| 429 | Rate limit reached. `Retry-After` gives the wait in seconds |
| 502 | The gateway is unreachable, refused the key, or every model failed. See the app's log |
| 504 | The gateway took too long |

## Known limitations

- **No login.** The app trusts the `application` value it is sent, so any caller can
  claim to be any application. Both ports are only open to this machine; keep it so.
- **The backup is not independent by default.** Until `AZURE_BACKUP_*` is set, it is
  the same deployment as the primary.
- **Budgets can be slightly exceeded.** Cost is known only after an answer, so the
  request that crosses the limit still succeeds.
- **No memory.** Each question is answered on its own.
- **Personal data is not removed** from messages before they reach Azure.
