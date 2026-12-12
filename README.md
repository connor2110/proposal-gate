# proposal-gate

A safety layer that lets an AI agent act on a real system only through
human-approved proposals.

The agent can read what you allow and **propose** changes. A person previews each
proposal against the system **as it is now**, and approves. What runs is exactly
what they approved, or nothing.

```
 agent process                         approval process                 target system
 (model, MCP server)                   (a person, a web page)
 ┌───────────────────┐   queue    ┌──────────────────────────┐ apply ┌──────────────┐
 │ read tools ───────┼── GET ─────┼──────────────────────────┼──────►│              │
 │ propose tools ────┼──► SQLite ─┼─► preview (re-read live) │       │              │
 │                   │  (+ audit) │   confirm(token) ────────┼──────►│              │
 │ no write creds    │            │   holds the only Adapter │       │              │
 └───────────────────┘            └──────────────────────────┘       └──────────────┘
```

## The problem

Giving an agent write access to a real system (a ticket queue, a calendar, a
cloud account, a database, an inventory) is uncomfortable for good reasons:

* **The agent reads text you don't control.** A web page, an email or a ticket
  can carry instructions. Whatever the agent can do, that text can try to make
  it do.
* **Confirmation prompts are not enough.** "The agent asked and I clicked yes"
  approves a description. The thing that actually runs can be different, and the
  world can have moved between the agent looking and you clicking.
* **Tool annotations are hints.** Marking a tool "read-only" or "destructive"
  tells a client how to display it. It enforces nothing.

## Three ideas

1. **Propose only.** The agent's tools can read through an allowlist and can
   *queue* a proposal: an exact list of requests (method, path, body), a
   summary, a reason, and the state the agent saw. Nothing in the agent's
   process can apply a request: it is never given the object that can.

2. **Approval re-checks live state.** Previewing a proposal re-reads the
   relevant state from the target *now*, re-checks every request against the
   policy (the queue row is never trusted), lets each action drop requests that
   no longer make sense, and shows what changed since the agent proposed. By
   default, any change or any dropped request makes the proposal unapprovable:
   the person reasoned about one situation, and a different one is a new
   decision.

3. **The confirmed thing is exactly what runs.** A preview comes with a token:
   an HMAC over the proposal, the requests that would be sent, and the live
   state they would be sent against. Confirming repeats the preview from
   scratch; if the token differs (the state moved, a request would now be
   dropped, the row was edited), **nothing is sent** and the refusal shows the
   difference. Otherwise the proposal is claimed once, atomically, and its
   requests are applied in order, each at most once, each re-checked against
   the policy immediately before it goes, stopping at the first failure.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m examples.inventory.demo                  # the whole story, printed
pytest -q
```

The demo, abridged:

```
3. A person previews #1: nothing has moved, so it can be confirmed.
   confirmed: ok=True; gizmo is now 20
4. A delivery of 6 doohickeys arrives. Then the person previews #2.
   changed since proposal: item:doohickey.quantity: 0 -> 6
   request 2 would not be sent: it has 6 in stock now; only an item with no stock is retired
   confirmable=False: 2 thing(s) changed since this was proposed; 1 request(s) would no longer be sent
5. The person previews #3 and is about to approve when a colleague sets the price to 529.
   confirm refused [stale]: 2 thing(s) changed since your preview; nothing was sent
   changed since the preview: item:widget.price_cents: 499 -> 529
```

The approval page, with three proposals queued (one clean, one whose item was
restocked after it was proposed):

```bash
python -m examples.inventory.approval_server --seed   # http://127.0.0.1:8765
```

The agent side, as an MCP server over stdio for any MCP client:

```bash
python -m examples.inventory.agent_server
```

Both share `./.demo` (or `PG_DEMO_DIR`): the queue and the toy inventory.

## Using it for your own system

**1. Declare a policy.** Every path parameter gets a strict pattern; every read
and every action is listed. Anything not listed is unreachable.

```python
from proposal_gate import Action, Endpoint, Policy

def check_quantity(body, params):
    q = body["quantity"]
    if isinstance(q, bool) or not isinstance(q, int) or not 0 <= q <= 10_000:
        raise ValueError("quantity must be 0..10000")

def still_exists(req, live):
    return None if live.get(f"item:{POLICY.params_of(req)['sku']}") else "the item no longer exists"

POLICY = Policy(
    params={"sku": r"[a-z0-9][a-z0-9-]{0,31}"},
    reads=[Endpoint("/items", frozenset({"below"})), Endpoint("/items/{sku}")],
    actions=[Action("set_quantity", "PUT", "/items/{sku}/quantity", required=frozenset({"quantity"}),
                    check=check_quantity, recheck=still_exists)],
)
```

`check` runs on the body at proposal, preview and send. It is where an endpoint
that does a safe thing or an unsafe one depending on its body is held to the safe
one. `recheck` runs at preview against live state and returns a reason to drop
the request, or `None`.

**2. Write an adapter.** Two methods:

```python
class MyAdapter:
    def snapshot(self, requests):   # the CURRENT state these requests touch, as JSON-able data
        ...                         # raise if it can't be read: never guess
    def apply(self, request):       # perform one request, once
        return ApplyResult(ok=..., detail=...)
```

Keep the snapshot scoped to what the requests touch, and include version
numbers or timestamps if the target has them: anything in it that changes blocks
a confirm, and anything left out cannot be noticed.

**3. Wire the two processes.**

```python
# agent process: reads and proposals only
proposer = Proposer(POLICY, Store("queue.db"), MyStateReader(read_only_client))
reader = GuardedReader(POLICY, transport=my_get)
server = build_server(name="mine", instructions="...", tools=[read(list_items), propose(propose_x)],
                      store=store)          # proposal_gate.mcp_server; needs the [mcp] extra
server.run("stdio")

# approval process: the only place with an Adapter and write credentials
approver = Approver(POLICY, Store("queue.db"), MyAdapter(write_client))
app = create_app(approver, identify=lambda request: your_auth_user(request))  # needs the [web] extra
```

Or drive the protocol directly: `approver.preview(id)`, `approver.confirm(id, token)`,
`approver.reject(id)`, `approver.preview_all()`, `approver.confirm_many(...)`.

## Running the agent with nothing to lose

The agent and the MCP server it starts should get an environment built from an
explicit list, never a copy of yours with a few names removed:

```python
from proposal_gate.sandbox import minimal_env
subprocess.run([sys.executable, "-m", "my_agent", "--", question],
               env=minimal_env({"MODEL_API_KEY": key, "QUEUE_PATH": "queue.db"}))
```

`minimal_env` copies only what an interpreter needs to start on the platform,
plus what you pass. Give the agent process read-only access to the target (a
read-only token, a read replica, a GET-only client) and no write credential at
all. Pass a user's question as one argv element, never through a shell. Run the
agent as a short-lived process per task so a leak or a crash dies with it.

## Threat model

**Designed to hold when:** the model is confused or manipulated by what it
reads; a tool builds the wrong path or body; the queue row is edited between
proposal and approval; the target changes between proposal and preview, or
between preview and confirm; two approvals race on one proposal; a request
times out (recorded as "outcome unknown", never retried).

**Not designed to hold against:**

* **Anyone who can call the approval API.** The token binds a confirm to a
  preview; it does not say who is confirming. Bind to loopback, put it behind
  real authentication, and pass `identify` so the audit log names the person.
  The built-in `X-Proposal-Gate` header and Origin check stop other web pages
  from posting to it, not other programs on the machine.
* **Anyone who can write the queue file or run the approval process.** The
  audit table rejects UPDATE and DELETE through triggers; that stops bugs and
  casual edits, not someone who can replace the file.
* **A person who approves without reading.** The preview shows the exact
  requests and every change; it cannot make anyone look.
* **The last few milliseconds.** Confirm re-reads state immediately before
  claiming and applying, but the target can still change between that read and
  the write. Where the target supports it, make writes conditional (a version
  number or `If-Match` in the body, checked by the target) and put that version
  in the snapshot.
* **Reads.** The read allowlist limits *where* the agent can look, not what it
  learns there or where it might try to send it. Scope reads to what the task
  needs.
* **Bad policies.** An action whose `check` is too loose is an open door. Prefer
  narrow actions ("cancel this one booking") over general ones ("PATCH any
  record").

## Layout

| Path | What |
|---|---|
| `proposal_gate/policy.py` | `Policy`, `Endpoint`, `Action`: the allowlist, parameter patterns, body checks |
| `proposal_gate/model.py` | `Request`, `Proposal`, `diff_state` |
| `proposal_gate/adapter.py` | `StateReader`, `Adapter`, `ApplyResult`: the target interface |
| `proposal_gate/store.py` | SQLite queue, issued previews, append-only audit log |
| `proposal_gate/propose.py` | `Proposer`: the agent's side |
| `proposal_gate/approval.py` | `Approver`: preview, confirm, reject, batch |
| `proposal_gate/reader.py` | `GuardedReader`: reads checked before every call |
| `proposal_gate/mcp_server.py` | MCP server template (read and propose tools only) |
| `proposal_gate/sandbox.py` | `minimal_env` for the agent process |
| `proposal_gate/web/` | FastAPI approval API and page |
| `examples/inventory/` | the worked example |
| `scripts/check_public.py` | refuses commits holding emails, private IPs or listed words |

The core has no dependencies beyond the standard library. FastAPI (`[web]`) and
the MCP SDK (`[mcp]`) are optional.

## Licence

MIT. See [LICENSE](LICENSE).
