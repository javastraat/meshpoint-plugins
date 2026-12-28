# UniversalMesh plugin

Shows your [UniversalMesh](https://github.com/johestephan/UniversalMesh) (PD8JO)
gateways in Meshpoint, under **Networks** in the sidebar:

- **Overview**: per gateway the uptime, LoRa and ESP-NOW counters, the known
  Wijks (role, route, signal, last heard) and the registered clients.
- **Repeaters**: the status page of every WTW repeater: battery, uptime,
  airtime used, packets relayed, dropped and failed, and which Wijks it hears.
  Other Wijks can be asked too; their page has less in it.
- **Settings** (admin): the gateways, and how often repeaters are asked.
- A chip in the topbar: is the gateway online, and how many Wijks it knows.

## How it works

The plugin reads the gateway's own web server over your network. It doesn't use
Meshpoint's radio: the Wijks use a 62.5 kHz LoRa signal that a concentrator
can't receive. So you need a UniversalMesh gateway or coordinator that the
Meshpoint can reach over the network. Nothing has to change on the gateway.

It works with two firmwares, and finds out by itself which one a gateway has:

| Firmware | Overview | Repeater status pages |
|---|---|---|
| [UniversalMesh](https://github.com/johestephan/UniversalMesh) (PD8JO) | yes | yes |
| [UniversalMeshGui](https://github.com/javastraat/UniversalMeshGui), ETH Elite LoRa build | yes, without the ESP-NOW counters and messages per client | yes, with firmware from 2026-12-28 or later |

Two things with a very different cost:

| | How | How often |
|---|---|---|
| Reading the gateway | network only | every 30 seconds |
| Asking a repeater for its page | **LoRa airtime** of the gateway and the repeater | "Ask now" (once a minute per Wijk at most), or by itself every hour or slower |

By itself it only asks repeaters, one at a time, and through one gateway when
several know the same repeater. It doesn't ask in the first two minutes after a
restart, or when the repeater wasn't heard for half an hour.

The status page is text made by the firmware. The plugin takes the values it
knows from it, and always shows the original text as well.

## Enable it

**Settings → Plugins**, enable *universalmesh* and restart Meshpoint. There is
nothing to install. Then add the address of your gateway on the page's
**Settings** tab; that works without a restart.

Or in `config/local.yaml`:

```yaml
plugins:
  universalmesh:
    enabled: true
    auto_ask_minutes: 60        # 0 = never, else 60 or more
    poll_interval_s: 30         # 10 or more
    gateways:
      - url: http://192.168.1.50
        name: My Wijk           # optional, else the gateway's own name
        username: admin         # only if the gateway wants a login
        password: secret
```

If the gateway wants a login for its status page (*Require Basic Auth for
Status, Chat & JSON API* in its own settings), fill in the username and password
on the **Settings** tab. Leave them empty for a gateway without that lock. An
empty password field keeps the saved password, **Remove login** forgets it, and
when you change the address you have to give the login again.

The password is stored as plain text in `local.yaml`. It is never sent back to
the browser, and goes to the gateway over plain HTTP, like when you log in there
yourself.

## Not in it (yet)

Graphs over time, a map, chat, finding gateways by itself, and rebooting or
updating repeaters. Status pages are kept in memory: after a restart of
Meshpoint they come back only as far as the gateway still has them.

## Files

```
backend/state.py        settings (plugins.universalmesh)
backend/client.py       HTTP to one gateway
backend/page_parser.py  status page text -> values
backend/service.py      the polling, and when to ask over LoRa
backend/routes.py       /api/universalmesh/*
frontend/               page, topbar chip, styles
```
