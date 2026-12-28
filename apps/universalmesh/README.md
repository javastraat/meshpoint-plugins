# UniversalMesh plugin

Shows your [UniversalMesh](https://github.com/johestephan/UniversalMesh) (PD8JO)
gateways in Meshpoint, under **Networks** in the sidebar:

- **Overview**: per gateway the uptime, LoRa and ESP-NOW counters, the known
  Wijks (role, route, signal, last heard) and the registered clients.
- **Repeaters**: the status page of every WTW repeater: battery, uptime,
  airtime used, packets relayed, dropped and failed, and which Wijks it hears.
  Other Wijks can be asked too; their page has less in it. An admin can also
  reboot a repeater here.
- **Graphs**: battery and signal of one Wijk over 24 hours, 7, 30 or 90 days.
- **Map**: the gateways and Wijks that have a position, and which ones a gateway
  hears directly.
- **Settings** (admin): the gateways, and how often repeaters are asked.
- A chip in the topbar: is the gateway online, and how many Wijks and
  repeaters it knows.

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

## Graphs

Everything in the graphs is what the plugin reads anyway, it costs no extra
airtime. It is kept for 90 days in Meshpoint's own database, and starts on the
day you install version 0.2.0:

- **Battery**: one value with every status page of a repeater, so as often as
  repeaters are asked.
- **Signal at the gateway**: how strong a gateway hears the Wijk, at most every
  10 minutes. Only while it hears the Wijk directly: over a repeater, the signal
  is that of the repeater.

In a period of more than a day, values close together are averaged. *Last*,
*lowest* and *weakest* are always real values. The line stops where nothing was
heard for a long time.

## Map

The Wijks send their position themselves: fill in the latitude and longitude in
the settings of the Wijk. Below the map you see which ones have none. The place
in Amsterdam that the firmware uses when nobody filled in anything (52.3676,
4.9041) counts as no position. Wijks within 15 metres share one marker.

A gateway with UniversalMeshGui only tells its own position in its settings, so
the plugin needs its login for that. Without it the gateway is on the map when
another gateway of yours knows it.

The map uses the tiles that Meshpoint is set to, also the offline map.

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
    allow_dfu: false            # true = show the DFU button too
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

## Reboot and DFU

An admin can restart a repeater with **Reboot**. **DFU** puts it into Bluetooth
update mode; that button is off until you switch it on, on the **Settings** tab.
In DFU mode the repeater stops relaying and waits for a firmware update over
Bluetooth, from anyone nearby, until someone updates it or it is power-cycled.
Only use it with the DFU app ready nearby.

The buttons are there for repeaters whose gateway

- has the same **admin key** as the repeater. You set it on the gateway itself;
  Meshpoint never gets it;
- has its username and password on the **Settings** tab;
- runs UniversalMesh, or UniversalMeshGui from 2026-12-28 or later.

The plugin asks for a confirmation first, sends the command once, and shows the
answer of the repeater. A repeater with another admin key doesn't answer. Every
command goes in Meshpoint's audit log.

## Not in it (yet)

Chat, and finding gateways by itself. Status pages are kept in memory: after a
restart of Meshpoint they come back only as far as the gateway still has them.
The graphs do stay.

## Files

```
backend/state.py        settings (plugins.universalmesh)
backend/client.py       HTTP to one gateway
backend/page_parser.py  status page text -> values
backend/history.py      battery and signal over time, in Meshpoint's database
backend/service.py      the polling, when to ask over LoRa, and commands
backend/routes.py       /api/universalmesh/*
frontend/               page, graphs, map, topbar chip, styles
```
