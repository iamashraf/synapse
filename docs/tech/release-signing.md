# Release signing and the kill switch

Mode: explanation. Studio never lets call-state read its database. It publishes a signed, read-only bundle of every live block, and call-state trusts only what verifies. This page explains how a version goes from "activate" to a bundle on disk, and how the kill switch survives a broken bundle.

For the version lifecycle (four states, three moves) see [version-lifecycle](../diagrams/version-lifecycle.html). For the call that reads the bundle see [ref-call-path.md](../ref-call-path.md).

## From activate to a signed bundle

An operation that changes what is live bumps a counter, `desired_seq` (`synapse/studio/ops.py:907` for activate, `:1112` for the kill switch). A `Publisher` then writes a bundle for that number. It runs after every committed operation and every 5 seconds (`synapse/studio/service.py:157`, `:164`), so a failed write is retried.

```mermaid
sequenceDiagram
    participant Op as Studio ops
    participant Pub as Publisher
    participant B as bundle.py
    participant Disk as Bundle folder
    participant CS as Call-state
    Op->>Op: gate, hash, test pointer, locks checked
    Op->>Op: meta_incr desired_seq
    Pub->>B: reconcile
    B->>B: publisher lock, one snapshot
    B->>Disk: write KILL first, then bundle files
    B->>Disk: fsync, rename, swap CURRENT
    CS->>Disk: stat CURRENT and KILL every 1 s
    CS->>B: read_bundle, verify MAC and hashes
    CS->>CS: adopt bundle or refuse with a code
```

Look for: KILL is written before the bundle, and call-state only reads after a stat shows a change.

## Gates before a version goes live

`activate` calls `_checks` (`synapse/studio/ops.py:912`). The order matters, because the first failure raises `Refused` with a short code.

| Check | Code | Where |
|---|---|---|
| Body still hashes to its recorded sha | `hash` | `ops.py:251` `_intact` |
| A gate ran and passed, for this sha, on this image | `gate_missing`, `gate_failed`, `gate_stale` | `ops.py:255` `_gate` |
| The version is the one in test | `not_in_test` | `ops.py:918` |
| For an agent, the actor saw the shared impact | `shared_impact_unseen` | `ops.py:920` |
| The body still validates against today's active set | `revalidate` | `ops.py:922` |
| Every lock still names the active version and sha | `lock_stale`, `lock_unresolved` | `ops.py:1011` `_locks_current` |

`gate_stale` also fires when the catalogue, guard floor or knowledge packs hash changed since the gate ran (`ops.py:262`). No second approver is needed. The actor holds the permission and a fresh step-up (`ops.py:913`).

## What the bundle holds

The bundle is a folder `bundle-<seq>` with one JSON file per block, flow and lock set, `bindings.json`, and a `manifest.json` (`synapse/studio/bundle.py:312`). The manifest lists the sha256 of each file, the active versions, the disabled ones, staged test and canary agents, and the kill flag. A flow that an active line still locks keeps its retired blocks in the bundle (`bundle.py:236`).

The manifest carries an HMAC-SHA256 over its canonical JSON without the `mac` field (`bundle.py:143`). The key id (`kid`) names which key signed it. Keys are 32-byte files `k0001.key`, `k0002.key` in a folder with owner-only modes (`synapse/audit/keys.py:7`, `:26`). The bundle ring is separate from the audit ring, and both studio and call-state refuse to start if they are the same folder (`synapse/studio/service.py:209`, `synapse/callstate/studiosnap.py:134`).

Rotation adds a key. `stack.sh rotate-bundle-key` creates the next `kNNNN.key` (`scripts/stack.sh:869`). Studio signs with the newest key from its next publish, and call-state re-reads the ring at each bundle change. A bundle signed by an older key or another image's hashes counts as stale, and the publisher republishes (`service.py:178`).

## The swap is atomic

The publisher writes into `.tmp-bundle-*`, fsyncs every file and folder, renames it to `bundle-<seq>`, then replaces the `CURRENT` pointer file (`bundle.py:331`, `:357`). `CURRENT` holds the bundle name and a generation that only grows (`bundle.py:44`, `:356`). One publisher at a time holds a `flock` on `.lock` (`bundle.py:281`). Five bundles are kept (`bundle.py:42`, `:366`).

A reader that loses the race with retention re-reads `CURRENT`, up to four tries (`bundle.py:51`, `:421`). Before it swaps, the publisher also runs the reader's own checks on its output, so a bundle the reader would refuse never replaces `CURRENT` (`bundle.py:334`).

## What call-state checks on read

`read_bundle` verifies in this order and raises `BundleError(code)` at the first bundle-wide failure (`bundle.py:414`, `:441`, `:488`).

```mermaid
flowchart TD
    A[read CURRENT] -->|missing or bad format| E1[current_missing]
    A --> B{generation below last seen}
    B -->|yes| E2[pointer_stale]
    B -->|no| C{manifest MAC and schema ok}
    C -->|no| E3[manifest_mac]
    C --> D{name matches manifest seq}
    D -->|no| E4[pointer_inconsistent]
    D --> F{extra file on disk}
    F -->|yes| E5[extra_file]
    F --> G{file hash matches}
    G -->|no| E6[file_hash]
    G --> H{image hashes match}
    H -->|no| E7[stale_image]
    H --> I[build active set, drop bad parts]
```

Look for: a bundle-wide failure refuses everything. A single bad block, flow or line is dropped with a reason and the rest still serves (`bundle.py:3`, `:592`). The dropped reasons are `body_invalid`, `lock_unresolved`, `flow_dropped` and `number_clash` (`bundle.py:526`, `:625`, `:651`, `:654`).

Call-state refuses a bundle whose catalogue, floor or packs hash differs from its own image (`synapse/callstate/studiosnap.py:34` `EXPECT`, `bundle.py:497`). On a refusal it logs once per change and keeps what it had (`studiosnap.py:195`).

## The kill switch is separate from the bundle

`kill_switch(on)` stores the flag and bumps `desired_seq` (`ops.py:1106`). The publisher writes a small `KILL` record first, before any bundle (`bundle.py:311`). The record has its own MAC, over a prefix `synapse.studio.kill.v1` plus `kill`, `seq` and `kid` (`bundle.py:50`, `:147`). Any key in the ring may verify it, because the `kid` is not trusted (`bundle.py:159`).

`read_kill` is independent of `CURRENT`, manifests and bodies (`bundle.py:164`). Call-state reads it first, so a broken bundle cannot hide a kill (`bundle.py:420`). A `BundleError` carries `kill` when the verified manifest or the `KILL` record says so (`bundle.py:67`). Under kill, call-state serves no studio line and pins no agent (`studiosnap.py:210`, `:256`, `:289`).

```mermaid
stateDiagram-v2
    [*] --> Unseen
    Unseen --> Off: verified record, kill false
    Unseen --> On: verified record, kill true
    Off --> On: record seq not lower, kill true
    On --> On: record missing, unverified or seq lower than watermark
    On --> Off: verified record, newer seq, kill false
    Off --> Off: record missing or lower seq (no answer, or kill if kill was ever seen)
```

Look for: once a verified `kill=on` was seen, a missing, forged or replayed record reads as kill (`bundle.py:171`, `:172`, `:174`). A same-seq record that flips the value also reads as kill (`bundle.py:173`).

Rules that must hold (not model checked):

- A record with a lower `seq` than the watermark never turns kill off.
- After a verified `kill=on`, only a verified record with a higher `seq` and `kill=false` turns it off.
- `KILL` is written before the bundle in the same publish, so a failed bundle build keeps a kill (`bundle.py:311`).
- One `seq` names one kill value (`bundle.py:388`).
- The watermark lives in the reader's memory. A restarted reader starts at zero and cannot replay-check an old record until it has seen a newer one (`bundle.py:72`). `scripts/studio_reset.sh` relies on this: it restarts call-state last so a fresh bundle at seq 0 is accepted (`scripts/studio_reset.sh:11`).

## Not covered

- Audit chain rows for studio operations: see `synapse/audit/chain.py` and `synapse/audit/verify.py`. Not traced here.
- Which console control calls the kill route: `synapse/studio/api/lifecycle.py:526` is the only caller seen. Its permission check is not read.
- Disk loss of the bundle folder. The publisher republishes from the studio database on the next run (`bundle.py:382`), but this was not exercised.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `Studio.activate` | `synapse/studio/ops.py:896` | Retire the old version, activate, bump `desired_seq` |
| `Studio.kill_switch` | `synapse/studio/ops.py:1106` | Set kill flag, bump `desired_seq` |
| `Publisher.run` | `synapse/studio/service.py:164` | Reload keys, check staleness, reconcile |
| `reconcile` | `synapse/studio/bundle.py:382` | Publish when `desired_seq` is ahead of `published_seq` |
| `write_bundle` | `synapse/studio/bundle.py:299` | Lock, snapshot, write, swap |
| `read_bundle` | `synapse/studio/bundle.py:414` | Verify and build the bundle |
| `read_kill` | `synapse/studio/bundle.py:164` | Verify the `KILL` record against a watermark |
| `StudioSnapshot._load` | `synapse/callstate/studiosnap.py:200` | Adopt or refuse a bundle in call-state |
