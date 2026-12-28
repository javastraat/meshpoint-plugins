/**
 * UniversalMesh page: Overview (gateways, clients, known Wijks), Repeaters
 * (the status page each one sends over LoRa), Graphs and Map (in their own
 * files, universalmesh_graphs.js and universalmesh_map.js) and Settings.
 *
 * Uses the core look (.lw-*, .stat-card, .panel). The backend gives ages in
 * seconds instead of times, so a wrong clock on the Pi or in the browser does
 * not matter. Everything that comes from the mesh goes through esc().
 */
(function () {
    'use strict';

    const API = '/api/universalmesh';
    const TAB_KEY = 'meshpoint.universalmeshTab';
    const REFRESH_MS = 10_000;
    const ASKING_REFRESH_MS = 2_000;
    const ROLES = { 'WTW-RPT': 'Repeater', 'WTW-GW': 'Gateway', COORD: 'Coordinator', NODE: 'Node' };
    const GATEWAY_ROLES = { 1: 'Coordinator', 2: 'WTW gateway', 3: 'WTW repeater' };
    const BANDS = { 1: '433 MHz', 2: '868 MHz' };

    function esc(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g,
            (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }
    const has = (value) => Number.isFinite(value);

    function duration(sec) {
        if (!has(sec)) return '—';
        const d = Math.floor(sec / 86400);
        const h = Math.floor((sec % 86400) / 3600);
        const m = Math.floor((sec % 3600) / 60);
        if (d) return `${d}d ${h}h`;
        if (h) return `${h}h ${m}m`;
        return m ? `${m} min` : `${Math.floor(sec)} s`;
    }
    const ago = (sec) => (has(sec) ? `${duration(sec)} ago` : '—');
    const dbm = (rssi) => (has(rssi) && rssi !== 0 ? `${rssi} dBm` : '—');
    const num = (value) => (has(value) ? value.toLocaleString() : '—');
    const hops = (value) => (!has(value) ? '—' : value <= 1 ? 'direct' : `${value} hops`);

    function tile(label, value, tone, title) {
        return `<div class="stat-card"${title ? ` title="${esc(title)}"` : ''}>
            <div class="stat-card__label">${esc(label)}</div>
            <div class="stat-card__value${tone ? ` um-${tone}` : ''}${String(value).length > 9 ? ' um-long' : ''}">${esc(value)}</div></div>`;
    }

    async function api(path, method, body) {
        const res = await fetch(API + path, {
            method: method || 'GET', credentials: 'same-origin',
            headers: body ? { 'Content-Type': 'application/json' } : {},
            body: body ? JSON.stringify(body) : undefined,
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok) return data;
        const detail = typeof data.detail === 'string' ? data.detail
            : res.status === 422 ? 'One of the fields is not valid' : `HTTP ${res.status}`;
        throw new Error(res.status === 403 ? 'You need the admin role for this' : detail);
    }

    class UniversalMeshPage {
        constructor() {
            this._timer = null;
            this._visible = false;
            this._data = null;
            this._openRaw = new Set();     // repeaters with their original text unfolded
            this._askErrors = new Map();   // Wijk MAC -> why "Ask now" or a command was refused
            this._sending = '';            // Wijk MAC while the gateway gets a command
            this._isAdmin = window.meshpointIdentity?.role !== 'viewer';   // the server decides, this only hides
            let tab = null;
            try { tab = localStorage.getItem(TAB_KEY); } catch (_e) { /* private mode */ }
            this._tab = ['repeaters', 'graphs', 'map'].includes(tab) ? tab : 'overview';
        }

        mount(rootEl) {
            this._root = rootEl;
            const tab = (id, label) => `<button class="lw-tab" type="button" role="tab" data-um-tab="${id}">${label}</button>`;
            rootEl.innerHTML = `
                <header class="lw-panel__head">
                    <h1 class="lw-panel__title">UniversalMesh</h1>
                    <div class="lw-tabs" role="tablist">
                        ${tab('overview', 'Overview')}${tab('repeaters', 'Repeaters')}${tab('graphs', 'Graphs')}${tab('map', 'Map')}${this._isAdmin ? tab('settings', 'Settings') : ''}
                    </div>
                </header>
                <p class="um-error" data-um-error role="status" hidden></p>
                <div data-um-view="overview"></div>
                <div data-um-view="repeaters" hidden></div>
                <div data-um-view="graphs" hidden></div>
                <div data-um-view="map" hidden></div>
                <div data-um-view="settings" hidden></div>`;
            const { Graphs, WijkMap } = window.universalMeshViews;
            this._graphs = new Graphs(this._view('graphs'), { api, esc, dbm });
            this._map = new WijkMap(this._view('map'), { esc, ago, hops, dbm,
                role: (i) => (i.gateway ? GATEWAY_ROLES[i.gateway.status.role] || 'Gateway' : ROLES[i.wijk.role] || i.wijk.role) });
            rootEl.addEventListener('click', (e) => this._onClick(e));
            rootEl.addEventListener('toggle', (e) => {
                const mac = e.target.dataset?.umRaw;
                if (mac) this._openRaw[e.target.open ? 'add' : 'delete'](mac);
            }, true);
            rootEl.addEventListener('submit', (e) => { e.preventDefault(); this._saveSettings(); });
            this._setTab(this._tab);
        }

        show() {
            this._visible = true;
            this._refresh();
        }

        hide() {
            this._visible = false;
            clearTimeout(this._timer);
        }

        _view(name) { return this._root.querySelector(`[data-um-view="${name}"]`); }

        _setTab(tab) {
            this._tab = tab;
            try { localStorage.setItem(TAB_KEY, tab); } catch (_e) { /* private mode */ }
            this._root.querySelectorAll('[data-um-tab]').forEach((b) => {
                const active = b.dataset.umTab === tab;
                b.classList.toggle('lw-tab--active', active);
                b.setAttribute('aria-selected', String(active));
            });
            this._root.querySelectorAll('[data-um-view]').forEach((v) => { v.hidden = v.dataset.umView !== tab; });
            if (tab === 'settings') this._loadSettings();
            this._renderOpenView();
        }

        /** These two keep their own DOM, and only work while they are visible. */
        _renderOpenView() {
            if (!this._data || !this._visible) return;
            if (this._tab === 'graphs') this._graphs.update(this._data);
            if (this._tab === 'map') this._map.update(this._data);
        }

        _goto(mac) {
            this._setTab('repeaters');
            this._view('repeaters').querySelector(`[data-um-card="${CSS.escape(mac)}"]`)?.scrollIntoView({ block: 'start' });
        }

        _onClick(e) {
            const button = e.target.closest('button');
            if (!button) return;
            if (button.dataset.umTab) this._setTab(button.dataset.umTab);
            else if (button.dataset.umAsk) this._ask(button.dataset.umAsk);
            else if (button.dataset.umGoto) this._goto(button.dataset.umGoto);
            else if (button.dataset.umGraph) {
                this._graphs.select(button.dataset.umGraph);
                this._setTab('graphs');
            } else if (button.dataset.umCommand) this._command(button.dataset.umMac, button.dataset.umCommand);
            else if (button.dataset.umAdd !== undefined) this._addRow({}, true);
            else if (button.dataset.umRemove !== undefined) button.closest('.um-gw-row').remove();
            else if (button.dataset.umNoLogin !== undefined) this._removeLogin(button);
        }

        async _refresh() {
            clearTimeout(this._timer);
            try {
                this._data = await api('/status');
                this._error('');
                this._render();
            } catch (err) {
                this._error(`Can't read the data from Meshpoint: ${err.message}`);
            }
            if (!this._visible) return;
            clearTimeout(this._timer);
            const asking = (this._data?.wijks || []).some((w) => w.ask?.state === 'asking' || w.command?.state === 'sent');
            this._timer = setTimeout(() => this._refresh(), asking ? ASKING_REFRESH_MS : REFRESH_MS);
        }

        _error(text) {
            const el = this._root.querySelector('[data-um-error]');
            el.textContent = text;
            el.hidden = !text;
        }

        _render() {
            this._view('overview').innerHTML = this._data.gateways.length
                ? this._data.gateways.map((g) => this._gateway(g)).join('') : this._noGateway();
            this._view('repeaters').innerHTML = this._repeaters();
            this._renderOpenView();
        }

        _noGateway() {
            return `<section class="lw-section"><div class="panel"><p class="lw-empty">No gateway yet. ${this._isAdmin
                ? 'Add the address of your UniversalMesh gateway on the Settings tab.'
                : 'Ask an admin to add one.'}</p></div></section>`;
        }

        // -- Overview -------------------------------------------------------

        _gateway(g) {
            const s = g.status || {};
            const known = g.last_ok_sec != null;
            const repeaters = g.wijks.filter((w) => w.role === 'WTW-RPT').length;
            const facts = !known ? [] : [
                GATEWAY_ROLES[s.role], BANDS[s.loraBand], s.version && `v${s.version}`, s.myMac,
                s.ethConnected && 'network cable', s.wifiConnected && `Wi-Fi channel ${s.wifiChannel}`,
                has(s.meshChannel) && `mesh channel ${s.meshChannel}`,
                s.standaloneCoordinator ? 'standalone, no MQTT' : (s.mqttConnected ? 'MQTT connected' : 'MQTT not connected'),
                s.clusterMode && (s.clusterName ? `cluster "${s.clusterName}"` : 'cluster on'),
                known && g.firmware && `${g.firmware} firmware`,
            ].filter(Boolean);
            const note = g.online ? '' : `<p class="um-error">${esc(g.error || 'Not read yet')}${known
                ? `. Below is what it said ${esc(ago(g.last_ok_sec))}.` : ''}</p>`;
            return `<section class="um-gateway">
                <div class="um-gateway__head">
                    <h2>${esc(g.name)}</h2>
                    <span class="um-state um-state--${g.online ? 'on' : 'off'}">${g.online ? 'Online' : known || g.error ? 'Offline' : 'Connecting'}</span>
                    <a class="um-link" href="${esc(g.url)}" target="_blank" rel="noopener noreferrer">Open its own page</a>
                </div>
                <p class="um-facts">${facts.map(esc).join(' · ')}</p>
                ${note}
                ${known ? `<div class="lw-stats">
                    ${tile('Uptime', duration(g.uptime_sec))}
                    ${tile('Clients', num(g.clients.length))}
                    ${tile('Known Wijks', num(g.wijks.length - repeaters))}
                    ${tile('Repeaters', num(repeaters))}
                    ${tile('LoRa received', num(s.loraRx))}
                    ${tile('LoRa sent', num(s.loraTx))}
                    ${tile('Last LoRa signal', s.loraRx ? dbm(s.lastLoRaRssi) : '—')}
                    ${has(s.rx) || has(s.tx) ? tile('ESP-NOW in / out', `${num(s.rx)} / ${num(s.tx)}`) : ''}
                </div>${this._wijkTable(g)}${this._clientTable(g)}` : ''}
            </section>`;
        }

        _table(title, heads, rows, empty) {
            return `<section class="lw-section"><div class="panel">
                <div class="panel__header"><span>${esc(title)}</span></div>
                ${rows.length ? `<div class="panel__body lw-table-wrap"><table class="lw-table um-table">
                    <thead><tr>${heads.map((h) => `<th>${esc(h)}</th>`).join('')}</tr></thead>
                    <tbody>${rows.map((r) => `<tr>${r.join('')}</tr>`).join('')}</tbody></table></div>`
                : `<p class="lw-empty">${esc(empty)}</p>`}
            </div></section>`;
        }

        _wijkTable(g) {
            const names = new Map(g.wijks.map((w) => [w.mac, w.name]));
            const route = (w) => hops(w.hops)
                + (w.hops > 1 && w.next_hop ? ` via ${names.get(w.next_hop) || w.next_hop}` : '');
            const rows = g.wijks.map((w) => [
                `<td>${esc(w.name || 'no name')}</td>`, `<td>${esc(ROLES[w.role] || w.role || '—')}</td>`,
                `<td title="${esc(route(w))}">${esc(route(w))}</td>`,
                `<td>${esc(dbm(w.rssi))}</td>`, `<td>${esc(num(w.clients))}</td>`,
                `<td class="lw-time">${esc(ago(w.age_sec))}</td>`, `<td class="lw-id">${esc(w.mac)}</td>`,
            ]);
            return this._table('Known Wijks and repeaters', ['Name', 'Role', 'Route', 'Signal', 'Clients', 'Heard', 'Address'], rows,
                'No other Wijks heard over LoRa yet. The gateway looks for them every 5 minutes.');
        }

        _clientTable(g) {
            const rows = g.clients.map((c) => [
                `<td>${esc(c.name || 'no name')}</td>`, `<td>${c.roaming ? 'Roaming' : 'Local'}</td>`,
                `<td>${esc(c.firmware || '—')}</td>`, `<td>${esc(num(c.messages))}</td>`,
                `<td class="lw-time">${esc(ago(c.age_sec))}</td>`, `<td class="lw-id">${esc(c.mac)}</td>`,
            ]);
            return this._table('Clients', ['Name', 'Type', 'Firmware', 'Messages', 'Heard', 'Address'], rows,
                'No clients registered.');
        }

        // -- Repeaters ------------------------------------------------------

        _repeaters() {
            const { wijks, gateways } = this._data;
            if (!gateways.length) return this._noGateway();
            const repeaters = wijks.filter((w) => w.is_repeater);
            const others = wijks.filter((w) => !w.is_repeater);
            const minutes = this._data.auto_ask_minutes;
            const auto = minutes ? `Repeaters are asked every ${minutes % 60 ? `${minutes} minutes` : minutes === 60 ? 'hour' : `${minutes / 60} hours`}.`
                : 'Automatic asking is off.';
            return `<p class="um-facts">The gateway asks for these pages over LoRa, which costs airtime. ${esc(auto)}</p>
                ${repeaters.length ? repeaters.map((w) => this._wijkCard(w)).join('')
                : '<section class="lw-section"><div class="panel"><p class="lw-empty">No repeater heard yet.</p></div></section>'}
                ${others.length ? `<h2 class="um-subtitle">Other Wijks</h2>${others.map((w) => this._wijkCard(w)).join('')}` : ''}`;
        }

        _wijkCard(w) {
            const route = w.routes[0];
            const facts = [w.mac, route
                ? `heard by ${route.gateway} ${ago(route.age_sec)}, ${hops(route.hops)}, ${dbm(route.rssi)}`
                : 'not known by a gateway that is online'];
            return `<section class="lw-section" data-um-card="${esc(w.mac)}"><div class="panel">
                <div class="panel__header um-card__head">
                    <span class="um-card__name">${esc(w.name || 'no name')}</span>
                    <span class="um-card__ask">${this._askNote(w)}${this._askButton(w)}<button class="terminal-button" type="button" data-um-graph="${esc(w.mac)}">Graphs</button>${this._commandButtons(w)}</span>
                </div>
                <div class="um-card__body">
                    <p class="um-facts">${facts.map(esc).join(' · ')}</p>
                    ${w.page ? this._page(w) : '<p class="um-muted">No status page received yet.</p>'}
                </div>
            </div></section>`;
        }

        _askNote(w) {
            const refused = this._askErrors.get(w.mac);
            if (refused) return `<span class="um-bad">${esc(refused)}</span>`;
            if (this._sending === w.mac) return '<span class="um-muted">Sending…</span>';
            const c = w.command;
            if (c && (c.state === 'sent' || !w.ask || c.age_sec <= w.ask.age_sec)) return this._commandNote(c);
            if (w.ask?.state === 'asking') return '<span class="um-muted">Waiting for the answer over LoRa…</span>';
            if (w.ask?.error) return `<span class="um-bad">${esc(w.ask.error)} (${esc(ago(w.ask.age_sec))})</span>`;
            return '';
        }

        _commandNote(c) {
            const what = c.op === 'dfu' ? 'DFU' : 'Reboot';
            const when = `(${ago(c.age_sec)})`;
            if (c.state === 'sent') return `<span class="um-muted">${what} sent, waiting for the confirmation over LoRa…</span>`;
            if (c.state === 'accepted') {
                return `<span class="${c.op === 'dfu' ? 'um-warn' : 'um-good'}">${c.op === 'dfu'
                    ? 'DFU accepted: it waits for a Bluetooth update and does not relay' : 'Reboot accepted'} ${esc(when)}</span>`;
            }
            return `<span class="um-bad">${esc(c.error || `No confirmation of ${what}. It can be out of range, or have another admin key. `
                + 'The command can still have arrived: check with Ask now')} ${esc(when)}</span>`;
        }

        /** Only for repeaters, through a gateway with a login and an admin key. */
        _commandButtons(w) {
            if (!this._isAdmin || !w.can_command) return '';
            const off = this._sending || w.command?.state === 'sent' || w.ask?.state === 'asking' ? ' disabled' : '';
            const button = (op, label) => `<button class="terminal-button" type="button" data-um-command="${op}" data-um-mac="${esc(w.mac)}"${off}>${label}</button>`;
            return button('reboot', 'Reboot') + (this._data.allow_dfu ? button('dfu', 'DFU') : '');
        }

        _askButton(w) {
            if (!this._isAdmin) return '';
            if (w.routes.length && !w.can_ask) return '<span class="um-muted">The gateway needs newer firmware to ask for it</span>';
            const asking = w.ask?.state === 'asking';
            const off = asking || !w.routes.length || w.cooldown_sec > 0;
            const label = asking ? 'Asking…' : w.cooldown_sec > 0 ? `Ask again in ${w.cooldown_sec} s` : 'Ask now';
            return `<button class="terminal-button" type="button" data-um-ask="${esc(w.mac)}"${off ? ' disabled' : ''}>${esc(label)}</button>`;
        }

        _page(w) {
            const p = w.page.parsed;
            const tiles = [];
            if (has(p.battery_percent)) {
                tiles.push(tile('Battery', `${p.battery_percent}%`,
                    p.battery_percent <= 15 ? 'bad' : p.battery_percent <= 35 ? 'warn' : 'good', `${p.battery_mv} mV`));
            } else if (p.no_battery) tiles.push(tile('Battery', 'none'));
            // Status pages give whole minutes, so 0 means "just restarted"
            if (has(p.uptime_sec)) tiles.push(tile('Uptime', p.uptime_sec < 60 ? '< 1 min' : duration(p.uptime_sec)));
            if (has(p.duty_percent)) {
                tiles.push(tile('Airtime used', `${p.duty_percent}%`,
                    p.duty_percent >= 90 ? 'bad' : p.duty_percent >= 70 ? 'warn' : '', 'Part of the legal airtime budget of the last hour'));
            }
            if (has(p.relayed)) tiles.push(tile('Relayed', num(p.relayed)));
            if (has(p.lora_rx)) tiles.push(tile('LoRa in / out', `${num(p.lora_rx)} / ${num(p.lora_tx)}`));
            if (has(p.duty_dropped)) {
                tiles.push(tile('Dropped', num(p.duty_dropped), p.duty_dropped ? 'warn' : '', 'Not sent because the airtime was used up'));
            }
            if (has(p.tx_failed)) tiles.push(tile('Send failed', num(p.tx_failed), p.tx_failed ? 'warn' : ''));
            if (has(p.clients)) tiles.push(tile('Clients', num(p.clients)));
            if (has(p.boot_count)) tiles.push(tile('Restarts', num(p.boot_count)));
            if (p.version) tiles.push(tile('Firmware', p.version));
            const heard = !p.heard ? '' : `<p class="um-heard"><b>Hears directly:</b> ${p.heard.length
                ? p.heard.map((h) => `<span class="um-chip">${esc(h.name)} <i>${esc(dbm(h.rssi))}</i></span>`).join(' ')
                : 'nobody'}</p>`;
            const open = this._openRaw.has(w.mac) || !tiles.length;
            return `${tiles.length ? `<div class="lw-stats">${tiles.join('')}</div>` : ''}${heard}
                <details class="um-raw" data-um-raw="${esc(w.mac)}"${open ? ' open' : ''}>
                    <summary>Original text, received ${esc(ago(w.page.age_sec))} by ${esc(w.page.via)}</summary>
                    <pre>${esc(w.page.text)}</pre>
                </details>`;
        }

        async _ask(mac) {
            this._askErrors.delete(mac);
            try {
                await api('/ask', 'POST', { mac });
            } catch (err) {
                this._askErrors.set(mac, err.message);
                setTimeout(() => this._askErrors.delete(mac), 8000);
            }
            this._refresh();
        }

        async _command(mac, op) {
            const wijk = this._data.wijks.find((w) => w.mac === mac);
            const name = wijk?.name || mac;
            const opts = op === 'dfu' ? {
                label: `Put ${name} into Bluetooth update mode`,
                command: mac,
                description: 'It stops relaying and waits for a firmware update over Bluetooth, from anyone nearby, '
                    + 'until someone updates it or it is power-cycled. Only do this with the DFU app ready nearby.',
            } : {
                label: `Reboot ${name}`, command: mac, description: 'It does not relay while it restarts.',
            };
            const ok = window.confirmModal ? await window.confirmModal(opts)
                : window.confirm(`${opts.label}?\n\n${opts.description}`);
            if (!ok || this._sending) return;
            this._askErrors.delete(mac);
            this._sending = mac;
            this._render();
            try {
                await api('/command', 'POST', { mac, op });
            } catch (err) {
                this._askErrors.set(mac, err.message);
                setTimeout(() => this._askErrors.delete(mac), 8000);
            }
            this._sending = '';
            this._refresh();
        }

        // -- Settings -------------------------------------------------------

        async _loadSettings() {
            const view = this._view('settings');
            let s;
            try {
                s = await api('/settings');
            } catch (err) {
                view.innerHTML = `<p class="um-error">${esc(err.message)}</p>`;
                return;
            }
            const choices = [[0, 'Never, only with "Ask now"'], [60, 'Every hour'], [120, 'Every 2 hours'],
                [360, 'Every 6 hours'], [720, 'Every 12 hours'], [1440, 'Once a day']];
            if (!choices.some(([m]) => m === s.auto_ask_minutes)) choices.push([s.auto_ask_minutes, `Every ${s.auto_ask_minutes} minutes`]);
            view.innerHTML = `<form class="panel um-settings">
                <h2>Gateways</h2>
                <p class="um-muted">The address of the gateway on your network, for example 192.168.1.50. Leave the name empty to use the gateway's own name.</p>
                <p class="um-muted">Username and password are only for a gateway that wants a login for its status page. An empty username is "admin".</p>
                <div data-um-rows></div>
                <button class="terminal-button" type="button" data-um-add>Add gateway</button>
                <h2><label for="um-auto">Ask repeaters for their status page</label></h2>
                <p class="um-muted">Each time costs LoRa airtime, for the gateway and for the repeater.</p>
                <select class="cfg-field__input" id="um-auto" data-um-auto>${choices.map(([m, t]) =>
        `<option value="${m}"${m === s.auto_ask_minutes ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select>
                <h2>Restart and update repeaters</h2>
                <p class="um-muted">Repeaters get a Reboot button when their gateway has the same admin key as the repeater, and its username and password are filled in above. The admin key itself stays on the gateway.</p>
                <label class="um-check"><input type="checkbox" data-um-dfu${s.allow_dfu ? ' checked' : ''}> Also show the DFU button (Bluetooth update mode)</label>
                <div class="um-settings__save">
                    <button class="terminal-button terminal-button--primary" type="submit">Save</button>
                    <span data-um-saved role="status"></span>
                </div>
            </form>`;
            (s.gateways.length ? s.gateways : [{}]).forEach((g) => this._addRow(g));
        }

        _addRow(g, focus) {
            const row = document.createElement('div');
            row.className = 'um-gw-row';
            row.innerHTML = `
                <input class="cfg-field__input" data-um-url aria-label="Address" placeholder="192.168.1.50" maxlength="200" autocomplete="off" spellcheck="false" value="${esc(g.url)}">
                <input class="cfg-field__input" data-um-name aria-label="Name" placeholder="Name (optional)" maxlength="40" autocomplete="off" value="${esc(g.name)}">
                <button class="terminal-button" type="button" data-um-remove>Remove</button>
                <div class="um-gw-login">
                    <input class="cfg-field__input" data-um-user aria-label="Username" placeholder="Username (optional)" maxlength="64" autocomplete="off" spellcheck="false" value="${esc(g.username)}">
                    <input class="cfg-field__input" data-um-pass type="password" aria-label="Password" placeholder="${g.has_login ? 'Password saved (empty = keep)' : 'Password (optional)'}" maxlength="64" autocomplete="new-password">
                    ${g.has_login ? '<button class="terminal-button" type="button" data-um-no-login>Remove login</button>' : ''}
                </div>`;
            this._root.querySelector('[data-um-rows]').appendChild(row);
            if (focus) row.querySelector('input').focus();
        }

        _removeLogin(button) {
            const row = button.closest('.um-gw-row');
            const pass = row.querySelector('[data-um-pass]');
            row.dataset.removeLogin = '1';
            row.querySelector('[data-um-user]').value = '';
            pass.value = '';
            pass.placeholder = 'Login is removed when you save';
            button.remove();
            pass.focus();
        }

        async _saveSettings() {
            const view = this._view('settings');
            const button = view.querySelector('[type="submit"]');
            const gateways = [...view.querySelectorAll('.um-gw-row')].map((row) => ({
                url: row.querySelector('[data-um-url]').value.trim(),
                name: row.querySelector('[data-um-name]').value.trim(),
                username: row.querySelector('[data-um-user]').value.trim(),
                password: row.querySelector('[data-um-pass]').value,
                // a login typed after "Remove login" is a new one
                remove_login: !!row.dataset.removeLogin && !row.querySelector('[data-um-pass]').value
                    && !row.querySelector('[data-um-user]').value.trim(),
            })).filter((g) => g.url || g.name || g.username || g.password);
            button.disabled = true;
            let message = 'Saved, in use now';
            let ok = true;
            try {
                await api('/settings', 'PUT', {
                    gateways, auto_ask_minutes: Number(view.querySelector('[data-um-auto]').value),
                    allow_dfu: view.querySelector('[data-um-dfu]').checked,
                });
                await this._loadSettings();
                this._refresh();
            } catch (err) {
                message = err.message;
                ok = false;
            }
            button.disabled = false;
            const saved = view.querySelector('[data-um-saved]');
            if (!saved) return;
            saved.textContent = message;
            saved.className = ok ? 'um-good' : 'um-bad';
        }
    }

    window.registerSidebarPage({ route: 'universalmesh', make: () => new UniversalMeshPage() });
}());
