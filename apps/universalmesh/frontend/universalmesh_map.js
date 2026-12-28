/**
 * UniversalMesh page, Map tab: the gateways and Wijks that have a position,
 * and which ones a gateway hears directly. Leaflet and the tile source (also
 * the offline map) come from core.
 *
 * Markers stay between refreshes and only change when something changed, so an
 * open popup stays open. Wijks on one spot (same house) share a marker.
 */
(function () {
    'use strict';

    const FRESH_S = 1800;
    const SAME_SPOT_M = 15;
    const STATES = { on: 'heard in the last half hour', late: 'heard longer ago', off: 'not known right now' };
    const BASEMAP_KEY = 'meshpoint.nodeMap.basemap';     // shared with Meshpoint's own map

    class WijkMap {
        /** kit: esc, ago, hops, dbm, role(item) from the page. */
        constructor(el, kit) {
            this._el = el;
            this._kit = kit;
            this._markers = new Map();
            el.innerHTML = `<div class="um-map" data-um-map></div>
                <p class="um-facts um-legend" data-um-legend>${Object.entries(STATES).map(([state, text]) =>
        `<span><i class="um-pin um-pin--${state}"></i> ${text}</span>`).join('')}
                    <span>R = repeater, G = gateway or coordinator, W = other, a number = more on one spot</span>
                    <span>Line = heard directly by the gateway</span></p>
                <p class="um-facts" data-um-map-note></p>`;
        }

        /** Only call it while the tab is visible: Leaflet needs the size of the map. */
        update(data) {
            const items = this._items(data);
            const placed = items.filter((i) => i.position);
            const mapEl = this._el.querySelector('[data-um-map]');
            mapEl.hidden = !placed.length;
            this._el.querySelector('[data-um-legend]').hidden = !placed.length;
            this._note(items, data);
            if (!placed.length || !window.L) return;
            if (!this._map) this._create(mapEl);
            this._map.invalidateSize();
            this._drawMarkers(this._spots(placed));
            this._drawLines(data, new Map(placed.map((i) => [i.mac, i])));
            if (!this._fitted) {
                this._fitted = true;
                this._map.fitBounds(window.L.latLngBounds(placed.map((i) => i.position)).pad(0.2), { maxZoom: 15 });
            }
        }

        _create(mapEl) {
            const { L } = window;
            this._map = L.map(mapEl).setView([52.1, 5.3], 7);
            const options = { maxZoom: 19,
                attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>' };
            const fallback = window.MAP_TILE_URL_FALLBACK || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
            const tiles = L.tileLayer(fallback, options).addTo(this._map);
            window.getMapTileUrl?.().then((url) => { if (url && url !== fallback) tiles.setUrl(url); });
            this._lines = L.layerGroup().addTo(this._map);
            const basemap = () => {
                let light = ['light', 'sunlight'].includes(document.documentElement.getAttribute('data-theme'));
                try { light = { light: true, dark: false }[localStorage.getItem(BASEMAP_KEY)] ?? light; } catch (_e) { /* private mode */ }
                mapEl.classList.toggle('um-map--dark', !light);
            };
            basemap();
            window.addEventListener('meshpoint:themechange', basemap);
        }

        /** Every Wijk and gateway once: a gateway is often known by another one too. */
        _items(data) {
            const items = new Map();
            data.wijks.forEach((w) => {
                const route = w.routes[0];
                items.set(w.mac, { mac: w.mac, name: w.name || w.mac, wijk: w, position: w.position,
                    state: !route ? 'off' : route.age_sec <= FRESH_S ? 'on' : 'late' });
            });
            data.gateways.forEach((g) => {
                const mac = g.status?.myMac || g.url;
                items.set(mac, { ...items.get(mac), mac, name: g.name, gateway: g, position: g.position, state: g.online ? 'on' : 'off' });
            });
            return [...items.values()];
        }

        _spots(items) {
            const spots = [];
            items.forEach((item) => {
                const at = window.L.latLng(item.position);
                const spot = spots.find((s) => s.at.distanceTo(at) < SAME_SPOT_M);
                if (spot) spot.items.push(item);
                else spots.push({ at, items: [item] });
            });
            return spots;
        }

        _drawMarkers(spots) {
            const { L } = window;
            const { esc } = this._kit;
            const seen = new Set();
            spots.forEach(({ at, items }) => {
                const key = items.map((i) => i.mac).sort().join();
                seen.add(key);
                const state = ['on', 'late', 'off'].find((s) => items.some((i) => i.state === s));
                const sign = items.length > 1 ? items.length : items[0].gateway ? 'G'
                    : items[0].wijk.is_repeater ? 'R' : ['WTW-GW', 'COORD'].includes(items[0].wijk.role) ? 'G' : 'W';
                const icon = `<i class="um-pin um-pin--${state}">${sign}</i>`;
                const label = items.map((i) => esc(i.name)).join('<br>');
                const popup = items.map((i) => this._popup(i)).join('');
                let marker = this._markers.get(key);
                if (!marker) {
                    marker = L.marker(at, { icon: this._icon(icon), alt: items.map((i) => i.name).join(', ') })
                        .bindTooltip(label, { permanent: true, direction: 'bottom', offset: [0, 12], className: 'um-map-name' })
                        .bindPopup(popup, { maxHeight: 280 }).addTo(this._map);
                    this._markers.set(key, marker);
                } else {
                    if (!marker.getLatLng().equals(at)) marker.setLatLng(at);
                    if (marker.umIcon !== icon) marker.setIcon(this._icon(icon));
                    if (marker.umLabel !== label) marker.setTooltipContent(label);
                    if (marker.umPopup !== popup) marker.setPopupContent(popup);
                }
                Object.assign(marker, { umIcon: icon, umLabel: label, umPopup: popup });
            });
            this._markers.forEach((marker, key) => {
                if (seen.has(key)) return;
                marker.remove();
                this._markers.delete(key);
            });
        }

        _icon(html) { return window.L.divIcon({ className: 'um-pin-box', html, iconSize: [26, 26], iconAnchor: [13, 13], popupAnchor: [0, -12] }); }

        _popup(item) {
            const { esc, ago, hops, dbm, role } = this._kit;
            const w = item.wijk;
            const route = w?.routes[0];
            const p = w?.page?.parsed || {};
            const lines = [
                role(item),
                item.gateway && (item.gateway.online ? 'online' : 'offline'),
                route && `heard by ${route.gateway} ${ago(route.age_sec)}, ${hops(route.hops)}, ${dbm(route.rssi)}`,
                !item.gateway && !route && 'not known by a gateway that is online',
                Number.isFinite(p.battery_percent) && `battery ${p.battery_percent}%, ${ago(w.page.age_sec)}`,
            ].filter(Boolean);
            return `<div class="um-pop"><b>${esc(item.name)}</b>${lines.map((l) => `<span>${esc(l)}</span>`).join('')}
                ${w ? `<span class="um-pop__links"><button class="terminal-button" type="button" data-um-goto="${esc(item.mac)}">Status page</button>
                <button class="terminal-button" type="button" data-um-graph="${esc(item.mac)}">Graphs</button></span>` : ''}</div>`;
        }

        _drawLines(data, placed) {
            const { esc, dbm } = this._kit;
            const lines = new Map();
            data.gateways.filter((g) => g.online).forEach((g) => {
                const from = placed.get(g.status.myMac);
                g.wijks.forEach((w) => {
                    const to = placed.get(w.mac);
                    const key = [g.status.myMac, w.mac].sort().join();
                    if (!from || !to || w.hops > 1 || w.age_sec > FRESH_S || lines.has(key)) return;
                    lines.set(key, { points: [from.position, to.position], text: `${g.name} hears ${to.name}: ${dbm(w.rssi)}` });
                });
            });
            const drawn = JSON.stringify([...lines.values()]);
            if (drawn === this._drawn) return;
            this._drawn = drawn;
            this._lines.clearLayers();
            lines.forEach((l) => window.L.polyline(l.points, { className: 'um-map-line', weight: 3 })
                .bindTooltip(esc(l.text), { sticky: true }).addTo(this._lines));
        }

        _note(items, data) {
            const missing = items.filter((i) => !i.position);
            const names = missing.map((i) => i.name).join(', ');
            const gui = data.gateways.some((g) => !g.position && g.firmware);
            this._el.querySelector('[data-um-map-note]').textContent = !items.length ? 'No Wijks known yet.'
                : !missing.length ? ''
                    : `Not on the map, because no position is known: ${names}. You fill it in on the Wijk itself.`
                        + (gui ? ' A gateway with UniversalMeshGui only tells its position when its login is on the Settings tab.' : '');
        }
    }

    window.universalMeshViews = { ...window.universalMeshViews, WijkMap };
}());
