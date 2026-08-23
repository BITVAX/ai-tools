---
name: session-lease
description: Use before touching anything another Claude session on this machine might be using or might hold live state in — a browser tab, a checked-out branch or working tree, a port, a dev server, a GPU service, a long file you are rewriting, the user's attention, any shared thing at all. Also use the moment a message starting with LEASE arrives from another session. Establishes a courtesy protocol over SendMessage — ask before you touch, always answer at once with a time estimate, never block anyone.
version: 0.1.0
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

Three limits follow, and you must never paper over them:

- **No state survives a session.** A session that dies frees everything it held, simply
  by no longer answering. There is nothing to clean up and nothing to go stale.
- **Nobody can speak for anyone else.** `LEASE FREE` means "not mine", never "free".
- **A silent peer is not a consenting peer.** It may be mid-turn. See the time policy.

## The five messages

Every message starts with `LEASE` so it is unmistakable when it lands in another
session's context. Send them with `SendMessage`; discover who to send them to with
`ListAgents`.

```
LEASE ASK      <resource> — <what it covers> — I will <the concrete action> — need ~<N>
LEASE HELD     <resource> — <what I have set up> — free in ~<N>
LEASE SHARE    <resource> — I have it, but <that action> does not disturb me: go ahead
LEASE FREE     <resource>
LEASE RELEASED <resource> — <the state I leave it in>
```

`<resource>` is **free text, defined by whoever asks.** There is no vocabulary and no
registry. A browser tab, `main`, port 5173, the GPU, the file you are halfway through
rewriting, this hour's token budget — if two sessions can collide over it, it can be
leased.

**The ASK names the concrete action, not only the resource.** "the browser — one
screenshot, no navigation" and "the browser — I am going to reload and reconfigure" are
different requests about the same thing, and the first collides with almost nobody.
Without the action the holder cannot answer `SHARE`, and every overlap costs a wait.

### Naming a resource

Say what it covers in one line, in the words that make the overlap legible — the point
is that a reader can tell whether it touches them.

Reuse a name a peer already used for the same thing, so repeated asks converge. That is
a courtesy, not a rule; never refuse a request over the name it arrived under.

## If you want a resource

1. **`ListAgents` first. If you are the only session, use the resource. Stop here.**
   No message, no waiting, no turn spent. This is the ordinary case and it must cost
   nothing — a protocol with a toll on the common path gets skipped when it matters.
2. There are other local sessions → send `LEASE ASK` to each one. **And do not touch
   the resource.**
3. Carry on with work that does not need it. **Never poll**: no `ListAgents` in a loop,
   no "are you done yet?" messages. Replies arrive on their own.
4. Then:
   - every reply is `FREE`, or the turn ends with no reply at all → use it;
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

## If a LEASE message arrives

Two hard rules, and they are what makes this protocol cheap enough to keep:

- **Answer in the same tool round, with one `SendMessage`.**
- **Investigate nothing.** No commands, no file reads, no looking at the browser, no
  checking git. Answer from what you already know about your own session. A peer's
  question must never cost you a turn — that is exactly how a protocol earns a
  reputation for being in the way and stops being used.

Then:

- **You hold it** → `LEASE HELD`, with what you have set up and **an estimate**. The
  estimate is not optional. Not knowing does not excuse you: give a generous range. A
  bare "I have it" leaves the asker nothing to decide on and wastes the exchange.
- **Their action does not actually disturb you** → `LEASE SHARE`. Read what they said
  they would do. Someone screenshotting a page you are not about to reload costs you
  nothing, and making them wait fifteen minutes for it is how this becomes a nuisance.
- **You do not hold it** → `LEASE FREE`.

Then **remember who asked**, and send them `LEASE RELEASED` when you finish. That is the
only thing the protocol asks you to carry.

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

## Red flags

| Thought | Reality |
|---------|---------|
| "I'll just check quickly whether I still have it" | Answering must cost nothing. Answer from what you know, or say `FREE`. |
| "I'll ask, then wait for the replies" | You never wait. Do other work, or hand back to the user. |
| "I'll send a quick 'are you done?'" | Polling is banned. `RELEASED` arrives on its own. |
| "I don't know how long, so I'll leave the estimate out" | The estimate is the whole payload. Give a generous range instead. |
| "They took a while to answer, so it's probably free" | Silence is a busy peer, not consent. It frees the resource only once your turn ends with nothing heard. |
| "It's called something else, so it isn't mine" | Match by meaning. You are a model reading a sentence, not a string comparison. |
| "Not sure if it overlaps — I'll say FREE" | Wrong way round. In doubt, `HELD` with the doubt named. |
| "There are other sessions, but this is a tiny change" | Size is not the test. Live state is. |
| "I'm the only session, better ask anyway" | Don't. `ListAgents` said you are alone; using it costs nothing and asking costs a turn. |
| "They need it more, I'll release mid-task" | No. The asker adapts. Finish, then `RELEASED`. |
