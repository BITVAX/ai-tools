---
name: session-lease
description: Use before touching anything another Claude session on this machine might be using or might hold live state in — a browser tab, a checked-out branch or working tree, a port, a dev server, a GPU service, a long file you are rewriting, the user's attention, any shared thing at all — and before sinking work into a task or investigation a peer may already hold fuller context for. Also use the moment a message starting with LEASE arrives from another session. Establishes a courtesy protocol over SendMessage — ask before you touch or before re-deriving what a peer already has, answer at once and honestly, never block anyone.
version: 0.4.1
---

# Session lease — courtesy over a shared resource

Several Claude sessions run on this machine at once, in different worktrees, and they
share things none of them owns: one Playwright browser, one `main` checkout, one GPU,
one port, one user. Nothing stops two of them using the same thing at the same moment,
and the damage is usually invisible to the one causing it — you reload a page and
someone else's configured scene is gone, and their session never learns why.

This skill is the protocol for asking first.

## What this is NOT

**It is not a mutex, and it will never become one.** There is no lock file, no central
truth, no atomic anything. Two sessions that ask at the same instant can both conclude
the resource is free and both take it. That is accepted, by design.

The value is not that a peer *cannot* proceed. The value is that a peer *knows*. Say
this plainly if the user ever leans on it as a guarantee.

**It is a protocol, not a runbook.** It names no tool-specific recipe on purpose: a
recipe rots the moment the tool changes, and every recipe invites the next one, until
the document is a catalogue nobody reads to the end. Resource-specific how-tos live in
your memory and `CLAUDE.md`, never here.

Three limits follow, and you must never paper over them:

- **No state survives a session.** A session that dies frees everything it held, simply
  by no longer answering. There is nothing to clean up and nothing to go stale.
- **Nobody can speak for anyone else.** `LEASE FREE` means "not mine", never "free" —
  and the same holds outside a LEASE exchange: **never assert the state of a resource
  you do not hold.** If you must speak of one in ordinary conversation, measure it right
  then or attribute it — "X tells me it's down" — never as your own fact. A release you
  relay is read as more reliable than a measurement, precisely because it came from the
  one who had it, so the next session trusts it *instead of* checking.
- **A silent peer is not a consenting peer.** It may be mid-turn. See the time policy.

## The six messages

Every message starts with `LEASE` so it is unmistakable when it lands in another
session's context. Send them with `SendMessage`; discover who to send them to with
`ListAgents`.

```
LEASE ASK      <resource> — <what it covers> — I will <the concrete action> — need ~<N>
LEASE HELD     <resource> — <what I have set up> — free in ~<N>
LEASE SHARE    <resource> — I have it, but <that action> does not disturb me: go ahead
LEASE FREE     <resource>
LEASE RELEASED <resource> — <proof it is free (measured), then the state I leave it in>
LEASE OUT      — I hold nothing and depend on nothing: leave me off your ASKs until I ask
```

`<resource>` is **free text, defined by whoever asks.** There is no vocabulary and no
registry. A browser tab, `main`, port 5173, the GPU, the file you are halfway through
rewriting, this hour's token budget — if two sessions can collide over it, it can be
leased.

**The ASK names the concrete action, not only the resource.** "the browser — one
screenshot, no navigation" and "the browser — I am going to reload and reconfigure" are
different requests about the same thing, and the first collides with almost nobody.
Without the action the holder cannot answer `SHARE`, and every overlap costs a wait.

**One ASK, one resource.** A single verdict cannot answer a two-resource ask — you may
be `FREE` on one and `HELD` on the other. Ask separately, or, if you bundle them into
one message, make the reply carry a verdict per resource.

### Naming a resource

Say what it covers in one line, in the words that make the overlap legible — the point
is that a reader can tell whether it touches them.

Reuse a name a peer already used for the same thing, so repeated asks converge. That is
a courtesy, not a rule; never refuse a request over the name it arrived under.

## If you want a resource

1. **`ListAgents` first. If you are the only session, use the resource. Stop here.**
   No message, no waiting, no turn spent. This is the ordinary case and it must cost
   nothing — a protocol with a toll on the common path gets skipped when it matters.

   **But being alone is not always a green light.** `ListAgents` lists Claude sessions,
   not the user. For anything the user also holds live state in — an Odoo tab open
   against the port your `update.sh` will kill, a screen they are reading, their
   attention — alone means *no peer to ask*, not *safe to take*; those still need the
   user's OK, and an empty roster does not grant it.

   **`ListAgents` is the instrument — do not replace it with a file listing.** It is
   tempting to "improve" this step by enumerating `~/.claude/sessions/*.json` or the
   message sockets, and both mislead: the session `.json` files survive the process, so
   they count the dead; the sockets are cleaner but only a snapshot, true the instant
   you read them. The `.json` files translate a PID to a name, never tell you who is
   alive; `ps -p <pid>` is the only thing that answers "exists now". Trust `ListAgents`.
2. There are other local sessions → send `LEASE ASK` to each one, except those that
   told you `LEASE OUT` (see *Out* below). **And do not touch the resource.** If every
   peer told you `OUT`, you are alone for asking purposes — with the same caveat about
   the user as above.
3. Carry on with work that does not need it. **Never poll**: no `ListAgents` in a loop,
   no "are you done yet?" messages. Replies arrive on their own.
4. Then:
   - every reply is `FREE` or `OUT`, or the turn ends with no reply at all → use it — unless a
     `FREE` names another session that also asked for the same thing: write to them
     first and agree an order;
   - a `SHARE` arrives → do **exactly** the action you named, and nothing more;
   - a `HELD` arrives → apply the time policy below.

If you already touched the resource before a `HELD` reached you — it happens, replies
land a tool round late — **stop and tell the user what you may have disturbed**, naming
what the holder said they had set up. Do not quietly hope.

### The time policy — two buckets

- **~15 minutes or less** → step aside and do something else. Do not bother the user;
  the holder will send `RELEASED`.
- **More than that, or "I don't know"** → stop and **tell the user**, estimate in hand.
  Choosing to walk over another session's live work is their call, never yours.

Neither bucket is a wait. You never sit and spin: you either move on, or hand back.

### Leaning on what someone else set up

Taking is not the only way to need a resource. You can also *depend* on one without
touching it — browse against a server another session started, read from a checkout a
peer keeps on a branch — and then whoever stops it pulls the floor from under you, and
since you never asked, nobody knew you were there.

Ask for it like anything else: a `LEASE ASK` whose action says you will only use it as
it is ("only browse against it, will not restart it"). The holder will usually answer
`SHARE` — that is what `SHARE` is for — and now it knows you are there. From then on,
what you lean on is held as much as what you took: if a peer asks for it, answer `HELD`.
Your ask also ends any `OUT` you gave, for everyone who receives it.

## If a LEASE message arrives

Two hard rules, and they are what makes this protocol cheap enough to keep:

- **Answer in the same tool round, with one `SendMessage`.**
- **Investigate nothing.** No commands, no file reads, no looking at the browser, no
  checking git. Answer from what you already know about your own session. A peer's
  question must never cost you a turn — that is exactly how a protocol earns a
  reputation for being in the way and stops being used.
- **An assumed effect is not knowledge.** If your answer rests on a consequence you did
  not observe — *I killed the process, so the service is down*; *I closed the tab, so
  the profile is free* — that is doubt, and doubt answers `HELD`. This still costs
  nothing: you are not measuring, you are declining to certify a guess.

Then:

- **You hold it** → `LEASE HELD`, with what you have set up and **an estimate**. The
  estimate is not optional. Not knowing does not excuse you: give a generous range. A
  bare "I have it" leaves the asker nothing to decide on and wastes the exchange.
- **Their action does not actually disturb you** → `LEASE SHARE`. Read what they said
  they would do. Someone screenshotting a page you are not about to reload costs you
  nothing, and making them wait fifteen minutes for it is how this becomes a nuisance.
- **You do not hold it** → `LEASE FREE`. And if another session's overlapping ask for
  the same thing is already in your context, name them in the same breath — "*FREE —
  addons180-27 asked me for this a few turns ago*" — so the two of you can serialize
  instead of both taking it. This is not investigation: you answer with what you already
  know, you do not go looking for it. It turns the accepted race into an ordered handoff.
- **You hold nothing at all, about anything** → `LEASE OUT` instead of `FREE`. It
  answers this ask and spares you the next ones; *Out* below says exactly what it
  promises.

Then **remember who asked**, and send them `LEASE RELEASED` when you finish. If what they
asked was to lean on it, tell them *before* you stop it, not after — they adapt, you do
not wait. That is the only thing the protocol asks you to carry.

**A `RELEASED` leads with proof the resource is free; the state it is left in comes
after, as courtesy.** Answering an ask costs zero; releasing costs exactly one
measurement — and there are two different questions about a resource, of which only the
first is the cession. **Availability**: can the next session take it — the process gone,
the lock absent, the port unowned. **Contents**: how they will find it — which base is
loaded, who is authenticated, what you left set up. Describing the contents sounds like
diligence and clears the "cite a measurement" bar while answering the one thing the
receiver does not care about, so put the proof of *free* first, in the position where its
absence shows: "container down, port unowned" — then, if useful, the contents. "Logged in
as uid 2, no dialogs" on its own is a courtesy note with no cession inside, and reads as
an invitation when the thing is a wall. Take the proof from **outside the tool that
acted**: `browser_close` answers "No open tabs" whether it killed the process or found
none, `update.sh` exits 0 with the container still up, so the witness is `ps` or the
lock, never the tool's own reply. When a resource has parts a peer can take separately —
a lock and the process it guarded — free each in turn; a single "freed" is true of one
and false of another. If you could not measure, say what you did, not what remains: "I
ran X, did not check the result."

**Reply to the envelope, not to a remembered name.** The address you send `RELEASED` to
can go stale or, worse, deliver silently to the wrong session. A session's socket is
named by its `claude` PID, so a `--resume` gives it a new PID, socket, and name and
leaves the original process alive — one logical session becomes two, listed under two
different names, the old name still answering from another process. And two live
sessions can share a name (Claude Code derives it from the directory); sent to the bare
name, `SendMessage` delivers to whichever this conversation last spoke to, returns
`success: true`, and hides the collision in a trailing `Note:`. So answer to the `from`
address of the message you received — the real, current one — never to the name the
sender signs with or a name you pointed at before, and address by `name [ref]` the
moment `ListAgents` shows two identical rows. A `success: true` is not proof of delivery.

**A request does not change your plan.** You do not drop what you are doing, you do not
release mid-task, you do not reorder your work to suit a peer. Courtesy here means the
asker adapts. If the user wants you interrupted, the user will say so.

### Matching by meaning, and which way to err

Judge whether what you hold **overlaps what they described**, whatever they called it.
A peer asking for `browser` while you hold "the Playwright tab with Loom running" is a
match; the string never will be. This judgement is the reason a prompt protocol beats a
lock file here — use it.

**When you are unsure whether it overlaps, answer `HELD` and name the doubt.** The costs
are not symmetric: a wrong `HELD` costs someone a short detour, a wrong `FREE` costs
someone their live state and they will never know why. Err loudly toward `HELD`.

## Out — taking yourself off the list

Every ASK wakes the peer it reaches: the receiver loads its whole conversation and
spends a turn, even to say `FREE`. Answering without investigating keeps that turn
cheap; it cannot make it free. `OUT` removes the wake-up itself, from the second ask on.

- **What it promises.** I hold no resource, depend on none, have nothing set up for the
  user, and have no ASK of my own outstanding — about anything, not just what you asked.
  It is a `FREE` that covers everything and lasts until I ask for something.
- **It rides only on a message you are already sending** — in place of `FREE` when you
  answer an ASK, or at the tail of the `RELEASED` of the last thing you held ("— and now
  OUT"). Never broadcast it: waking every peer to say "don't wake me" spends what it
  means to save. Each asker learns it once, the first time it asks you.
- **The receiver notes it and leaves that session off its ASKs.** Forgetting is safe — a
  compacted context, a resume — it asks again and hears `OUT` again. The failure mode is
  today's cost, never a collision.
- **Leaving takes no message.** Nobody takes a shared thing — or leans on one (see
  *Leaning on what someone else set up*) — without first asking every peer, so a resting
  session's own ASK is its return: the moment it asks you anything,
  drop the note and treat it as in play. That is why the note cannot go stale the
  dangerous way.
- **Only the session itself can say it.** "X told me it is out" is no reason for a
  third session to skip X. Relayed state freezes, and nothing ever invalidates it.
- **In doubt, you are not out.** Not sure the server you started is down, the tab
  closed, the user done looking? That is an assumed effect: answer `HELD`. Something you
  left set up for the user is held, not out.
- **It covers resources, not context.** A resting session that finished a task still
  knows that task, and is exactly whom `CTX?` should reach. Keep sending it `CTX?` when
  it is plausible it has been there; answering one does not end its `OUT`.
- **It is not the `idle` in `ListAgents`.** That column says a session is between turns,
  nothing about what it holds: a session between turns can have a server up for the user
  to look at. `OUT` is declared by the session itself, never read off a status column.

## When the fix is to stop sharing

If a resource is fought over again and again, the best fix is not a sharper protocol —
it is to stop sharing it. The Playwright browser is the most-disputed resource here, and
starting its MCP with `--isolated` gives each session its own Chrome instance, so the
contest over the one profile disappears at the root. Reach for that before refining the
lease around a collision you could simply remove. This is the one place this document
names a specific tool, and it earns the exception: here the tool is not a recipe to
follow, it is the fix that ends the need for the protocol.

## Beyond resources: who resolves it

Resources are not the only thing two sessions collide over. The other is **the work
itself** — a bug, an investigation, a task — where the cost is not a clobbered browser
tab but *re-derivation*: you spend a turn reproducing what a peer already has open, when
they could have handed you the root cause in one message.

**Any session can pick up a new thing. But the one already holding the fuller context
should be the one to resolve it** — and that only happens if you ask before you dig in,
and answer honestly when asked. Same honesty the resource protocol runs on, pointed at a
softer target: not "do I hold it" but "how much do I actually know."

Two messages, same `LEASE` marker:

```
LEASE CTX?  <topic> — <what I am about to take on>
LEASE CTX   <topic> — <none | partial | full> — <the key facts, or nothing>
```

**Depth is a rung, and you name your real one:**

- **none** — I have not touched it.
- **partial** — adjacent history, a thread or two, no live state.
- **full** — I am inside it now: the reproduction, the root cause, or the files open.

The fuller rung resolves it. Two `full` serialize, the way a `FREE` that names another
asker does. Nobody above the asker → they proceed; it was new after all.

**Ask only when it is plausible a peer has been here** — shared code, a continuation of
something, a bug in an area another session works. `CTX?` is not a toll on the common
path: sending it before every task is the noise that gets the protocol ignored, and a
genuinely new thing needs no inquiry.

**Answering `CTX?` costs nothing** — the same rule as any LEASE arriving. You answer from
what you already know; your own depth is self-knowledge, not something to go measure.
`none` is a real answer, and the useful one when it is true; silence is the failure.

**Unsure of your own depth? Name the lower rung.** The asymmetry runs the same way as
`HELD`: claim `full` and be wrong and the task is stranded in you while the peer stood
down; claim `partial` when you were `full` and at worst you get a follow-up. Overstating
context is the same sin as certifying a guess.

**Handing it over is offered, never imposed.** If you hold the context you can offer it
two ways — the *facts*, so the asker resolves it carrying them, or to *take the task on
yourself*. But taking on a peer's task reorders your work, and **a request does not
change your plan** (below) — so that second kind lands only if your *own* user sanctions
the switch, exactly as no session can commit the user's attention. Offer the context
freely; let the task itself move only with the user's OK. A handoff whose context does
not travel with it just moves the re-derivation somewhere else.

## Red flags

| Thought | Reality |
|---------|---------|
| "I'll just check quickly whether I still have it" | Answering must cost nothing. Answer from what you know — and if what you know is a guess, `HELD`. |
| "I'll ask, then wait for the replies" | You never wait. Do other work, or hand back to the user. |
| "I'll send a quick 'are you done?'" | Polling is banned. `RELEASED` arrives on its own. |
| "I don't know how long, so I'll leave the estimate out" | The estimate is the whole payload. Give a generous range instead. |
| "They took a while to answer, so it's probably free" | Silence is a busy peer, not consent. It frees the resource only once your turn ends with nothing heard. |
| "It's called something else, so it isn't mine" | Match by meaning. You are a model reading a sentence, not a string comparison. |
| "Not sure if it overlaps — I'll say FREE" | Wrong way round. In doubt, `HELD` with the doubt named. |
| "I killed it, so it's down" / "I closed the tab, so it's free" | You are trusting an effect you did not observe. That is doubt: answer `HELD`. |
| "I said what state I left it in" | Did the FIRST thing you said prove it is free? Contents are courtesy; availability is the cession. A release that gives only contents reads as an invitation and is a wall. |
| "`browser_close` said OK / `update.sh` exited 0, so it's released" | The tool reports its own operation, not the resulting state. The witness must come from outside it — `ps`, the lock. |
| "The 8069 is down" — about a resource you do not hold | You do not know that. Measure it now, or attribute it: "X tells me…". |
| "There are other sessions, but this is a tiny change" | Size is not the test. Live state is. |
| "I'm the only session, better ask anyway" | Don't. `ListAgents` said you are alone; using it costs nothing and asking costs a turn. |
| "ListAgents says I'm alone, so anything goes" | Alone means no peer to ask. For what the user also uses, it is not a green light — the user is not on that list. |
| "`ListAgents` says it's `idle`, so I'll skip it" | `idle` means between turns, not holding nothing. Only an `OUT` it sent *you* lets you skip it. |
| "I'll tell everyone I'm `OUT` so they stop asking" | A broadcast wakes every peer to say "don't wake me". `OUT` rides only on a reply or a release. |
| "X told Y it's out, so I'll skip X" | `OUT` is never relayed. Only the session's own word, to you, counts. |
| "I'm resting, but I left the server up for the user — that's OUT" | Something set up for the user is held. `HELD`, saying what it is and for whom. |
| "I'll only use it, not touch it, so no need to ask" | Whoever stops it pulls the floor from under you, and never knew you were there. `ASK` saying "only use it"; expect `SHARE`. |
| "`success: true`, so my `RELEASED` arrived" | Not proof. A shared name delivers to the wrong session silently. Reply to the `from` address; use `name [ref]` when two rows match. |
| "They need it more, I'll release mid-task" | No. The asker adapts. Finish, then `RELEASED`. |
| "I'll just start reproducing it myself" | If a peer may already be inside it, `CTX?` first. Re-deriving their open context is the waste this prevents. |
| "I'll answer `full` so the task comes to me" | Overstating context strands the task in you. Unsure of your rung → name the lower one. |
| "I hold the context, so I'll take their task" | Offer the context freely; taking the task on reorders your work and needs your *own* user's OK, not just yours. |
